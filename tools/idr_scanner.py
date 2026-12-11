#!/usr/bin/env python3
"""
ArbEngine Stage 2, path 3 — a local IDR exchange (Indodax) vs Binance spot. Is a coin priced differently in rupiah than
abroad, often and long enough to pay three taker fees? Stdlib only, public REST only, no API key, never trades.

  python3 tools/idr_scanner.py --probe                          # hit both venues once, show what parses (run first)
  python3 tools/idr_scanner.py --out ~/idrscan                  # one snapshot of both every 10 s
  python3 tools/idr_scanner.py --report ~/idrscan --last-hours 168

Every round (the funding scanner's loop and file format): Indodax /api/ticker_all (best bid/ask of every IDR pair, one
request; Indodax allows 180 requests/minute) with fees and status from /api/pairs (hourly), and Binance spot
/api/v3/ticker/bookTicker. Rows:  Indodax [bid_idr, ask_idr, vol_idr_24h, taker_fee_bps | None, status bits];
Binance [bid, ask, bid_qty, ask_qty]; Binance also carries a USDT=1 anchor so the local USDT/IDR book is kept.

The trade is three taker legs, converted through the LOCAL USDT/IDR book (no bank FX rate involved):
  A  buy the coin on Indodax (IDR), sell it on Binance (USDT), sell the USDT on Indodax (IDR):
     net = Binance bid x USDT/IDR bid / Indodax ask - 1 - fee(coin, Indodax) - fee(Binance) - fee(USDT/IDR, Indodax)
  B  buy on Binance, sell on Indodax, buy USDT back on Indodax: net = Indodax bid / (Binance ask x USDT/IDR ask) - 1 - fees
Executing it needs inventory on both venues (coin + IDR locally, coin + USDT on Binance) and periodic rebalancing by
transfer, whose fees and minutes are NOT in the net. Pairs under maintenance, suspended or with deposits disabled are not
counted (the inventory could not be rebalanced). A mid-price premium beyond --max-dev-bps means a different token behind
the same ticker (common for small coins) and is excluded. Ticker rows carry no sizes: capacity is the 24 h volume only.
"""
from __future__ import annotations

import argparse
import os
import signal
import ssl
import sys
import threading
from collections import Counter, defaultdict
from typing import Callable, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import funding_scanner as fs  # noqa: E402  (PerpVenue, snapshot, scan loop, round_files, value parsers)
import md_recorder as md  # noqa: E402
import spread_scanner as ss  # noqa: E402  (Fetcher)

ST_MAINT, ST_SUSPENDED, ST_NO_DEPOSIT = 1, 2, 4
SAMPLE_CAP = 1024
# Depth (2026-12-11): how many dollars a positive round could take. Pairs: the liquid coins plus the two with the most
# positive rounds after taxes (STRK, APE) and the shared USDT/IDR book. 8 calls per round: 48/min at 10 s, plus ticker_all
# 6/min, inside Indodax's 180 public requests per minute even at the 5 s minimum interval.
DEPTH_COINS = ("BTC", "USDT", "ETH", "SOL", "XRP", "DOGE", "STRK", "APE")
DEPTH_LEVELS = 20
CLUSTER_K = 5          # this many coins positive in one round and direction at once looks like a stale/odd quote, not a gap
DIRS = {"A": "beli Indodax → jual Binance", "B": "beli Binance → jual Indodax"}
_f, _pos = fs._f, fs._pos


def _true(x) -> bool:
    return x is True or (isinstance(x, (int, float)) and x != 0) or (isinstance(x, str) and x.strip().lower() in ("1", "true", "yes"))


# ── parsers. Indodax fields from the official public REST docs (2026-12-01); `--probe` on the VM is the ground truth ──
def parse_indodax_pairs(j) -> dict:
    """/api/pairs -> {BASE: {"taker": bps | None, "maker": bps | None, "status": bits}} for IDR pairs."""
    out = {}
    for r in j if isinstance(j, list) else []:
        if not isinstance(r, dict) or str(r.get("base_currency", "")).lower() != "idr":
            continue
        base = str(r.get("traded_currency", "")).upper()
        if not base:
            continue
        tk, mk = _f(r.get("trade_fee_percent_taker")), _f(r.get("trade_fee_percent_maker"))
        st = (ST_MAINT if _true(r.get("is_maintenance")) else 0) | (ST_SUSPENDED if _true(r.get("is_market_suspended")) else 0) \
            | (ST_NO_DEPOSIT if _true(r.get("disable_deposit")) else 0)
        out[base] = {"taker": None if tk is None else tk * 100, "maker": None if mk is None else mk * 100, "status": st}
    return out


def parse_indodax(js, meta=None) -> dict:
    """[/api/ticker_all] -> {BASE: [bid_idr, ask_idr, vol_idr, taker_fee_bps | None, status, server_time_s | None]}
    (IDR pairs only). server_time (recorded since 2026-12-09) is ONE value per response, the same for every ticker, in
    whole seconds: when Indodax built the (cached) ticker_all response, so fetch time - server_time = age of that cache
    (+ clock offset, + up to 1 s of truncation). Older rows have 5 fields."""
    (j,) = fs._js(js, 1)
    tick = j.get("tickers") if isinstance(j, dict) else None
    out = {}
    for key, r in (tick.items() if isinstance(tick, dict) else ()):
        if not isinstance(r, dict) or not isinstance(key, str) or not key.endswith("_idr"):
            continue
        base = key[:-4].upper()
        bid, ask = _pos(r.get("buy")), _pos(r.get("sell"))
        if not base or not bid or not ask or bid > ask:
            continue
        m = (meta or {}).get(base, {})
        out[base] = [bid, ask, _pos(r.get("vol_idr")), m.get("taker"), m.get("status", 0), _pos(r.get("server_time"))]
    return out


def _levels(rows) -> list:
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, (list, tuple)) and len(r) >= 2:
            p, a = _pos(r[0]), _pos(r[1])
            if p and a:
                out.append([p, a])
        if len(out) >= DEPTH_LEVELS:
            break
    return out


def make_depth_parser(coins: tuple) -> Callable:
    """[/api/depth/{coin}idr ...] in `coins` order -> {COIN: {"b": [[price_idr, amount], ...], "a": [...]}} (top
    DEPTH_LEVELS each side). Official docs: {"buy": [[price, "amount"], ...], "sell": [...]}."""
    def parse(js, meta=None) -> dict:
        out = {}
        for coin, j in zip(coins, fs._js(js, len(coins))):
            if not isinstance(j, dict):
                continue
            b, a = _levels(j.get("buy")), _levels(j.get("sell"))
            if b or a:
                out[coin] = {"b": b, "a": a}
        return out
    return parse


def capacity_b(bids: list, usdt_asks: list, bn_ask: float, bn_qty: Optional[float], f_idx: float, f_usdt: float,
               f_bn: float, t_idx: float = 0.0, t_bn: float = 0.0) -> tuple:
    """Direction B on the books: sell the coin into Indodax bids, buy USDT from the Indodax USDT/IDR asks with the
    rupiah, buy the coin back on Binance at its ask (size capped at the Binance top-of-book quantity). Walks both
    Indodax books together and stops at the first chunk whose marginal gain is <= 0. Fees and taxes in bps.
    Returns (coin quantity, notional in USDT at the Binance ask, gain in USDT)."""
    keep, ukeep = 1 - (f_idx + t_idx) / 1e4, 1 - f_usdt / 1e4
    cost = bn_ask * (1 + (f_bn + t_bn) / 1e4)
    lv = sorted(([float(p), float(a)] for p, a in bids), key=lambda x: -x[0])
    us = sorted(([float(p), float(a)] for p, a in usdt_asks), key=lambda x: x[0])
    cap = bn_qty if bn_qty else float("inf")
    q = usd = gain = 0.0
    i = j = 0
    while i < len(lv) and j < len(us) and q < cap:
        p, P = lv[i][0], us[j][0]
        m = p * keep / P * ukeep - cost
        if m <= 0:
            break
        x = min(lv[i][1], us[j][1] * P / (p * keep), cap - q)
        q, usd, gain = q + x, usd + x * bn_ask, gain + x * m
        lv[i][1] -= x
        us[j][1] -= x * p * keep / P
        if lv[i][1] <= 1e-12:
            i += 1
        if us[j][1] <= 1e-9:
            j += 1
    return q, usd, gain


def parse_binance_spot(js, meta=None) -> dict:
    """[/api/v3/ticker/bookTicker] -> {BASE: [bid, ask, bid_qty, ask_qty]} for USDT pairs, plus a USDT = 1 anchor
    (only when something parsed: a failed request must stay a failure)."""
    (j,) = fs._js(js, 1)
    out = {}
    for r in j if isinstance(j, list) else []:
        if not isinstance(r, dict):
            continue
        sym = str(r.get("symbol", ""))
        base = sym[:-4] if sym.endswith("USDT") else ""
        bid, ask = _pos(r.get("bidPrice")), _pos(r.get("askPrice"))
        if base and bid and ask and bid <= ask:
            out[base] = [bid, ask, _pos(r.get("bidQty")), _pos(r.get("askQty"))]
    if out:
        out["USDT"] = [1.0, 1.0, None, None]
    return out


def default_venues() -> list:
    return [fs.PerpVenue("indodax", "indodax.com", ("/api/ticker_all",), parse_indodax, "/api/pairs", parse_indodax_pairs),
            fs.PerpVenue("binance", "api.binance.com", ("/api/v3/ticker/bookTicker",), parse_binance_spot),
            fs.PerpVenue("indodax_depth", "indodax.com", tuple(f"/api/depth/{c.lower()}idr" for c in DEPTH_COINS),
                         make_depth_parser(DEPTH_COINS))]


# ── analysis ───────────────────────────────────────────────────────────────────────────────────────────────────────
def _Sample() -> fs.Sample:
    return fs.Sample(SAMPLE_CAP)


class _Art:
    """Stale-quote check per direction: positive coin-rounds, how many came with >= CLUSTER_K coins positive in the
    same round, and for positives the Binance mid move and the USDT/IDR mid move since the previous round and the age of
    the Indodax response. Many coins at once with a USDT/IDR jump points at the shared USDT/IDR book, with a Binance move
    or an old response at a stale Indodax ticker."""

    def __init__(self):
        self.pos = self.clustered = self.k_max = 0
        self.mv, self.umv, self.age = _Sample(), _Sample(), _Sample()

    def round(self, hits: list, cluster_k: int, umv: Optional[float]) -> None:
        k = len(hits)
        self.k_max = max(self.k_max, k)
        for mv, age in hits:
            self.pos += 1
            self.clustered += k >= cluster_k
            if mv is not None:
                self.mv.add(mv)
            if umv is not None:
                self.umv.add(umv)
            if age is not None:
                self.age.add(age)

    def stats(self) -> dict:
        return {"pos": self.pos, "clustered": self.clustered, "k_max": self.k_max, "mv_pos_p50": self.mv.q(0.5),
                "umv_pos_p50": self.umv.q(0.5), "age_pos_p50": self.age.q(0.5)}


class _Dir:
    def __init__(self):
        self.rounds = self.pos = self.episodes = 0
        self.net, self.durs = _Sample(), _Sample()
        self.net_max: Optional[float] = None
        self.run = 0
        self.run_t0 = self.run_t1 = 0

    def brk(self, min_rounds: int) -> None:
        if self.run >= min_rounds:
            self.episodes += 1
            self.durs.add((self.run_t1 - self.run_t0) / 1e9)
        self.run = 0

    def step(self, t: int, net: float, min_net: float, min_rounds: int) -> None:
        self.rounds += 1
        self.net.add(net)
        self.net_max = net if self.net_max is None else max(self.net_max, net)
        if net >= min_net:
            self.pos += 1
            if self.run == 0:
                self.run_t0 = t
            self.run += 1
            self.run_t1 = t
        else:
            self.brk(min_rounds)

    def stats(self, days: float) -> dict:
        return {"rounds": self.rounds, "pos_share": self.pos / self.rounds if self.rounds else 0.0,
                "net_p50": self.net.q(0.5), "net_p90": self.net.q(0.9), "net_max": self.net_max,
                "episodes": self.episodes, "eps_per_day": self.episodes / days if days else 0.0,
                "dur_s_p50": self.durs.q(0.5)}


def _capacity_result(cap: dict, close, first, last, t_idx: float, t_bn: float) -> dict:
    days = (last - first) / 86_400e9 if first is not None and last > first else 0.0
    coins = {}
    for b, st in cap.items():
        close(st)
        coins[b] = {"events": st["events"], "usd_total": st["total"], "usd_best": st["best"],
                    "notional_best": st["best_usd"], "usd_p50": fs._q(st["sizes"], 0.5)}
    total = sum(c["usd_total"] for c in coins.values())
    return {"coins": coins, "days": days, "usd_total": total, "usd_per_day": total / days if days else None,
            "tax_idx_bps": t_idx, "tax_bn_bps": t_bn}


def round_files(root: str, last_hours: Optional[float] = None) -> list:
    return fs.round_files(root, last_hours)


def analyse(files: list, since_ns: Optional[int] = None, bn_fee_bps: float = 10.0, idx_fee_bps: float = 30.0,
            min_net_bps: float = 0.0, min_rounds: int = 2, max_dev_bps: float = 1000.0, min_vol_usd: float = 50_000.0,
            progress=None, cluster_k: int = CLUSTER_K, tax_idx_bps: float = 0.0, tax_bn_bps: float = 0.0) -> dict:
    import json
    cap: dict = {}                                          # coin -> capacity events (direction B, from depth)
    dep_first = dep_last = None

    def close(st):
        if st["cur"] is not None:
            g, usd = st["cur"]
            st["events"] += 1
            st["total"] += g
            st["sizes"].append(g)
            if g > st["best"]:
                st["best"], st["best_usd"] = g, usd
            st["cur"] = None

    coins: dict = defaultdict(lambda: {"A": _Dir(), "B": _Dir(), "prem": _Sample(), "blocked_rounds": 0,
                                       "identity_rounds": 0, "vol_usd": None, "fee": None, "seen": -2, "bn_mid": None})
    art = {"A": _Art(), "B": _Art()}
    mv_all, umv_all, age_all = _Sample(), _Sample(), _Sample()
    u_prev = (-2, None)                                     # (round index, USDT/IDR mid)
    vst: dict = defaultdict(lambda: {"ok": 0, "err": 0})
    first = last = None
    n = no_usdt = 0
    usdt_fee = None
    for path in files:
        for ns, payload in md.read_file(path):
            if payload.startswith("#") or (since_ns is not None and ns < since_ns):
                continue
            try:
                rnd = json.loads(payload)
            except ValueError:
                continue
            t = int(rnd.get("t", ns))
            first, last = (t if first is None else min(first, t)), (t if last is None else max(last, t))
            n += 1
            v = rnd.get("v") or {}
            for name, s in v.items():
                vst[name]["err" if "q" not in s else "ok"] += 1
            idx, bn = (v.get("indodax") or {}).get("q"), (v.get("binance") or {}).get("q")
            if not idx or not bn:
                continue
            u = idx.get("USDT")
            if not u:
                no_usdt += 1
                continue
            ub, ua = u[0], u[1]
            umid = (ub + ua) / 2
            umv = abs(umid / u_prev[1] - 1) * 1e4 if u_prev[0] == n - 1 and u_prev[1] else None
            u_prev = (n, umid)
            if umv is not None:
                umv_all.add(umv)
            usdt_fee = u[3] if u[3] is not None else idx_fee_bps
            t1 = (v.get("indodax") or {}).get("t1")
            hits = {"A": [], "B": []}
            for b, r in idx.items():
                if b == "USDT" or b not in bn:
                    continue
                c = coins[b]
                bmid = (bn[b][0] + bn[b][1]) / 2
                mv = abs(bmid / c["bn_mid"] - 1) * 1e4 if c["seen"] == n - 1 and c["bn_mid"] else None
                c["bn_mid"] = bmid
                if c["seen"] != n - 1:                       # missing from the previous round: an episode cannot span it
                    c["A"].brk(min_rounds), c["B"].brk(min_rounds)
                c["seen"] = n
                if r[4]:
                    c["blocked_rounds"] += 1
                    c["A"].brk(min_rounds), c["B"].brk(min_rounds)
                    continue
                br = bn[b]
                prem = (((r[0] + r[1]) / 2 / umid) / ((br[0] + br[1]) / 2) - 1) * 1e4
                if abs(prem) > max_dev_bps:
                    c["identity_rounds"] += 1
                    c["A"].brk(min_rounds), c["B"].brk(min_rounds)
                    continue
                c["prem"].add(prem)
                fc = r[3] if r[3] is not None else idx_fee_bps
                fees = fc + bn_fee_bps + usdt_fee + tax_idx_bps + tax_bn_bps
                age = t1 / 1e9 - r[5] if t1 and len(r) > 5 and r[5] else None
                if mv is not None:
                    mv_all.add(mv)
                if age is not None:
                    age_all.add(age)
                for d, net in (("A", ((br[0] * ub) / r[1] - 1) * 1e4 - fees), ("B", (r[0] / (br[1] * ua) - 1) * 1e4 - fees)):
                    c[d].step(t, net, min_net_bps, min_rounds)
                    if net >= min_net_bps:
                        hits[d].append((mv, age))
                c["vol_usd"] = r[2] / umid if r[2] else None
                c["fee"] = fc
            for d in ("A", "B"):
                art[d].round(hits[d], cluster_k, umv)
            dep = (v.get("indodax_depth") or {}).get("q")
            if dep and dep.get("USDT"):
                dep_first = t if dep_first is None else dep_first
                dep_last = t
                for b, dd in dep.items():
                    r = idx.get(b)
                    if b == "USDT" or b not in bn or not r or r[4]:
                        continue
                    br = bn[b]
                    fc = r[3] if r[3] is not None else idx_fee_bps
                    g = capacity_b(dd["b"], dep["USDT"]["a"], br[1], br[3] if len(br) > 3 else None, fc, usdt_fee,
                                   bn_fee_bps, tax_idx_bps, tax_bn_bps)
                    st = cap.setdefault(b, {"events": 0, "total": 0.0, "best": 0.0, "best_usd": 0.0, "cur": None,
                                            "last_n": -2, "sizes": []})
                    if g[2] > 0:
                        if st["last_n"] != n - 1:
                            close(st)
                        if st["cur"] is None or g[2] > st["cur"][0]:
                            st["cur"] = [g[2], g[1]]
                        st["last_n"] = n                    # a losing round leaves last_n: the next win starts anew
            if progress and n % 20000 == 0:
                progress(f"… {n:,} rounds, until {md.utc(t)}")
    days = (last - first) / 86_400e9 if first is not None and last > first else 0.0
    res = {"first_ns": first, "last_ns": last, "rounds": n, "no_usdt_rounds": no_usdt, "venues": dict(vst),
           "usdt_fee": usdt_fee, "coins": {}, "ranked": [],
           "capacity": _capacity_result(cap, close, dep_first, dep_last, tax_idx_bps, tax_bn_bps),
           "artifact": {"A": art["A"].stats(), "B": art["B"].stats(), "cluster_k": cluster_k,
                        "mv_all_p50": mv_all.q(0.5), "umv_all_p50": umv_all.q(0.5), "age_all_p50": age_all.q(0.5)},
           "params": dict(bn_fee_bps=bn_fee_bps, idx_fee_bps=idx_fee_bps, min_net_bps=min_net_bps, min_rounds=min_rounds,
                          max_dev_bps=max_dev_bps, min_vol_usd=min_vol_usd, tax_idx_bps=tax_idx_bps,
                          tax_bn_bps=tax_bn_bps)}
    for b, c in coins.items():
        c["A"].brk(min_rounds), c["B"].brk(min_rounds)
        res["coins"][b] = {"A": c["A"].stats(days), "B": c["B"].stats(days), "prem_p10": c["prem"].q(0.1),
                           "prem_p50": c["prem"].q(0.5), "prem_p90": c["prem"].q(0.9), "blocked_rounds": c["blocked_rounds"],
                           "identity_rounds": c["identity_rounds"], "vol_usd": c["vol_usd"], "fee": c["fee"]}
    for b, c in res["coins"].items():
        if (c["vol_usd"] or 0) < min_vol_usd:
            continue
        for d in ("A", "B"):
            if c[d]["rounds"] and c[d]["pos_share"] > 0:
                res["ranked"].append((b, d, c[d]))
    res["ranked"].sort(key=lambda x: (-x[2]["pos_share"], -(x[2]["net_p50"] or 0)))
    return res


def _n(x, fmt="{:.1f}") -> str:
    return "–" if x is None else fmt.format(x)


def _report_capacity(c: dict) -> list:
    out = ["", "## 2c. Kapasitas arah beli Binance → jual Indodax (dari kedalaman order book Indodax)", ""]
    if not c["coins"]:
        return out + ["Di jendela ini belum ada data kedalaman (direkam sejak versi 2026-12-11, setelah restart "
                      "idr-scanner)."]
    out += [f"Data kedalaman {24 * c['days']:.1f} jam untuk {', '.join(DEPTH_COINS)}. Pajak dimodelkan: Indodax "
            f"{c['tax_idx_bps']:g} bps (PPh 22 final atas penjualan koin di exchange dalam negeri), Binance "
            f"{c['tax_bn_bps']:g} bps (tukar USDT ke koin di exchange luar negeri; berlaku atau tidaknya perlu "
            "dikonfirmasi konsultan pajak).", "",
            "| Koin | Kejadian | Kejadian/hari | Untung per kejadian p50 ($) | Kejadian terbesar ($) | Notional kejadian "
            "terbesar ($) | Total ($) |", "|---|---|---|---|---|---|---|"]
    per_day = (lambda k: k / c["days"]) if c["days"] else (lambda k: 0.0)
    for b, x in sorted(c["coins"].items(), key=lambda kv: -kv[1]["usd_total"]):
        out.append(f"| {b} | {x['events']:,} | {per_day(x['events']):.1f} | {_n(x['usd_p50'], '{:,.2f}')} | "
                   f"{x['usd_best']:,.2f} | {x['notional_best']:,.0f} | {x['usd_total']:,.2f} |")
    out += ["", f"**Total: ${c['usd_total']:,.2f}" + (f" = ${c['usd_per_day']:,.2f}/hari**" if c["usd_per_day"] is not None
                                                     else "**"), "",
            "Cara hitung: tiap round, jual koin ke bid Indodax, beli USDT dari ask USDT/IDR Indodax, beli koin kembali di "
            "ask Binance (dibatasi jumlah di level teratas Binance); berhenti di potongan pertama yang marginnya ≤ 0. Satu "
            "kejadian = round positif berturut-turut, dihitung SEKALI pada round terbaiknya (likuiditas yang sama tidak "
            "dihitung berulang, pelajaran B-14). Batas: buku USDT/IDR dipakai bersama semua koin tetapi dihitung per koin "
            "(lebih besar dari kenyataan bila beberapa koin positif serentak); kutipan tiap 10 s; biaya dan waktu transfer "
            "untuk menyeimbangkan inventori belum masuk; arah sebaliknya tidak diukur."]
    return out


def report(a: dict, top: int = 30) -> str:
    P = a["params"]
    if a["first_ns"] is None:
        return "# Indodax (IDR) vs Binance spot — jalur 3\n\nBelum ada round: tidak ada data di direktori ini.\n"
    hours = (a["last_ns"] - a["first_ns"]) / 3.6e12
    fees = sorted(c["fee"] for c in a["coins"].values() if c["fee"] is not None)
    out = ["# Indodax (IDR) vs Binance spot — jalur 3", "",
           f"{md.utc(a['first_ns'])} → {md.utc(a['last_ns'])} ({hours:.1f} jam, {a['rounds']:,} round). Tiga leg taker: koin "
           f"di Indodax (fee per pasangan dari /api/pairs, default {P['idx_fee_bps']:g} bps), Binance spot "
           f"{P['bn_fee_bps']:g} bps (asumsi tier dasar), USDT/IDR di Indodax {_n(a['usdt_fee'], '{:g}')} bps. Pajak "
           f"dimodelkan: Indodax {P['tax_idx_bps']:g} bps, Binance {P['tax_bn_bps']:g} bps (lihat §2c).", "",
           "## 1. Data", ""]
    for v, s in sorted(a["venues"].items()):
        out.append(f"- {v}: {s['ok']:,} round ok, {s['err']:,} gagal.")
    out += [f"- Koin di kedua venue: {len(a['coins']):,}. Round tanpa buku USDT/IDR Indodax (dilewati): {a['no_usdt_rounds']:,}.",
            f"- Fee taker Indodax per pasangan (bps): min {_n(fees[0] if fees else None, '{:g}')}, median "
            f"{_n(fees[len(fees) // 2] if fees else None, '{:g}')}, maks {_n(fees[-1] if fees else None, '{:g}')}.", "",
            f"## 2. Peringkat koin × arah (net setelah 3 fee; volume Indodax ≥ ${P['min_vol_usd']:,.0f}/24 jam)", "",
            "| Koin | Arah | Round | Net > 0 (% round) | Net p50 (bps) | Net p90 | Net maks | Episode/hari "
            f"(≥ {P['min_rounds']} round) | Durasi p50 (s) | Volume Indodax 24 jam ($) |", "|---|---|---|---|---|---|---|---|---|---|"]
    for b, d, s in a["ranked"][:top]:
        out.append(f"| {b} | {DIRS[d]} | {s['rounds']:,} | {100 * s['pos_share']:.1f} % | {_n(s['net_p50'])} | "
                   f"{_n(s['net_p90'])} | {_n(s['net_max'])} | {s['eps_per_day']:.1f} | {_n(s['dur_s_p50'], '{:.0f}')} | "
                   f"{_n(a['coins'][b]['vol_usd'], '{:,.0f}')} |")
    if not a["ranked"]:
        out.append("| (tidak ada koin dengan net positif) | | | | | | | | | |")
    A = a["artifact"]
    out += _report_capacity(a["capacity"])
    out += ["", "## 2b. Uji artefak (kutipan basi?)", "",
            f"Koin-round dengan net > {P['min_net_bps']:g} bps, semua koin (tanpa batas volume). Gerak = |mid sekarang / "
            f"mid round sebelumnya − 1|, untuk koin di Binance dan untuk buku USDT/IDR Indodax (dipakai semua koin). Umur "
            f"respons = waktu ambil − server_time ticker_all Indodax (satu nilai per respons, detik bulat). Biasanya: gerak "
            f"Binance p50 {_n(A['mv_all_p50'])} bps, gerak USDT/IDR p50 {_n(A['umv_all_p50'])} bps, umur p50 "
            f"{_n(A['age_all_p50'])} s.", "",
            f"| Arah | Koin-round positif | Di round dengan ≥ {A['cluster_k']} koin positif | Maks koin positif per round "
            "| Gerak Binance p50 positif (bps) | Gerak USDT/IDR p50 positif (bps) | Umur respons Indodax p50 positif (s) |",
            "|---|---|---|---|---|---|---|"]
    for d in ("A", "B"):
        x = A[d]
        sh = f" ({100 * x['clustered'] / x['pos']:.0f} %)" if x["pos"] else ""
        out.append(f"| {DIRS[d]} | {x['pos']:,} | {x['clustered']:,}{sh} | {x['k_max']:,} | {_n(x['mv_pos_p50'])} | "
                   f"{_n(x['umv_pos_p50'])} | {_n(x['age_pos_p50'])} |")
    out += ["", "Bacaan: positif yang serentak di banyak koin bersama **gerak USDT/IDR** besar → buku USDT/IDR sesaat "
            "janggal (cek apakah kutipannya bisa dieksekusi); bersama **gerak Binance** besar atau **respons tua** → "
            "ticker Indodax basi, bukan peluang. Umur kosong = round direkam sebelum 2026-12-09 (belum ada server_time)."]
    out += ["", "## 3. Premi harga lokal vs Binance (mid, bps, sebelum fee; positif = lebih mahal di Indodax)", "",
            "| Koin | p10 | p50 | p90 | Round diblokir (maintenance/suspend/deposit ditutup) | Round identitas (beda token?) |",
            "|---|---|---|---|---|---|"]
    rows = sorted(a["coins"].items(), key=lambda kv: -abs(kv[1]["prem_p50"] or 0))
    for b, c in rows[:top]:
        out.append(f"| {b} | {_n(c['prem_p10'])} | {_n(c['prem_p50'])} | {_n(c['prem_p90'])} | {c['blocked_rounds']:,} | "
                   f"{c['identity_rounds']:,} |")
    out += ["", "## 4. Batas", "",
            "- Ticker tanpa ukuran: kapasitas hanya dari volume 24 jam. Biaya dan waktu transfer koin/USDT untuk "
            "menyeimbangkan inventori belum dihitung; arah yang selalu sama menguras inventori satu sisi.",
            "- Fee Binance = tier dasar; fee Indodax dari API per pasangan (default bila kosong).", ""]
    return "\n".join(out)


def probe(venues: list, fetcher, log: Callable[[str], None] = print) -> int:
    bad = 0
    for v in venues:
        s = fs.snapshot(fetcher, v)
        if "err" in s:
            bad += 1
            log(f"FAIL {v.name:8s} {s['err']}")
            continue
        q = s["q"]
        if v.name == "indodax_depth":
            log(f"OK   {v.name:14s} {len(q):4d} pairs in {(s['t1'] - s['t0']) / 1e6:5.0f} ms | " + "; ".join(
                f"{b} bid {q[b]['b'][0][0] if q[b]['b'] else '–'} ask {q[b]['a'][0][0] if q[b]['a'] else '–'} "
                f"({len(q[b]['b'])}/{len(q[b]['a'])} levels)" for b in ("BTC", "USDT") if b in q))
            continue
        sample = "; ".join(f"{b} {q[b]}" for b in ("BTC", "ETH", "USDT") if b in q)
        extra = ""
        if v.name == "indodax":
            fees = Counter(r[3] for r in q.values())
            st = Counter(r[4] for r in q.values())
            extra = f" | taker fee bps: {dict(fees.most_common(5))} | status: {dict(st)}"
        log(f"OK   {v.name:8s} {len(q):4d} coins in {(s['t1'] - s['t0']) / 1e6:5.0f} ms{extra} | {sample}")
    fetcher.close()
    return 1 if bad else 0


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="idrscan")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--report", metavar="DIR")
    ap.add_argument("--last-hours", type=float, default=None)
    ap.add_argument("--interval", type=float, default=10.0, help="seconds between snapshots (default 10, minimum 5)")
    ap.add_argument("--hours", type=float, default=None)
    ap.add_argument("--min-free-gb", type=float, default=5.0)
    ap.add_argument("--bn-fee-bps", type=float, default=10.0)
    ap.add_argument("--idx-fee-bps", type=float, default=30.0, help="Indodax taker fee when /api/pairs gives none")
    ap.add_argument("--min-rounds", type=int, default=2)
    ap.add_argument("--min-vol-usd", type=float, default=50_000.0)
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--tax-idx-bps", type=float, default=0.0, help="tax on selling a coin on Indodax (PPh 22: 21)")
    ap.add_argument("--tax-bn-bps", type=float, default=0.0,
                    help="tax on swapping USDT for a coin on Binance, if it applies (foreign platform: 100)")
    a = ap.parse_args(argv)
    if a.report:
        if a.last_hours is not None and a.last_hours <= 0:
            ap.error("--last-hours must be > 0")
        print(report(analyse(round_files(a.report, a.last_hours), bn_fee_bps=a.bn_fee_bps, idx_fee_bps=a.idx_fee_bps,
                             min_rounds=a.min_rounds, min_vol_usd=a.min_vol_usd, tax_idx_bps=a.tax_idx_bps,
                             tax_bn_bps=a.tax_bn_bps,
                             progress=lambda m: print(m, file=sys.stderr, flush=True)), a.top))
        return 0
    if a.interval < 5:
        ap.error("--interval must be >= 5 s (Indodax allows 180 requests per minute)")
    if a.hours is not None and a.hours <= 0:
        ap.error("--hours must be > 0")
    venues = default_venues()
    fetcher = ss.Fetcher(ssl.create_default_context(), 20.0)
    if a.probe:
        return probe(venues, fetcher)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    print(f"scanning {', '.join(v.name for v in venues)} every {a.interval:g} s into {os.path.abspath(a.out)}",
          flush=True)
    return fs.scan(venues, a.out, stop, fetcher, interval=a.interval, hours=a.hours, min_free_gb=a.min_free_gb,
                   log=lambda m: print(m, flush=True), kind="idr")


if __name__ == "__main__":
    sys.exit(main())
