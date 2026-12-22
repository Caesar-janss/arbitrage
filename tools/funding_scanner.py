#!/usr/bin/env python3
"""
ArbEngine — funding scanner (Stage 2, path 1): which coin, on which PAIR of venues, pays a funding difference that
persists long enough to cover the fee of opening and closing a hedged position? Stdlib only, public REST only, no API
key, never trades.

  python3 tools/funding_scanner.py --probe                          # hit every venue once, show what parses (run first)
  python3 tools/funding_scanner.py --out ~/fscan                    # one snapshot of all USDT perps every 60 s
  python3 tools/funding_scanner.py --report ~/fscan --last-hours 336   # rank coin x venue pairs, out of sample

Why REST and not the recorder: funding is decided over hours, not milliseconds. One request per venue per minute covers
EVERY USDT perpetual (hundreds of coins) for tens of MB per day, where the WebSocket recorder used ≈ 6.5 GB/day for
15 coins.

Every --interval seconds all venues are fetched in parallel and ONE line is written per round:
  {"t": round_ns, "v": {venue: {"t0", "t1", "q": {BASE: ROW}} | {"t0", "t1", "err"}}}
  ROW = [rate, next_settlement_ms, interval_h, mark, index, bid, ask, turnover_24h_usd]   (prices per ONE token)
Only bases listed on at least two venues in that round are kept. Files: <out>/rounds/<YYYYmmdd-HH>_<k>.tsv.gz (the
recorder's writer and reader). "1000PEPE" style contracts are mapped to the token and prices divided by the multiplier.

Settlement: a venue labels the current period with its settlement time T and switches the label shortly AFTER T (B-13).
The settled rate is the last observation still carrying label T, if it was seen within SETTLE_FRESH_MS before T and at
most ROLL_GRACE_MS after T; otherwise the settlement is counted as missed (never guessed).

Report (no hindsight): the window is split in two halves. For each coin and venue pair the side (short the venue that
pays more, long the other) is chosen from the FIRST half and evaluated on the SECOND half only. Funding accrues per hour
(sum of settled rates / hours they cover), so 1 h, 4 h and 8 h venues compare correctly. Excluded: thin markets (24 h
turnover below --min-turnover on either venue), different tokens behind one ticker (median mark basis beyond
--max-dev-bps), and pairs with fewer than 2 settlements per venue per half.
"""
from __future__ import annotations

import argparse
import calendar
import concurrent.futures as cf
import json
import os
import re
import shutil
import signal
import ssl
import statistics
import sys
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import Callable, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import md_recorder as md  # noqa: E402  (HourlyWriter, read_file, file naming)
import spread_scanner as ss  # noqa: E402  (Fetcher: keep-alive HTTPS + gzip, keep_shared)

QUOTE = "USDT"
EXIT_DISK_FULL = 3
H_MS = 3_600_000
DAY_MS = 24 * H_MS
DEFAULT_INTERVAL_H = 8.0
SETTLE_FRESH_MS = 10 * 60_000         # last old-label observation must be at most this long before T
ROLL_GRACE_MS = 5 * 60_000            # ... and at most this long after T (a label stuck longer is not trusted)
CONT_MS = 30 * 60_000                 # observations closer than this cannot hide a settlement (shortest interval: 1 h)
SAMPLE_CAP = 1024
BASIS_CAP = 512                       # basis samples kept per coin x venue pair (memory stays flat on long windows)
# Forward test rule, fixed 2026-12-07 (chat) and 2026-12-09 (one pair per coin, data checks) BEFORE any evaluation data
# was read. Changing it after seeing results turns the forward test into hindsight: add a new rule with a new name.
FWD_RULE = dict(min_turnover=10e6, min_consistent=0.70, max_basis_width_bps=60.0, top=10, one_per_coin=True,
                min_settles=2, max_dev_bps=500.0)
# Carry-on-one-venue forward rule, fixed 2026-12-11 with its cut 2026-12-14T00:00Z (in the future when fixed, so no data
# after the cut existed). Spot quotes are recorded from the scanner restart on 2026-12-11/12.
FWD1_RULE = dict(min_turnover=10e6, min_spot_turnover=2e6, min_positive_days=0.70, max_basis_width_bps=60.0, top=10,
                 one_per_coin=True, min_settles=2, max_dev_bps=500.0)
R_RATE, R_NEXT, R_INT, R_MARK, R_INDEX, R_BID, R_ASK, R_TURN = range(8)
SAME_ASSET_TOL = 0.02  # two contracts on one venue mapping to one name are the same token if marks agree this closely
FLAP_MIN = 3           # label moved backwards this often: the venue served two contracts under one name (B-19)
SPOT = "_spot"         # venue-name suffix of a spot market (rows: funding fields None, then bid, ask, turnover)
# Carry on one venue (long spot + short perp): taker fees opening AND closing both legs at the base tier, in bps:
# 2 x (spot 10 + perp 5 / 5.5 / 6 / 5). Assumption until the account's fee tiers are confirmed (G-20).
FEE1_RT_BPS = {"binance": 30.0, "bybit": 31.0, "bitget": 32.0, "okx": 30.0}
FEE1_DEFAULT_BPS = 30.0
# A short leg at leverage 1x is liquidated when the mark rises by about (1 - mm) / (1 + mm): ~98 % at a 1 % maintenance
# margin, ~90 % at 5 % (small caps). 0.90 is the conservative side. A long leg at 1x is practically never liquidated.
LIQ_1X = 0.90
_MULT = re.compile(r"^(1000000|100000|10000|1000|1M)([A-Z].*)$")


def _f(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def _pos(x) -> Optional[float]:
    v = _f(x)
    return v if v is not None and v > 0 else None


def norm_base(sym, quote: str = QUOTE) -> Optional[tuple]:
    """("PEPE", 1000) for "1000PEPEUSDT"; None for dated contracts, other quotes and garbage."""
    if not isinstance(sym, str) or not sym.endswith(quote) or "_" in sym or "-" in sym:
        return None
    base = sym[:-len(quote)]
    if not base:
        return None
    m = _MULT.match(base)
    if m:
        return m.group(2), 1_000_000 if m.group(1) == "1M" else int(m.group(1))
    return base, 1


def _row(rate, next_ms, int_h, mark, index, bid, ask, turn, mult) -> Optional[list]:
    rate, next_ms = _f(rate), _f(next_ms)
    if rate is None or not next_ms or next_ms <= 0:
        return None                                         # no funding or no settlement time: not a live perpetual
    px = [None if v is None else v / mult for v in (_pos(mark), _pos(index), _pos(bid), _pos(ask))]
    return [rate, int(next_ms), _pos(int_h) or DEFAULT_INTERVAL_H, *px, _pos(turn)]


def _px(r: list) -> Optional[float]:
    return r[R_MARK] or ((r[R_BID] + r[R_ASK]) / 2 if r[R_BID] and r[R_ASK] else None)


def _srow(bid, ask, turn, mult) -> Optional[list]:
    bid, ask = _pos(bid), _pos(ask)
    if not bid or not ask or bid > ask:
        return None
    return [None, None, None, None, None, bid / mult, ask / mult, _pos(turn)]


class _Rows(dict):
    """Rows by name for one venue (B-19). Two symbols that map to the same name (Binance: CAT stock perpetual and the
    1000CAT token) are kept only when their per-token mark prices agree (one token, two multipliers: the more liquid
    contract stays); otherwise the name is dropped, because which one a round showed would depend on response order."""

    def __init__(self):
        super().__init__()
        self.bad: set = set()

    def put(self, base: str, row: list) -> None:
        if base in self.bad:
            return
        old = self.get(base)
        if old is None:
            self[base] = row
            return
        ma, mb = _px(old), _px(row)
        if ma and mb and abs(ma / mb - 1) <= SAME_ASSET_TOL:
            if (row[R_TURN] or 0) > (old[R_TURN] or 0):
                self[base] = row
        else:
            del self[base]
            self.bad.add(base)


def _items(j, *keys) -> list:
    for k in keys:
        j = j.get(k) if isinstance(j, dict) else None
    return j if isinstance(j, list) else []


def _js(js, n: int) -> list:
    js = list(js or [])
    return (js + [None] * n)[:n]


# ── venue adapters. Field names VERIFIED on the official doc pages 2026-12-01; `--probe` on the VM is the ground truth ─
def parse_binance_info(j) -> dict:
    """/fapi/v1/fundingInfo: only symbols whose interval or cap was adjusted; everything else is 8 h."""
    out = {}
    for r in j if isinstance(j, list) else []:
        h = _pos(r.get("fundingIntervalHours")) if isinstance(r, dict) else None
        if h:
            out[str(r.get("symbol"))] = h
    return out


def parse_binance(js, meta=None) -> dict:
    """[/fapi/v1/premiumIndex, /fapi/v1/ticker/bookTicker, /fapi/v1/ticker/24hr] (all symbols each)."""
    prem, book, t24 = _js(js, 3)
    bk = {r.get("symbol"): r for r in (book if isinstance(book, list) else []) if isinstance(r, dict)}
    tv = {r.get("symbol"): r.get("quoteVolume") for r in (t24 if isinstance(t24, list) else []) if isinstance(r, dict)}
    out = _Rows()
    for r in prem if isinstance(prem, list) else []:
        if not isinstance(r, dict):
            continue
        sym = r.get("symbol")
        nb = norm_base(sym)
        if not nb:
            continue
        b = bk.get(sym, {})
        row = _row(r.get("lastFundingRate"), r.get("nextFundingTime"), (meta or {}).get(sym), r.get("markPrice"),
                   r.get("indexPrice"), b.get("bidPrice"), b.get("askPrice"), tv.get(sym), nb[1])
        if row:
            out.put(nb[0], row)
    return dict(out)


def parse_bitget(js, meta=None) -> dict:
    """[/api/v3/market/tickers?category=USDT-FUTURES, /api/v3/market/current-fund-rate?category=USDT-FUTURES]. Rate,
    interval and next settlement come from current-fund-rate; a symbol without it is skipped (no settlement time)."""
    tick, fund = _js(js, 2)
    fr = {r.get("symbol"): r for r in _items(fund, "data") if isinstance(r, dict)}
    out = _Rows()
    for r in _items(tick, "data"):
        if not isinstance(r, dict):
            continue
        sym = r.get("symbol")
        nb, f = norm_base(sym), fr.get(sym)
        if not nb or not f:
            continue
        rate = f.get("fundingRate") if _f(f.get("fundingRate")) is not None else r.get("fundingRate")
        row = _row(rate, f.get("nextUpdate"), f.get("fundingRateInterval"), r.get("markPrice"), r.get("indexPrice"),
                   r.get("bid1Price"), r.get("ask1Price"), r.get("turnover24h"), nb[1])
        if row:
            out.put(nb[0], row)
    return dict(out)


def parse_bybit(js, meta=None) -> dict:
    """[/v5/market/tickers?category=linear]: USDT perpetuals only (USDC "PERP" and dated futures dropped)."""
    (tick,) = _js(js, 1)
    out = _Rows()
    for r in _items(tick, "result", "list"):
        if not isinstance(r, dict):
            continue
        nb = norm_base(r.get("symbol"))
        if not nb:
            continue
        row = _row(r.get("fundingRate"), r.get("nextFundingTime"), r.get("fundingIntervalHour"), r.get("markPrice"),
                   r.get("indexPrice"), r.get("bid1Price"), r.get("ask1Price"), r.get("turnover24h"), nb[1])
        if row:
            out.put(nb[0], row)
    return dict(out)


def parse_okx(js, meta=None) -> dict:
    """[/api/v5/public/funding-rate?instId=ANY, /api/v5/market/tickers?instType=SWAP, /api/v5/public/mark-price?instType=SWAP].
    The OKX doc page was too large to read; VERIFIED by `--probe` on md-tokyo 2026-12-01 (543 perps, BTC/ETH rate, next
    settlement, mark, bid/ask and turnover consistent with the other venues): `instId=ANY` returns every perpetual,
    `fundingTime` = settlement of the current period (the label), interval = nextFundingTime - fundingTime, `volCcy24h` in
    base currency for derivatives (turnover = volCcy24h x last)."""
    fund, tick, mark = _js(js, 3)
    tk = {r.get("instId"): r for r in _items(tick, "data") if isinstance(r, dict)}
    mk = {r.get("instId"): r.get("markPx") for r in _items(mark, "data") if isinstance(r, dict)}
    out = _Rows()
    for r in _items(fund, "data"):
        if not isinstance(r, dict):
            continue
        inst = r.get("instId")
        if not isinstance(inst, str) or not inst.endswith("-USDT-SWAP"):
            continue
        nb = norm_base(inst[:-len("-USDT-SWAP")] + QUOTE)
        if not nb:
            continue
        T, T2 = _f(r.get("fundingTime")), _f(r.get("nextFundingTime"))
        int_h = (T2 - T) / H_MS if T and T2 and T2 > T else None
        t = tk.get(inst, {})
        last, vol = _pos(t.get("last")), _pos(t.get("volCcy24h"))
        row = _row(r.get("fundingRate"), T, int_h, mk.get(inst), None, t.get("bidPx"), t.get("askPx"),
                   vol * last if vol and last else None, nb[1])
        if row:
            out.put(nb[0], row)
    return dict(out)


def parse_binance_spot(js, meta=None) -> dict:
    """[/api/v3/ticker/bookTicker, /api/v3/ticker/24hr?type=MINI] -> spot rows (bid, ask, quoteVolume)."""
    book, t24 = _js(js, 2)
    tv = {r.get("symbol"): r.get("quoteVolume") for r in (t24 if isinstance(t24, list) else []) if isinstance(r, dict)}
    out = _Rows()
    for r in book if isinstance(book, list) else []:
        nb = norm_base(r.get("symbol")) if isinstance(r, dict) else None
        if nb:
            row = _srow(r.get("bidPrice"), r.get("askPrice"), tv.get(r.get("symbol")), nb[1])
            if row:
                out.put(nb[0], row)
    return dict(out)


def _spot_list(rows, sym_key: str, bid_key: str, ask_key: str, turn_key: str, sym=lambda s: s) -> dict:
    out = _Rows()
    for r in rows:
        nb = norm_base(sym(r.get(sym_key))) if isinstance(r, dict) else None
        if nb:
            row = _srow(r.get(bid_key), r.get(ask_key), r.get(turn_key), nb[1])
            if row:
                out.put(nb[0], row)
    return dict(out)


def parse_bybit_spot(js, meta=None) -> dict:
    """[/v5/market/tickers?category=spot] (bid1Price, ask1Price, turnover24h)."""
    (tick,) = _js(js, 1)
    return _spot_list(_items(tick, "result", "list"), "symbol", "bid1Price", "ask1Price", "turnover24h")


def parse_bitget_spot(js, meta=None) -> dict:
    """[/api/v3/market/tickers?category=SPOT] (bid1Price, ask1Price, turnover24h; official example 2026-12-11)."""
    (tick,) = _js(js, 1)
    return _spot_list(_items(tick, "data"), "symbol", "bid1Price", "ask1Price", "turnover24h")


def _okx_spot_sym(inst) -> Optional[str]:
    if isinstance(inst, str) and inst.endswith("-USDT") and inst.count("-") == 1:
        return inst[:-len("-USDT")] + QUOTE
    return None


def parse_okx_spot(js, meta=None) -> dict:
    """[/api/v5/market/tickers?instType=SPOT] (bidPx, askPx, volCcy24h = quote-currency volume for SPOT; to be
    confirmed by `--probe`: BTC-USDT must show hundreds of millions)."""
    (tick,) = _js(js, 1)
    return _spot_list(_items(tick, "data"), "instId", "bidPx", "askPx", "volCcy24h", _okx_spot_sym)


@dataclass
class PerpVenue:
    name: str
    host: str
    paths: tuple
    parse: Callable
    meta_path: Optional[str] = None
    meta_parse: Optional[Callable] = None
    port: int = 443
    meta: dict = field(default_factory=dict)
    meta_t: float = 0.0


def default_venues() -> list:
    return [
        PerpVenue("binance", "fapi.binance.com",
                  ("/fapi/v1/premiumIndex", "/fapi/v1/ticker/bookTicker", "/fapi/v1/ticker/24hr"), parse_binance,
                  "/fapi/v1/fundingInfo", parse_binance_info),
        PerpVenue("bitget", "api.bitget.com", ("/api/v3/market/tickers?category=USDT-FUTURES",
                                               "/api/v3/market/current-fund-rate?category=USDT-FUTURES"), parse_bitget),
        PerpVenue("bybit", "api.bybit.com", ("/v5/market/tickers?category=linear",), parse_bybit),
        PerpVenue("okx", "www.okx.com", ("/api/v5/public/funding-rate?instId=ANY", "/api/v5/market/tickers?instType=SWAP",
                                         "/api/v5/public/mark-price?instType=SWAP"), parse_okx),
        PerpVenue("binance" + SPOT, "api.binance.com", ("/api/v3/ticker/bookTicker", "/api/v3/ticker/24hr?type=MINI"),
                  parse_binance_spot),
        PerpVenue("bitget" + SPOT, "api.bitget.com", ("/api/v3/market/tickers?category=SPOT",), parse_bitget_spot),
        PerpVenue("bybit" + SPOT, "api.bybit.com", ("/v5/market/tickers?category=spot",), parse_bybit_spot),
        PerpVenue("okx" + SPOT, "www.okx.com", ("/api/v5/market/tickers?instType=SPOT",), parse_okx_spot),
    ]


def snapshot(fetcher, v: PerpVenue, meta_every_s: float = 3600.0) -> dict:
    t0 = time.time_ns()
    try:
        if v.meta_path and (not v.meta or time.monotonic() - v.meta_t > meta_every_s):
            v.meta, v.meta_t = v.meta_parse(fetcher.get(v, v.meta_path)), time.monotonic()
        q = v.parse([fetcher.get(v, p) for p in v.paths], v.meta)
        if not q:
            raise RuntimeError("0 perps parsed (field names changed?)")
        return {"t0": t0, "t1": time.time_ns(), "q": q}
    except Exception as e:                                  # isolate: one venue failing never stops a round
        return {"t0": t0, "t1": time.time_ns(), "err": f"{type(e).__name__}: {e}"[:300]}


def _keep(snaps: dict) -> dict:
    """Spot rows only for coins with a perpetual somewhere this round, then the shared-coin rule (spread_scanner)."""
    perp = {b for n, s in snaps.items() if not n.endswith(SPOT) and "q" in s for b in s["q"]}
    for n, s in snaps.items():
        if n.endswith(SPOT) and "q" in s:
            s["q"] = {b: r for b, r in s["q"].items() if b in perp}
    return ss.keep_shared(snaps)


# ── recording ──────────────────────────────────────────────────────────────────────────────────────────────────────
def scan(venues: list, out: str, stop: threading.Event, fetcher, interval: float = 60.0, hours: Optional[float] = None,
         status_s: float = 600.0, min_free_gb: float = 5.0,
         free_bytes: Callable[[str], int] = lambda p: shutil.disk_usage(p).free, log: Callable[[str], None] = print,
         flush_s: float = 30.0, max_rounds: Optional[int] = None, kind: str = "funding") -> int:
    os.makedirs(out, exist_ok=True)
    writer = md.HourlyWriter(out, "rounds", flush_s=flush_s,
                             header=lambda: {"venues": [v.name for v in venues], "interval_s": interval, "kind": kind})
    pool = cf.ThreadPoolExecutor(max_workers=len(venues))
    end = time.monotonic() + hours * 3600 if hours else None
    ok, fail, nb = Counter(), Counter(), Counter()
    last_err: dict = {}
    t_status = time.monotonic()
    nxt = time.monotonic()
    rounds, code = 0, 0
    writer.meta(time.time_ns(), "start", venues=[v.name for v in venues], interval_s=interval)
    try:
        while not stop.is_set() and (max_rounds is None or rounds < max_rounds):
            if end and time.monotonic() >= end:
                log("scan time reached")
                break
            if free_bytes(out) < min_free_gb * 1e9:
                log(f"STOP: less than {min_free_gb} GB free on the data disk")
                code = EXIT_DISK_FULL
                break
            t_round = time.time_ns()
            futs = {v.name: pool.submit(snapshot, fetcher, v) for v in venues}
            snaps = {}
            for name, fu in futs.items():
                try:
                    snaps[name] = fu.result(timeout=max(5.0, interval * 0.8))
                except cf.TimeoutError:
                    snaps[name] = {"t0": t_round, "t1": time.time_ns(), "err": "slower than the round"}
            _keep(snaps)
            writer.write(t_round, json.dumps({"t": t_round, "v": snaps}, separators=(",", ":")))
            writer.flush_if_due()
            rounds += 1
            for name, s in snaps.items():
                if "err" in s:
                    fail[name] += 1
                    last_err[name] = s["err"]
                else:
                    ok[name] += 1
                    nb[name] = len(s["q"])
            if time.monotonic() - t_status >= status_s:
                t_status = time.monotonic()
                log(f"[{md.utc(time.time_ns())}] " + " | ".join(
                    f"{v.name} {ok[v.name]}/{ok[v.name] + fail[v.name]} ok {nb[v.name]} coins" for v in venues)
                    + f" | disk {writer.size() / 1e6:.0f} MB, free {free_bytes(out) / 1e9:.0f} GB")
                for name, e in last_err.items():
                    log(f"  {name} error: {e}")
                ok.clear(), fail.clear(), last_err.clear()
            nxt += interval
            delay = nxt - time.monotonic()
            if delay < 0:                                   # a slow round: skip ahead, never burst to catch up
                nxt, delay = time.monotonic(), 0
            stop.wait(delay)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        fetcher.close()
        writer.meta(time.time_ns(), "stop")
        writer.close()
    return code


# ── analysis ───────────────────────────────────────────────────────────────────────────────────────────────────────
class Sample:
    """Uniform subsample of a long stream: every stride-th item; the stride doubles when the cap is reached."""

    def __init__(self, cap: int = SAMPLE_CAP):
        self.xs, self.i, self.stride, self.cap = [], 0, 1, cap

    def add(self, x) -> None:
        if self.i % self.stride == 0:
            self.xs.append(x)
            if len(self.xs) > self.cap:
                self.xs, self.stride = self.xs[::2], self.stride * 2
        self.i += 1

    def q(self, p: float):
        return _q(self.xs, p)


class Track:
    """Settlements of one (venue, coin) from labelled observations (see module doc).

    B-16 (2026-12-09): a period's length comes from the spacing of the venue's labels whenever the switch was seen without
    a data gap (then exactly one settlement happened), not from the interval the venue reports: Binance's reported
    interval can disagree with its own schedule, which made every such settlement count as 'missed' and, the other way
    round, spread a rate over the wrong number of hours. Missed settlements are counted only across data gaps, with the
    last known spacing (else the reported interval) as the estimate, and their times are kept."""

    def __init__(self):
        self.label: Optional[int] = None
        self.last_t = 0
        self.last_rate = 0.0
        self.last_int = DEFAULT_INTERVAL_H                  # interval the venue reported at the last observation
        self.period_h: Optional[float] = None               # length of the current period from the label spacing
        self.settles: list = []                             # (T_ms, rate, period_h)
        self.missed = 0
        self.missed_at: list = []
        self.int_mismatch = 0                               # settlements whose label spacing != reported interval
        self.back = 0                                       # label moved backwards (B-19: >= FLAP_MIN = two contracts)
        self.stale = 0                                      # responses showing an already passed label (ignored)

    def _miss(self, T: int) -> None:
        self.missed += 1
        self.missed_at.append(T)

    def observe(self, t_ms: int, rate: float, next_ms: int, int_h: float) -> None:
        if self.label is not None and next_ms < self.label:
            if next_ms <= t_ms:
                self.stale += 1
                return                                      # a stale response still showing a passed settlement
            self.back += 1
        if self.label is not None and next_ms > self.label:
            T = self.label
            period = self.period_h if self.period_h is not None else self.last_int
            if self.period_h is not None and abs(self.period_h - self.last_int) > 1e-6:
                self.int_mismatch += 1
            if T - SETTLE_FRESH_MS <= self.last_t <= T + ROLL_GRACE_MS:
                self.settles.append((T, self.last_rate, period))
            else:
                self._miss(T)
            if t_ms - self.last_t <= CONT_MS:
                self.period_h = (next_ms - T) / H_MS        # seen without a gap: one settlement, the next period's length
            else:
                step = max(int(period * H_MS), H_MS)        # a reported 0 h must not loop forever
                for j in range(1, max(0, round((next_ms - T) / step) - 1) + 1):
                    self._miss(T + j * step)
                self.period_h = None
        self.label, self.last_t, self.last_rate, self.last_int = next_ms, t_ms, rate, int_h


def _accrual(settles: list, lo: int, hi: int) -> tuple:
    """(funding per hour, settlements) for settlements lo <= T < hi."""
    xs = [(r, h) for T, r, h in settles if lo <= T < hi]
    hours = sum(h for _, h in xs)
    return (sum(r for r, _ in xs) / hours if hours else None), len(xs)


def _q(xs: list, p: float) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, int(p * len(s)))]


def round_files(root: str, last_hours: Optional[float] = None) -> list:
    files = ss.round_files(root, None)
    if last_hours and files:
        since = md._file_hour_end_ns(os.path.basename(files[-1])) - int(last_hours * 3600e9)
        files = [f for f in files if md._file_hour_end_ns(os.path.basename(f)) > since]
    return files


def _collect(files: list, since_ns: Optional[int] = None, until_ns: Optional[int] = None, basis_every: int = 10,
             basis_cap: int = BASIS_CAP, progress=None) -> dict:
    tracks: dict = defaultdict(Track)                       # (venue, base) -> Track
    turn: dict = {}                                         # (venue, base) -> last 24 h turnover
    basis: dict = {}                                        # (base, a, b) -> Sample of (basis_bps, cost_short_a, cost_short_b)
    basis1: dict = {}                                       # (venue, base) -> Sample of (perp vs spot bps, entry cost bps)
    spot_seen: set = set()                                  # (perp venue, base) with a spot market on the same venue
    vst: dict = defaultdict(lambda: {"ok": 0, "err": 0, "coins": 0})
    sst: dict = defaultdict(lambda: {"ok": 0, "err": 0, "coins": 0})
    first = last = None
    n = 0
    for path in files:
        for ns, payload in md.read_file(path):
            if payload.startswith("#") or (since_ns is not None and ns < since_ns) or (until_ns is not None
                                                                                      and ns >= until_ns):
                continue
            try:
                rnd = json.loads(payload)
            except ValueError:
                continue
            t_ns = int(rnd.get("t", ns))                    # == ns: the writer stamps each line with its round time
            first = t_ns if first is None else min(first, t_ns)
            last = t_ns if last is None else max(last, t_ns)
            t_ms = t_ns // 1_000_000
            n += 1
            quotes, spots = {}, {}
            for v, s in (rnd.get("v") or {}).items():
                st = sst if v.endswith(SPOT) else vst
                if "q" not in s:
                    st[v]["err"] += 1
                    continue
                st[v]["ok"] += 1
                st[v]["coins"] = len(s["q"])
                if v.endswith(SPOT):
                    pv = v[:-len(SPOT)]
                    for b, r in s["q"].items():
                        if r[R_TURN] is not None:
                            turn[(v, b)] = r[R_TURN]
                        spots.setdefault(b, {})[pv] = r
                        spot_seen.add((pv, b))
                    continue
                for b, r in s["q"].items():
                    tracks[(v, b)].observe(t_ms, r[R_RATE], r[R_NEXT], r[R_INT])
                    if r[R_TURN] is not None:
                        turn[(v, b)] = r[R_TURN]
                    quotes.setdefault(b, {})[v] = r
            if n % basis_every == 1 or basis_every == 1:
                for b, vs in quotes.items():
                    for a, c in combinations(sorted(vs), 2):
                        ra, rc = vs[a], vs[c]
                        if ra[R_MARK] and rc[R_MARK]:
                            cost_a = (rc[R_ASK] / ra[R_BID] - 1) * 1e4 if ra[R_BID] and rc[R_ASK] else None
                            cost_c = (ra[R_ASK] / rc[R_BID] - 1) * 1e4 if rc[R_BID] and ra[R_ASK] else None
                            smp = basis.get((b, a, c))
                            if smp is None:
                                smp = basis[(b, a, c)] = Sample(basis_cap)
                            smp.add(((ra[R_MARK] / rc[R_MARK] - 1) * 1e4, cost_a, cost_c))
                for b, vs in quotes.items():
                    for v, r in vs.items():
                        sr = spots.get(b, {}).get(v)
                        ref = (sr[R_BID] + sr[R_ASK]) / 2 if sr else r[R_INDEX]     # index until spot is recorded
                        if r[R_MARK] and ref:
                            cost = (sr[R_ASK] / r[R_BID] - 1) * 1e4 if sr and r[R_BID] else None
                            smp = basis1.get((v, b))
                            if smp is None:
                                smp = basis1[(v, b)] = Sample(basis_cap)
                            smp.add(((r[R_MARK] / ref - 1) * 1e4, cost))
            if progress and n % 2000 == 0:
                progress(f"… {n:,} rounds, until {md.utc(t_ns)}")
    return {"tracks": tracks, "turn": turn, "basis": basis, "vst": vst, "first": first, "last": last, "n": n,
            "basis1": basis1, "spot_seen": spot_seen, "sst": sst}


def analyse(files: list, since_ns: Optional[int] = None, min_turnover: float = 5e6, fee_rt_bps: float = 22.0,
            max_dev_bps: float = 500.0, basis_every: int = 10, progress=None, basis_cap: int = BASIS_CAP,
            min_spot_turnover: float = 1e6) -> dict:
    col = _collect(files, since_ns, None, basis_every, basis_cap, progress)
    tracks, turn, basis, vst, first, last = (col[k] for k in ("tracks", "turn", "basis", "vst", "first", "last"))
    res = {"first_ns": first, "last_ns": last, "rounds": col["n"], "venues": {}, "pairs": [], "ranked": [],
           "basis_n_max": max((len(x.xs) for x in basis.values()), default=0),
           "carry1": [], "carry1_ranked": [], "spot_venues": {v: dict(s) for v, s in col["sst"].items()},
           "params": dict(min_turnover=min_turnover, fee_rt_bps=fee_rt_bps, max_dev_bps=max_dev_bps,
                          min_spot_turnover=min_spot_turnover)}
    for (v, b), tr in tracks.items():
        st = vst[v]
        st.setdefault("intervals", Counter())[tr.last_int] += 1
        st["stale"] = st.get("stale", 0) + tr.stale
        if tr.back >= FLAP_MIN:
            st["flap"] = st.get("flap", 0) + 1
            continue
        st["settles"] = st.get("settles", 0) + len(tr.settles)
        st["missed"] = st.get("missed", 0) + tr.missed
        st["mismatch"] = st.get("mismatch", 0) + tr.int_mismatch
    res["venues"] = {v: dict(s, settles=s.get("settles", 0), missed=s.get("missed", 0), mismatch=s.get("mismatch", 0),
                             flap=s.get("flap", 0), stale=s.get("stale", 0), intervals=dict(s.get("intervals", {})))
                     for v, s in vst.items()}
    if first is None:
        return res
    lo_ms, hi_ms = first // 1_000_000, last // 1_000_000
    mid = (lo_ms + hi_ms) // 2
    by_base = defaultdict(list)
    for (v, b) in tracks:
        by_base[b].append(v)
    for b, vs in sorted(by_base.items()):
        for a, c in combinations(sorted(vs), 2):
            bs = basis[(b, a, c)].xs if (b, a, c) in basis else []
            res["pairs"].append(_pair(b, a, c, tracks[(a, b)], tracks[(c, b)], turn, bs, lo_ms, mid, hi_ms + 1,
                                      min_turnover, fee_rt_bps, max_dev_bps))
    res["ranked"] = sorted((p for p in res["pairs"] if p["status"] == "ok"), key=lambda p: -p["oos_bps_day"])
    for (v, b) in sorted(col["spot_seen"]):
        if (v, b) in tracks:
            smp = col["basis1"].get((v, b))
            res["carry1"].append(_carry1(v, b, tracks[(v, b)], turn, smp.xs if smp else [], lo_ms, mid, hi_ms + 1,
                                         min_turnover, min_spot_turnover, max_dev_bps))
    res["carry1_ranked"] = sorted((p for p in res["carry1"] if p["status"] == "ok"), key=lambda p: -p["oos_bps_day"])
    return res


def _pair(b, a, c, ta: Track, tc: Track, turn: dict, bs: list, lo: int, mid: int, hi: int, min_turnover: float,
          fee: float, max_dev: float) -> dict:
    p = {"base": b, "a": a, "b": c, "status": "ok", "short": None, "long": None, "h1_bps_day": None,
         "oos_bps_day": None, "oos_pct_yr": None, "breakeven_days": None, "consistent": None, "basis_p10": None,
         "basis_p50": None, "basis_p90": None, "entry_bps_p50": None,
         "turnover_min": min(turn.get((a, b)) or 0.0, turn.get((c, b)) or 0.0)}
    marks = [x[0] for x in bs]
    if marks:
        p.update(basis_p10=_q(marks, 0.10), basis_p50=_q(marks, 0.50), basis_p90=_q(marks, 0.90))
    (fa1, na1), (fc1, nc1) = _accrual(ta.settles, lo, mid), _accrual(tc.settles, lo, mid)
    (fa2, na2), (fc2, nc2) = _accrual(ta.settles, mid, hi), _accrual(tc.settles, mid, hi)
    if ta.back >= FLAP_MIN or tc.back >= FLAP_MIN:
        p["status"] = "ambiguous"
    elif marks and abs(statistics.median(marks)) > max_dev:
        p["status"] = "identity"
    elif p["turnover_min"] < min_turnover:
        p["status"] = "liquidity"
    elif min(na1, nc1, na2, nc2) < 2:
        p["status"] = "data"
    if min(na1, nc1, na2, nc2) < 1:
        return p
    sp1, sp2 = 24e4 * (fa1 - fc1), 24e4 * (fa2 - fc2)       # bps/day for short a / long c
    sign = 1 if sp1 >= 0 else -1
    oos = sign * sp2
    p.update(short=a if sign > 0 else c, long=c if sign > 0 else a, h1_bps_day=sign * sp1, oos_bps_day=oos,
             oos_pct_yr=oos * 365 / 100, breakeven_days=fee / oos if oos > 0 else None)
    costs = [x[1] if sign > 0 else x[2] for x in bs]
    costs = [x for x in costs if x is not None]
    p["entry_bps_p50"] = _q(costs, 0.50)
    p["consistent"] = _consistent(ta, tc, sign, lo, hi)
    return p


def _positive_days(tr: Track, lo: int, hi: int) -> Optional[float]:
    """Share of UTC days (with settlements) whose funding was positive: the short perpetual received it."""
    days, good = 0, 0
    for d in range(lo // DAY_MS, hi // DAY_MS + 1):
        f, k = _accrual(tr.settles, d * DAY_MS, (d + 1) * DAY_MS)
        if k:
            days += 1
            good += f > 0
    return good / days if days else None


def _carry1(v: str, b: str, tr: Track, turn: dict, bs: list, lo: int, mid: int, hi: int, min_turnover: float,
            min_spot_turnover: float, max_dev: float) -> dict:
    """Long spot + short perpetual on venue v: side fixed (positive funding only), first half chooses, second judges."""
    fee = FEE1_RT_BPS.get(v, FEE1_DEFAULT_BPS)
    p = {"base": b, "venue": v, "status": "ok", "h1_bps_day": None, "oos_bps_day": None, "oos_pct_yr": None,
         "breakeven_days": None, "positive_days": None, "basis_p10": None, "basis_p50": None, "basis_p90": None,
         "entry_bps_p50": None, "turn_perp": turn.get((v, b)) or 0.0, "turn_spot": turn.get((v + SPOT, b)) or 0.0,
         "fee_rt": fee}
    marks = [x[0] for x in bs]
    if marks:
        p.update(basis_p10=_q(marks, 0.10), basis_p50=_q(marks, 0.50), basis_p90=_q(marks, 0.90))
    p["entry_bps_p50"] = _q([x[1] for x in bs if x[1] is not None], 0.50)
    (f1, n1), (f2, n2) = _accrual(tr.settles, lo, mid), _accrual(tr.settles, mid, hi)
    if tr.back >= FLAP_MIN:
        p["status"] = "ambiguous"
    elif marks and abs(statistics.median(marks)) > max_dev:
        p["status"] = "identity"
    elif p["turn_perp"] < min_turnover or p["turn_spot"] < min_spot_turnover:
        p["status"] = "liquidity"
    elif min(n1, n2) < 2:
        p["status"] = "data"
    if min(n1, n2) < 1:
        return p
    p["h1_bps_day"], p["oos_bps_day"] = 24e4 * f1, 24e4 * f2
    if f1 <= 0 and p["status"] == "ok":
        p["status"] = "negative"
    p["oos_pct_yr"] = p["oos_bps_day"] * 365 / 100
    p["breakeven_days"] = fee / p["oos_bps_day"] if p["oos_bps_day"] > 0 else None
    p["positive_days"] = _positive_days(tr, lo, hi)
    return p


def _consistent(ta: Track, tc: Track, sign: int, lo: int, hi: int) -> Optional[float]:
    """Share of UTC days (with settlements on both venues) whose funding difference follows the chosen side."""
    days, good = 0, 0
    for d in range(lo // DAY_MS, hi // DAY_MS + 1):
        (da, n1), (dc, n2) = _accrual(ta.settles, d * DAY_MS, (d + 1) * DAY_MS), _accrual(tc.settles, d * DAY_MS,
                                                                                          (d + 1) * DAY_MS)
        if n1 and n2:
            days += 1
            good += sign * (da - dc) > 0
    return good / days if days else None


def _n(x, fmt="{:.1f}") -> str:
    return "–" if x is None else fmt.format(x)


def _report_carry1(a: dict, top: int) -> list:
    out = ["## 4. Carry satu venue (beli spot + short perp di exchange yang sama; out-of-sample)", ""]
    if not a["spot_venues"]:
        return out + ["Di jendela ini belum ada data spot: scanner merekam ticker spot sejak versi 2026-12-11 (setelah restart "
                     "service).", ""]
    out += ["Spot: " + ", ".join(f"{v} {s['ok']:,} round ok / {s['err']:,} gagal" for v, s in sorted(a["spot_venues"].items()))
            + ". Hanya funding positif yang bisa diambil (short perp menerima); pasangan yang funding paruh 1-nya negatif "
            "perlu short spot dan tidak dihitung.", "",
            f"Sisi dan koin dipilih dari paruh 1, dinilai di paruh 2. bps/hari dari notional satu leg, sebelum fee. Turnover "
            f"min: perp ${a['params']['min_turnover'] / 1e6:g} juta, spot ${a['params']['min_spot_turnover'] / 1e6:g} juta.",
            "", "| Koin | Venue | Paruh 1 (bps/hari) | Paruh 2 (bps/hari) | Paruh 2 (%/tahun) | Fee buka+tutup (bps) | "
            "Hari balik fee | Hari positif | Premi perp vs spot p10 / p50 / p90 (bps) | Biaya masuk p50 (bps) | "
            "Turnover perp / spot ($ juta) |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    rk = a["carry1_ranked"]
    for p in rk[:top]:
        out.append(f"| {p['base']} | {p['venue']} | {_n(p['h1_bps_day'], '{:.2f}')} | {_n(p['oos_bps_day'], '{:.2f}')} | "
                   f"{_n(p['oos_pct_yr'])} % | {p['fee_rt']:g} | {_n(p['breakeven_days'])} | "
                   f"{_n(p['positive_days'] and 100 * p['positive_days'], '{:.0f}')} % | {_n(p['basis_p10'])} / "
                   f"{_n(p['basis_p50'])} / {_n(p['basis_p90'])} | {_n(p['entry_bps_p50'])} | "
                   f"{p['turn_perp'] / 1e6:,.1f} / {p['turn_spot'] / 1e6:,.1f} |")
    if not rk:
        out.append("| (tidak ada yang lolos) | | | | | | | | | | |")
    pos = [p for p in rk if p["oos_bps_day"] > 0]
    week = [p for p in pos if p["breakeven_days"] is not None and p["breakeven_days"] <= 7]
    steady = [p for p in week if (p["positive_days"] or 0) >= 0.7]
    why = Counter(p["status"] for p in a["carry1"] if p["status"] != "ok")
    names = {"negative": "funding paruh 1 negatif (perlu short spot)", "liquidity": "likuiditas perp/spot",
             "identity": "identitas (spot dan perp berbeda token?)", "ambiguous": "nama bentrok (B-19)",
             "data": "data kurang"}
    out += ["", f"Dari {len(rk)} koin × venue yang dinilai: {len(pos)} positif di paruh 2, {len(week)} menutup fee dalam "
            f"≤ 7 hari, {len(steady)} di antaranya positif pada ≥ 70 % hari. Dikecualikan: "
            + ", ".join(f"{names[k]} {why.get(k, 0):,}" for k in names) + ".", "",
            "**Premi perp vs spot** = mark perp / mid spot − 1 (sebelum spot terekam: mark / index). **Biaya masuk** = beli "
            "spot di ask, jual perp di bid, sekali; dibayar balik saat keluar seperti §2. Fee = taker tier dasar kedua leg, "
            "buka dan tutup (asumsi sampai tier akun dikonfirmasi, G-20). Modal pada leverage 1×: spot N + margin perp N = "
            "2N, jadi %/tahun dari modal ≈ separuh kolom %/tahun.", ""]
    return out


def report(a: dict, top: int = 30) -> str:
    P = a["params"]
    if a["first_ns"] is None:
        return "# Funding multi-venue — scanner REST\n\nBelum ada round: tidak ada data di direktori ini.\n"
    hours = (a["last_ns"] - a["first_ns"]) / 3.6e12
    out = ["# Funding multi-venue — scanner REST (path 1)", "",
           f"{md.utc(a['first_ns'])} → {md.utc(a['last_ns'])} ({hours:.1f} jam, {a['rounds']:,} round). Fee buka + tutup "
           f"kedua leg: **{P['fee_rt_bps']:g} bps** (asumsi taker dasar). Likuiditas minimal: turnover 24 jam "
           f"${P['min_turnover'] / 1e6:g} juta di KEDUA venue.", "", "## 1. Data", "",
           "| Venue | Round ok | Round gagal | Koin (round terakhir) | Settlement terdeteksi | Terlewat | Jarak label ≠ interval venue "
           "| Interval dilaporkan (jam: koin) |", "|---|---|---|---|---|---|---|---|"]
    for v, s in sorted(a["venues"].items()):
        iv = ", ".join(f"{h:g}: {k}" for h, k in sorted(s["intervals"].items()))
        out.append(f"| {v} | {s['ok']:,} | {s['err']:,} | {s['coins']:,} | {s['settles']:,} | {s['missed']:,} | "
                   f"{s.get('mismatch', 0):,} | {iv or '–'} |")
    out += ["", "Terlewat = settlement yang observasi terakhirnya basi atau labelnya macet, atau yang jatuh di celah data; "
            "tidak ditebak. Panjang periode diambil dari jarak label venue bila pergantiannya terlihat tanpa celah "
            "(B-16); kolom 'jarak label ≠ interval venue' menghitung settlement yang jaraknya berbeda dari interval yang "
            "dilaporkan venue. Koin dengan label bolak-balik (dua kontrak berbeda di bawah satu nama, B-19; dibuang dan "
            "tidak ikut dihitung di tabel ini): " + (", ".join(f"{v} {s.get('flap', 0)}" for v, s in sorted(a["venues"].items()))
                                                     or "–") + ". Respons basi (label yang sudah lewat, diabaikan "
            "agar settlement tidak terhitung dua kali): " + (", ".join(f"{v} {s.get('stale', 0)}" for v, s in
                                                                     sorted(a["venues"].items())) or "–") + ".", "",
            f"## 2. Peringkat pasangan (out-of-sample, {min(top, len(a['ranked']))} teratas dari {len(a['ranked'])})", "",
            "Sisi posisi dipilih dari **paruh pertama** jendela (short venue yang funding-nya lebih tinggi, long yang "
            "lain) dan dinilai hanya di **paruh kedua**. bps/hari dari notional satu leg, sebelum fee.", "",
            "| Koin | Pasangan | Short / long | Paruh 1 (bps/hari) | Paruh 2 (bps/hari) | Paruh 2 (%/tahun) | Hari balik fee "
            "| Hari searah | Basis mark p10 / p50 / p90 (bps) | Biaya masuk p50 (bps) | Turnover min ($ juta) |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]
    for p in a["ranked"][:top]:
        out.append(f"| {p['base']} | {p['a']}/{p['b']} | {p['short']} / {p['long']} | {_n(p['h1_bps_day'], '{:.2f}')} | "
                   f"{_n(p['oos_bps_day'], '{:.2f}')} | {_n(p['oos_pct_yr'])} % | {_n(p['breakeven_days'])} | "
                   f"{_n(p['consistent'] and 100 * p['consistent'], '{:.0f}')} % | {_n(p['basis_p10'])} / "
                   f"{_n(p['basis_p50'])} / {_n(p['basis_p90'])} | {_n(p['entry_bps_p50'])} | "
                   f"{p['turnover_min'] / 1e6:,.1f} |")
    if not a["ranked"]:
        out.append("| (tidak ada pasangan yang lolos filter) | | | | | | | | | | |")
    rk = a["ranked"]
    pos = [p for p in rk if p["oos_bps_day"] > 0]
    week = [p for p in pos if p["breakeven_days"] is not None and p["breakeven_days"] <= 7]
    steady = [p for p in week if (p["consistent"] or 0) >= 0.7]
    out += ["", f"Dari {len(rk)} pasangan yang dinilai: {len(pos)} positif di paruh 2, {len(week)} menutup fee dalam ≤ 7 "
            f"hari, {len(steady)} di antaranya searah pada ≥ 70 % hari.", "",
            "**Hari searah** = hari (UTC) ketika selisih funding mengikuti sisi yang dipilih. **Biaya masuk** = jual di bid "
            "venue short, beli di ask venue long, sekali (selisih harga + spread). Saat keluar selisih harga itu dibayar balik: "
            "biaya basis bersih = basis saat masuk − basis saat keluar, ditambah spread di kedua sisi; angka negatif di "
            "kolom ini bukan untung. **Hari balik fee** = fee buka + tutup ÷ paruh 2 bps/hari; spread dan perubahan basis "
            "tidak termasuk. **Basis** = "
            "mark venue pertama / venue kedua − 1. Hanya funding yang sudah settle yang dihitung.", "",
            "## 3. Dikecualikan", ""]
    why = Counter(p["status"] for p in a["pairs"] if p["status"] != "ok")
    names = {"ambiguous": "nama bentrok (label settlement bolak-balik: dua kontrak berbeda di bawah satu nama di satu "
             "venue, B-19)", "liquidity": "likuiditas (turnover di bawah batas)", "identity": "identitas (harga mark tidak "
             "sebanding: kemungkinan token berbeda di balik ticker sama)", "data": "data kurang (< 2 settlement per venue "
             "per paruh)"}
    for k in ("ambiguous", "liquidity", "identity", "data"):
        out.append(f"- {names[k]}: {why.get(k, 0):,} pasangan")
    out += ["", "**Batas:** funding hanya; risiko basis saat buka/tutup, likuidasi leg yang merugi, dan transfer modal "
            "antar venue belum dihitung. Satu jendela pasar; paruh 2 yang positif belum menjamin bulan berikutnya.", ""]
    out += _report_carry1(a, top)
    return "\n".join(out)


# ── forward test (G-11): choose on data before the cut with a fixed rule, then judge the choice on data after it ───────
def _select(b: str, a: str, c: str, ta: Track, tc: Track, turn: dict, bs: list, lo: int, hi: int, rule: dict):
    fa, na = _accrual(ta.settles, lo, hi)
    fc, nc = _accrual(tc.settles, lo, hi)
    if min(na, nc) < rule["min_settles"]:
        return None
    sp = 24e4 * (fa - fc)                                   # bps/day for short a / long c
    marks = [x[0] for x in bs]
    if sp == 0 or not marks or abs(statistics.median(marks)) > rule["max_dev_bps"]:
        return None
    sign = 1 if sp > 0 else -1
    width = _q(marks, 0.90) - _q(marks, 0.10)
    tmin = min(turn.get((a, b)) or 0.0, turn.get((c, b)) or 0.0)
    cons = _consistent(ta, tc, sign, lo, hi)
    if tmin < rule["min_turnover"] or width > rule["max_basis_width_bps"] or cons is None or cons < rule["min_consistent"]:
        return None
    return {"base": b, "a": a, "b": c, "short": a if sign > 0 else c, "long": c if sign > 0 else a,
            "spread_bps_day": abs(sp), "consistent": cons, "basis_width": width, "turnover_min": tmin}


def _day(ns: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ns / 1e9))


def _select1(v: str, b: str, tr: Track, turn: dict, bs: list, lo: int, hi: int, rule: dict):
    """Carry on one venue (long spot + short perp on v): FWD1_RULE on data before the cut."""
    f, n = _accrual(tr.settles, lo, hi)
    if n < rule["min_settles"] or f is None or f <= 0:
        return None                                         # negative funding would need a short spot position
    marks = [x[0] for x in bs]
    if not marks or abs(statistics.median(marks)) > rule["max_dev_bps"]:
        return None
    width = _q(marks, 0.90) - _q(marks, 0.10)
    tp, tsp = turn.get((v, b)) or 0.0, turn.get((v + SPOT, b)) or 0.0
    pos = _positive_days(tr, lo, hi)
    if (tp < rule["min_turnover"] or tsp < rule["min_spot_turnover"] or width > rule["max_basis_width_bps"]
            or pos is None or pos < rule["min_positive_days"]):
        return None
    return {"base": b, "a": v, "b": v + SPOT, "short": v, "long": v + SPOT, "spread_bps_day": 24e4 * f, "consistent": pos,
            "basis_width": width, "turnover_min": tp, "turnover_spot": tsp, "fee_rt": FEE1_RT_BPS.get(v, FEE1_DEFAULT_BPS)}


def forward(files: list, cut_ns: int, capital: float = 1000.0, fee_rt_bps: float = 22.0, rule: Optional[dict] = None,
            basis_every: int = 10, progress=None, mode: str = "pair") -> dict:
    """Pairs chosen by `rule` from rounds before `cut_ns` only; each is entered at the first round at or after the cut
    with quotes on both venues (sell the short venue's bid, buy the long venue's ask) and marked out at the last such round
    (buy the short venue's ask, sell the long venue's bid). Funding = settlements after the entry, short receives its
    rate, long pays its rate; settlements missed in data gaps are filled with that venue's mean settled rate in the
    window and counted. Leverage 1x per leg: capital = 2 x notional per leg, split equally over the entered pairs.
    mode="carry1": long spot + short perpetual on ONE venue (FWD1_RULE); the spot leg pays no funding, fee per venue."""
    rule = dict(FWD1_RULE if mode == "carry1" else FWD_RULE, **(rule or {}))
    sel = _collect(files, None, cut_ns, basis_every, BASIS_CAP, progress)
    fw = {"cut_ns": cut_ns, "sel_first_ns": sel["first"], "sel_last_ns": sel["last"], "rule": rule, "capital": capital,
          "fee_rt_bps": fee_rt_bps, "selected": [], "candidates": 0, "pairs_seen": 0, "ambiguous": 0, "eval_first_ns": None,
          "eval_last_ns": None, "per_leg_usd": None, "usd_total": 0.0, "usd_per_day": None, "pct_year": None,
          "eval_days": 0.0, "daily": [], "mode": mode}
    if sel["first"] is None:
        return fw
    lo, hi = sel["first"] // 1_000_000, cut_ns // 1_000_000
    by_base = defaultdict(list)
    for (v, b) in sel["tracks"]:
        by_base[b].append(v)
    cands = []
    flapping = {k for k, tr in sel["tracks"].items() if tr.back >= FLAP_MIN}
    fw["ambiguous"] = len({b for _, b in flapping})
    if mode == "carry1":
        for (v, b) in sorted(sel["spot_seen"]):
            if (v, b) not in sel["tracks"]:
                continue
            fw["pairs_seen"] += 1
            if (v, b) in flapping:
                continue                                    # data validity (B-19), not a performance filter
            smp = sel["basis1"].get((v, b))
            m = _select1(v, b, sel["tracks"][(v, b)], sel["turn"], smp.xs if smp else [], lo, hi, rule)
            if m:
                cands.append(m)
    for b, vs in (sorted(by_base.items()) if mode != "carry1" else ()):
        for a, c in combinations(sorted(vs), 2):
            fw["pairs_seen"] += 1
            if (a, b) in flapping or (c, b) in flapping:
                continue                                    # data validity (B-19), not a performance filter
            smp = sel["basis"].get((b, a, c))
            m = _select(b, a, c, sel["tracks"][(a, b)], sel["tracks"][(c, b)], sel["turn"], smp.xs if smp else [],
                        lo, hi, rule)
            if m:
                cands.append(m)
    fw["candidates"] = len(cands)
    seen: set = set()
    for m in sorted(cands, key=lambda x: -x["spread_bps_day"]):
        if rule["one_per_coin"] and m["base"] in seen:
            continue
        seen.add(m["base"])
        fw["selected"].append(m)
        if len(fw["selected"]) >= rule["top"]:
            break
    del sel
    _evaluate(files, cut_ns, fw, fee_rt_bps, progress)
    ent = [p for p in fw["selected"] if p["entered"]]
    fw.update(n_liq=0, usd_liq_hold=0.0, usd_liq_close=0.0)
    if ent:
        n_leg = capital / (2 * len(ent))
        fw["per_leg_usd"] = n_leg
        fw["usd_total"] = sum(p["net_bps"] for p in ent) / 1e4 * n_leg
        fw["n_liq"] = sum(1 for p in ent if p["liq_ns"] is not None)
        hold = [p["net_bps"] if p["liq_ns"] is None else p["net_liq_hold"] for p in ent]
        close = [p["net_bps"] if p["liq_ns"] is None else (p["net_liq_close"] if p["net_liq_close"] is not None
                                                            else p["net_liq_hold"]) for p in ent]
        fw["usd_liq_hold"] = sum(hold) / 1e4 * n_leg
        fw["usd_liq_close"] = sum(close) / 1e4 * n_leg
        days = sorted({d["day"] for p in ent for d in p["daily"]})
        for day in days:
            usd = 0.0
            for p in ent:
                rows = [d for d in p["daily"] if d["day"] <= day]
                if rows:
                    usd += rows[-1]["net_bps"] / 1e4 * n_leg
            fw["daily"].append({"day": day, "usd": usd})
    if fw["eval_first_ns"] is not None and fw["eval_last_ns"] > fw["eval_first_ns"]:
        fw["eval_days"] = (fw["eval_last_ns"] - fw["eval_first_ns"]) / (DAY_MS * 1e6)
        if ent:
            fw["usd_per_day"] = fw["usd_total"] / fw["eval_days"]
            fw["pct_year"] = fw["usd_per_day"] * 365 / capital * 100
    return fw


def _evaluate(files: list, cut_ns: int, fw: dict, fee: float, progress=None) -> None:
    sel = fw["selected"]
    need = {}
    for p in sel:
        need[(p["short"], p["base"])] = Track()
        need[(p["long"], p["base"])] = Track()
        p.update(entered=False, entry_ns=None, exit_ns=None, adv_short=0.0, adv_long=0.0, funding_bps=None,
                 price_bps=None, fee_bps=p.get("fee_rt", fee), net_bps=None, n_settles=(0, 0), missed=0, daily=[],
                 _days={}, _liq=None, liq_ns=None, net_liq_hold=None, net_liq_close=None)
    n = 0
    for path in files:
        for ns, payload in md.read_file(path):
            if payload.startswith("#") or ns < cut_ns:
                continue
            try:
                rnd = json.loads(payload)
            except ValueError:
                continue
            t_ns = int(rnd.get("t", ns))
            fw["eval_first_ns"] = t_ns if fw["eval_first_ns"] is None else fw["eval_first_ns"]
            fw["eval_last_ns"] = t_ns
            t_ms = t_ns // 1_000_000
            n += 1
            qs = {v: s.get("q") or {} for v, s in (rnd.get("v") or {}).items()}
            for (v, b), tr in need.items():
                r = qs.get(v, {}).get(b)
                if r:
                    if r[R_RATE] is not None:               # a spot leg has no funding
                        tr.observe(t_ms, r[R_RATE], r[R_NEXT], r[R_INT])
            for p in sel:
                rs, rl = qs.get(p["short"], {}).get(p["base"]), qs.get(p["long"], {}).get(p["base"])
                if not rs or not rl:
                    continue
                if not p["entered"]:
                    if not (rs[R_BID] and rl[R_ASK] and rs[R_MARK] and (rl[R_MARK] or p["long"].endswith(SPOT))):
                        continue
                    p.update(entered=True, entry_ns=t_ns, _in=(rs[R_BID], rl[R_ASK]), _m0=(rs[R_MARK], rl[R_MARK]))
                if rs[R_MARK]:
                    p["adv_short"] = max(p["adv_short"], rs[R_MARK] / p["_m0"][0] - 1)
                    if p["_liq"] is None and rs[R_MARK] / p["_m0"][0] - 1 >= LIQ_1X:
                        p["_liq"] = (t_ns, rl[R_BID])               # short leg liquidated; the long's bid right then
                if rl[R_MARK] and p["_m0"][1]:
                    p["adv_long"] = max(p["adv_long"], 1 - rl[R_MARK] / p["_m0"][1])
                if rs[R_ASK] and rl[R_BID]:
                    p["exit_ns"] = t_ns
                    p["_out"] = (rs[R_ASK], rl[R_BID])
                    p["_days"][_day(t_ns)] = (t_ms, rs[R_ASK], rl[R_BID])
            if progress and n % 2000 == 0:
                progress(f"… evaluasi {n:,} rounds, until {md.utc(t_ns)}")
    for p in sel:
        days, liq = p.pop("_days"), p.pop("_liq")
        if not p["entered"] or p["exit_ns"] is None:
            p["entered"] = False
            continue
        ts, tl = need[(p["short"], p["base"])], need[(p["long"], p["base"])]
        e, x = p["entry_ns"] // 1_000_000, p["exit_ns"] // 1_000_000
        rs_all = [r for T, r, _ in ts.settles if e < T <= x]
        rl_all = [r for T, r, _ in tl.settles if e < T <= x]
        mean_s = sum(rs_all) / len(rs_all) if rs_all else 0.0
        mean_l = sum(rl_all) / len(rl_all) if rl_all else 0.0
        in_s, in_l = p["_in"]

        def funding(t_end: int) -> float:
            got = sum(r for T, r, _ in ts.settles if e < T <= t_end) - sum(r for T, r, _ in tl.settles if e < T <= t_end)
            ms = sum(1 for T in ts.missed_at if e < T <= t_end)
            ml = sum(1 for T in tl.missed_at if e < T <= t_end)
            return (got + ms * mean_s - ml * mean_l) * 1e4

        def price(out_s: float, out_l: float) -> float:
            return ((in_s - out_s) / in_s + (out_l - in_l) / in_l) * 1e4

        p["funding_bps"] = funding(x)
        p["price_bps"] = price(*p["_out"])
        fee_p = p["fee_bps"]
        p["net_bps"] = p["funding_bps"] + p["price_bps"] - fee_p
        p["n_settles"] = (len(rs_all), len(rl_all))
        p["missed"] = sum(1 for T in ts.missed_at if e < T <= x) + sum(1 for T in tl.missed_at if e < T <= x)
        for day, (t_end, out_s, out_l) in sorted(days.items()):
            f = funding(t_end)
            p["daily"].append({"day": day, "funding_bps": f, "net_bps": f + price(out_s, out_l) - fee_p})
        if liq is not None:
            lt = liq[0] // 1_000_000
            f_liq = funding(lt)
            after = (sum(r for T, r, _ in tl.settles if lt < T <= x)
                     + sum(1 for T in tl.missed_at if lt < T <= x) * mean_l) * 1e4    # the long keeps paying its funding
            p["liq_ns"] = liq[0]
            p["net_liq_hold"] = f_liq - after - 1e4 + (p["_out"][1] - in_l) / in_l * 1e4 - fee_p
            p["net_liq_close"] = (f_liq - 1e4 + (liq[1] - in_l) / in_l * 1e4 - fee_p) if liq[1] else None


def _usd(x: float) -> str:
    return f"{'−' if x < 0 else ''}${abs(x):,.2f}"


def report_forward(fw: dict) -> str:
    R = fw["rule"]
    c1 = fw.get("mode") == "carry1"
    out = ["# Funding — uji ke depan " + ("carry satu venue (beli spot + short perp; aturan dikunci)" if c1 else
                                          "(aturan pemilihan dikunci)"), ""]
    if c1:
        rule = (f"Aturan (dikunci 2026-12-11 bersama titik potong 2026-12-14T00:00Z, yang saat itu masih di masa depan): "
                f"spot tersedia di venue yang sama sebelum titik potong; turnover 24 jam perp ≥ ${R['min_turnover'] / 1e6:g} "
                f"juta dan spot ≥ ${R['min_spot_turnover'] / 1e6:g} juta; funding rata-rata seleksi > 0 dan positif pada ≥ "
                f"{100 * R['min_positive_days']:.0f} % hari; lebar premi perp vs spot p10–p90 ≤ {R['max_basis_width_bps']:g} "
                f"bps; ≥ {R['min_settles']} settlement; {'satu venue per koin; ' if R['one_per_coin'] else ''}{R['top']} "
                "teratas menurut funding SELURUH jendela seleksi. Posisi: beli spot, short perp, venue yang sama.")
    else:
        rule = ""
    rule = rule or (f"Aturan (dikunci 2026-12-07 dan 2026-12-09, sebelum data evaluasi dibaca): turnover 24 jam ≥ "
            f"${R['min_turnover'] / 1e6:g} juta di kedua venue; searah pada ≥ {100 * R['min_consistent']:.0f} % hari; lebar "
            f"basis mark p10–p90 ≤ {R['max_basis_width_bps']:g} bps; ≥ {R['min_settles']} settlement per venue; "
            f"{'satu pasangan per koin; ' if R['one_per_coin'] else ''}{R['top']} teratas menurut selisih funding "
            "SELURUH jendela seleksi. Sisi: short venue yang funding-nya lebih tinggi.")
    if fw["sel_first_ns"] is None:
        return "\n".join(out + ["Tidak ada data seleksi sebelum titik potong.", ""])
    out += [f"Seleksi: {md.utc(fw['sel_first_ns'])} → {md.utc(fw['cut_ns'])}. " + (
            f"Evaluasi: {md.utc(fw['eval_first_ns'])} → {md.utc(fw['eval_last_ns'])} ({24 * fw['eval_days']:.1f} jam)."
            if fw["eval_first_ns"] is not None else "Evaluasi: belum ada data evaluasi sesudah titik potong."), "",
            rule, "", f"## 1. Pasangan terpilih ({len(fw['selected'])} dari {fw['candidates']:,} yang lolos aturan, "
            f"{fw['pairs_seen']:,} {'koin × venue' if c1 else 'pasangan'} dilihat; {fw['ambiguous']} koin dibuang karena "
            "nama bentrok, B-19)", ""]
    if c1:
        out += ["| Koin | Venue | Funding seleksi (bps/hari) | Hari positif | Lebar premi perp vs spot (bps) | "
                "Turnover perp / spot ($ juta) | Fee buka+tutup (bps) |", "|---|---|---|---|---|---|---|"]
        for p in fw["selected"]:
            out.append(f"| {p['base']} | {p['short']} | {p['spread_bps_day']:.2f} | {100 * p['consistent']:.0f} % | "
                       f"{p['basis_width']:.1f} | {p['turnover_min'] / 1e6:,.1f} / {p['turnover_spot'] / 1e6:,.1f} | "
                       f"{p['fee_rt']:g} |")
    else:
        out += ["| Koin | Pasangan | Short / long | Selisih seleksi (bps/hari) | Hari searah | Lebar basis (bps) | "
                "Turnover min ($ juta) |", "|---|---|---|---|---|---|---|"]
    for p in (fw["selected"] if not c1 else ()):
        out.append(f"| {p['base']} | {p['a']} / {p['b']} | {p['short']} / {p['long']} | {p['spread_bps_day']:.2f} | "
                   f"{100 * p['consistent']:.0f} % | {p['basis_width']:.1f} | {p['turnover_min'] / 1e6:,.1f} |")
    if not fw["selected"]:
        out.append("| (tidak ada pasangan yang lolos aturan) | | | | | | |")
    out += ["", "## 2. Hasil per pasangan (bps dari notional satu leg, leverage 1×)", "",
            "| Koin | Short / long | Masuk (UTC) | Settlement short / long | Terlewat | Funding | Harga masuk → keluar | "
            "Fee | **Net** | Gerak merugikan maks short / long |", "|---|---|---|---|---|---|---|---|---|---|"]
    for p in fw["selected"]:
        if not p.get("entered"):
            out.append(f"| {p['base']} | {p['short']} / {p['long']} | tidak masuk (tidak ada kutipan kedua venue) "
                       "| | | | | | | |")
            continue
        out.append(f"| {p['base']} | {p['short']} / {p['long']} | {md.utc(p['entry_ns'])} | {p['n_settles'][0]} / "
                   f"{p['n_settles'][1]} | {p['missed']} | {p['funding_bps']:.1f} | {p['price_bps']:.1f} | "
                   f"−{p['fee_bps']:g} | **{p['net_bps']:.1f}** | {100 * p['adv_short']:.1f} % / {100 * p['adv_long']:.1f} % |")
    out += ["", "**Harga masuk → keluar** = jual di bid / beli di ask saat masuk, kebalikannya pada round terakhir: memuat "
            "perubahan basis dan spread. **Terlewat** = settlement di celah data, diisi rata-rata settlement venue itu. "
            "**Gerak merugikan** = kenaikan mark terbesar untuk leg short, penurunan terbesar untuk leg long, sejak masuk: "
            "sekitar 50 % sudah cukup untuk melikuidasi leg short pada leverage 2× (pada 1× mendekati 100 %); angka ini menentukan "
            "berapa margin cadangan yang perlu." + (" Carry satu venue: leg long adalah spot (tanpa funding, tanpa "
            "likuidasi); bila spot tidak dihitung sebagai jaminan margin di akun itu, margin perp sendiri harus menahan gerak "
            "merugikan leg short." if c1 else ""), ""]
    liq = [p for p in fw["selected"] if p.get("entered") and p.get("liq_ns") is not None]
    out += [f"### Skenario likuidasi leg short pada leverage 1× (gerak naik ≥ {100 * LIQ_1X:.0f} %)", ""]
    if liq:
        out += ["| Koin | Short / long | Likuidasi (UTC) | Net bila leg long ditahan | Net bila leg long ditutup saat itu |",
                "|---|---|---|---|---|"]
        for p in liq:
            out.append(f"| {p['base']} | {p['short']} / {p['long']} | {md.utc(p['liq_ns'])} | {p['net_liq_hold']:.1f} | "
                       f"{_n(p['net_liq_close'], '{:.1f}')} |")
        out += ["", "Leg short kehilangan seluruh marginnya (−10.000 bps dari notional leg). **Ditahan**: leg long tetap "
                "terbuka sampai akhir data (membayar/menerima funding-nya sendiri, harga sampai round terakhir). "
                "**Ditutup**: leg long dijual di bid pada round likuidasi (butuh bot). Biaya likuidasi venue belum masuk.", ""]
    else:
        out += ["Tidak ada leg short yang mencapai batas likuidasi.", ""]
    out += ["## 3. Portofolio", ""]
    if fw["per_leg_usd"] is None:
        out += ["Belum ada pasangan yang masuk.", ""]
    else:
        out += [f"- Modal ${fw['capital']:,.0f}, {sum(1 for p in fw['selected'] if p.get('entered'))} pasangan, "
                f"${fw['per_leg_usd']:,.2f} per leg (leverage 1×).",
                f"- Net bila semua ditutup di akhir data: **{_usd(fw['usd_total'])}**"
                + (f" = {_usd(fw['usd_per_day'])}/hari = {fw['pct_year']:.1f} %/tahun dari modal."
                   if fw["usd_per_day"] is not None else "."),
                f"- Dengan likuidasi leg short 1× ({fw['n_liq']} pasangan): **{_usd(fw['usd_liq_hold'])}** bila leg long "
                f"ditahan, **{_usd(fw['usd_liq_close'])}** bila leg long ditutup saat likuidasi.",
                "- Fee buka + tutup sudah dipotong penuh walau jendela pendek: hasil hari-hari pertama tampak lebih buruk "
                "daripada posisi yang ditahan lama.", ""]
    out += ["## 4. Per hari (net portofolio bila ditutup di akhir hari itu)", "", "| Hari | $ |", "|---|---|"]
    for d in fw["daily"]:
        out.append(f"| {d['day']} | {_usd(d['usd'])} |")
    if not fw["daily"]:
        out.append("| – | – |")
    out += ["", "**Batas:** kutipan diambil tiap 60 s (bukan isi order nyata); funding dihitung dari notional saat masuk; "
            "transfer modal antar venue, rate limit, dan legalitas (G-18) di luar model.", ""]
    return "\n".join(out)


# ── probe ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def probe(venues: list, fetcher, log: Callable[[str], None] = print) -> int:
    bad = 0
    for v in venues:
        s = snapshot(fetcher, v)
        if "err" in s:
            bad += 1
            log(f"FAIL {v.name:8s} {s['err']}")
            continue
        q = s["q"]
        if v.name.endswith(SPOT):
            sample = "; ".join(f"{b} bid {q[b][R_BID]} ask {q[b][R_ASK]}, turnover {q[b][R_TURN]}" for b in ("BTC", "ETH")
                               if b in q)
            log(f"OK   {v.name:12s} {len(q):4d} spot in {(s['t1'] - s['t0']) / 1e6:5.0f} ms | {sample}")
            continue
        ivs = Counter(r[R_INT] for r in q.values())
        sample = "; ".join(f"{b} rate {q[b][R_RATE] * 1e4:+.2f} bps / {q[b][R_INT]:g} h, next {md.utc(q[b][R_NEXT] * 10**6)}, "
                           f"mark {q[b][R_MARK]}, bid {q[b][R_BID]} ask {q[b][R_ASK]}, turnover {q[b][R_TURN]}"
                           for b in ("BTC", "ETH") if b in q)
        log(f"OK   {v.name:8s} {len(q):4d} perps in {(s['t1'] - s['t0']) / 1e6:5.0f} ms | intervals "
            f"{dict(sorted(ivs.items()))} | {sample}")
    fetcher.close()
    return 1 if bad else 0


def _parse_utc(s: str) -> int:
    v = s.strip().rstrip("Zz").replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return calendar.timegm(time.strptime(v, fmt)) * 10**9
        except ValueError:
            pass
    raise argparse.ArgumentTypeError(f"not a UTC time like 2026-12-07T15:00Z: {s!r}")


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="fscan", help="output directory for recording (default ./fscan)")
    ap.add_argument("--probe", action="store_true", help="fetch every venue once and show what parsed")
    ap.add_argument("--report", metavar="DIR", help="analyse a recording directory instead of recording")
    ap.add_argument("--last-hours", type=float, default=None, help="with --report: only the last N hours of data")
    ap.add_argument("--venues", default=",".join(v.name for v in default_venues()))
    ap.add_argument("--interval", type=float, default=60.0, help="seconds between snapshots (default 60, minimum 15)")
    ap.add_argument("--hours", type=float, default=None, help="stop recording after N hours")
    ap.add_argument("--min-free-gb", type=float, default=5.0)
    ap.add_argument("--min-turnover", type=float, default=5e6, help="with --report: 24 h turnover in USD on both venues")
    ap.add_argument("--fee-rt-bps", type=float, default=22.0, help="with --report: open + close fee, both legs")
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--forward-from", type=_parse_utc, default=None, metavar="UTC",
                    help="with --report: forward test, choose on data before this time (e.g. 2026-12-07T15:00Z)")
    ap.add_argument("--capital", type=float, default=1000.0, help="with --forward-from: capital in USD (default 1000)")
    ap.add_argument("--carry1", action="store_true",
                    help="with --forward-from: carry on one venue, long spot + short perp (locked cut 2026-12-14T00:00Z)")
    a = ap.parse_args(argv)
    if a.carry1 and a.forward_from is None:
        ap.error("--carry1 needs --forward-from (the locked cut is 2026-12-14T00:00Z)")
    if a.forward_from is not None:
        if not a.report:
            ap.error("--forward-from needs --report DIR")
        if a.last_hours is not None:
            ap.error("--forward-from uses all data before the cut; drop --last-hours")
        if a.capital <= 0:
            ap.error("--capital must be > 0")
        fw = forward(round_files(a.report), a.forward_from, a.capital, a.fee_rt_bps,
                     progress=lambda m: print(m, file=sys.stderr, flush=True), mode="carry1" if a.carry1 else "pair")
        print(report_forward(fw))
        return 0
    if a.report:
        if a.last_hours is not None and a.last_hours <= 0:
            ap.error("--last-hours must be > 0")
        res = analyse(round_files(a.report, a.last_hours), min_turnover=a.min_turnover, fee_rt_bps=a.fee_rt_bps,
                      progress=lambda m: print(m, file=sys.stderr, flush=True))
        print(report(res, a.top))
        return 0
    known = {v.name: v for v in default_venues()}
    names = [x.strip() for x in a.venues.split(",") if x.strip()]
    if len(names) < 2 or any(x not in known for x in names):
        ap.error(f"--venues: at least two of {','.join(known)}")
    if a.interval < 15:
        ap.error("--interval must be >= 15 s (venue rate limits; funding moves over hours)")
    if a.hours is not None and a.hours <= 0:
        ap.error("--hours must be > 0")
    venues = [known[x] for x in names]
    fetcher = ss.Fetcher(ssl.create_default_context(), 20.0)
    if a.probe:
        return probe(venues, fetcher)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    print(f"scanning {', '.join(names)} every {a.interval:g} s into {os.path.abspath(a.out)}", flush=True)
    return scan(venues, a.out, stop, fetcher, interval=a.interval, hours=a.hours, min_free_gb=a.min_free_gb,
                log=lambda m: print(m, flush=True))


if __name__ == "__main__":
    sys.exit(main())
