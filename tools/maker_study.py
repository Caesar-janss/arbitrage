#!/usr/bin/env python3
"""
ArbEngine Stage 2, path 2 — cross-exchange market making on the recorded perp data: resting quotes on Bitget priced off
Binance, every fill hedged with a taker order on Binance. Does a maker who does NOT race (fee Bitget maker 2 + Binance
taker 5 = 7 bps per fill instead of 22 per round trip) earn more than the stale-quote pick-offs cost?

  nice -n 19 python3 tools/maker_study.py --data ~/md_perp --last-hours 168 > ~/maker168.txt

Model, per coin, per margin m (bps) and latency L (ms), all in ONE pass over the recording:
- Our Bitget bid = Binance bid x (1 - m), ask = Binance ask x (1 + m), re-priced on every Binance top change. A quote is
  live at Bitget L ms after we saw the Binance price it was computed from (so a fast move leaves our old quote resting).
- Post-only: a bid at or above the Bitget ask (ask at or below the Bitget bid) would cross and is not resting.
- A Bitget trade happened, in our clock, at its venue timestamp + the Bitget feed-lag floor (smallest receive - venue
  stamp of the last 10 minutes, `pair_analysis.FeedLag`); trades before any books1 sample have no clock and are skipped.
- Fill (queue position unknown, so conservative): a taker trade strictly THROUGH our price, or AT our price when our
  price is better than the Bitget best on that side (we were alone at the top). Every trade of a push is used. Prices
  within 1e-9 (relative) are equal. Our quotes are not rounded to the venue tick (a tick on BTC is < 0.02 bps; on
  low-priced coins it can be ~1 bp: a limit of the model).
- After a fill we learn it when the trade message arrives; that side is away until a new order is live (+L) and the
  hedge reaches Binance at +L: sold at the Binance bid (bought at the ask) in force then. A Binance top smaller than the
  hedge is counted (filled at the top price anyway: optimistic).
- Inventory per coin is capped (--max-inv-usd); fills that would grow it beyond the cap are skipped.
- P&L = cash accounting with fees, plus closing every open position at the end as taker on both venues.
Not modelled: rate limits and order rejects, our own effect on the book, funding on the inventory, Bitget trades whose
side field is wrong (UNVERIFIED on our data, see perp_study).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict, deque
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pair_analysis as pa  # noqa: E402  (events, quote parsers, FeedLag)

HIST_NS = 10_000_000_000                # Binance tops kept for looking back (Bitget trades can arrive seconds late)
PX_TOL = 1e-9                           # relative: prices this close are EQUAL (our quotes are computed floats, trades
                                        # are decimal: without it a trade AT our price reads as THROUGH it)
DAY_NS = 86_400 * 1_000_000_000


def parse_bitget_trades(payload: str) -> list:
    """Bitget trade push -> [(symbol, taker side, price, size, venue ts ms)] for EVERY trade in it; history snapshots
    (action "snapshot") and anything else -> []."""
    if not payload.startswith('{"action":"update"') or '"channel":"trade"' not in payload[:200]:
        return []
    try:
        j = json.loads(payload)
        sym = j["arg"]["instId"].upper()
        out = []
        for d in j["data"]:
            side = str(d["side"]).lower()
            if side in ("buy", "sell"):
                out.append((sym, side, float(d["price"]), float(d["size"]), int(d["ts"])))
        return out
    except (ValueError, KeyError, TypeError):
        return []


class _Coin:
    __slots__ = ("pos_bg", "pos_bn", "cash", "busy_bid", "busy_ask")

    def __init__(self):
        self.pos_bg = self.pos_bn = self.cash = 0.0
        self.busy_bid = self.busy_ask = -1


def analyse(root: str, since_ns: Optional[int] = None, symbols: Optional[set] = None,
            margins_bps: tuple = (5, 10, 15, 20, 30), latencies_ms: tuple = (10, 25, 50), quote_usd: float = 500.0,
            max_inv_usd: float = 2000.0, fee_maker_bg: float = 2.0, fee_taker_bn: float = 5.0, fee_taker_bg: float = 6.0,
            progress=None) -> dict:
    fm, fbn, fbg = fee_maker_bg / 1e4, fee_taker_bn / 1e4, fee_taker_bg / 1e4
    keys = [(m, L) for m in margins_bps for L in latencies_ms]
    res: dict = {"first_ns": None, "last_ns": None, "msgs": 0, "bg_trade_msgs": 0, "bg_trades": 0, "bg_multi_msgs": 0,
                 "bg_trades_no_clock": 0, "sims": {k: {"fills": [], "usd_total": 0.0, "max_inv_usd": 0.0,
                                                       "depth_short": 0} for k in keys},
                 "params": dict(margins_bps=tuple(margins_bps), latencies_ms=tuple(latencies_ms), quote_usd=quote_usd,
                                max_inv_usd=max_inv_usd, fee_maker_bg=fee_maker_bg, fee_taker_bn=fee_taker_bn,
                                fee_taker_bg=fee_taker_bg)}
    sims = res["sims"]
    coins: dict = {k: defaultdict(_Coin) for k in keys}
    feed = pa.FeedLag()
    hist: dict = defaultdict(deque)          # sym -> (recv_ns, bid, ask) | (recv_ns, None, None) after a gap
    bn_last: dict = {}                       # sym -> (bid, bid_qty, ask, ask_qty)
    bg_top: dict = {}                        # sym -> (bid, ask)
    conn_syms: dict = defaultdict(set)
    pending: dict = defaultdict(list)        # sym -> [(t_hedge_ns, key, fill record, qty)]

    def ref_at(sym: str, t: int) -> Optional[tuple]:
        for e in reversed(hist.get(sym, ())):
            if e[0] <= t:
                return None if e[1] is None else (e[1], e[2])
        return None

    def hedge(sym: str, key: tuple, f: dict, q: float) -> bool:
        top = bn_last.get(sym)
        if top is None:
            return False
        c, s = coins[key][sym], sims[key]
        if f["side"] == "bid":                              # we bought on Bitget: sell Binance at its bid
            px, depth = top[0], top[1]
            c.cash += q * px * (1 - fbn)
            c.pos_bn -= q
            pair = (px / f["price"] - 1) * 1e4
        else:
            px, depth = top[2], top[3]
            c.cash -= q * px * (1 + fbn)
            c.pos_bn += q
            pair = (f["price"] / px - 1) * 1e4
        if depth < q:
            s["depth_short"] += 1
        f["hedge_px"] = px
        f["pair_bps"] = pair - fee_maker_bg - fee_taker_bn
        f["pair_usd"] = q * f["price"] * f["pair_bps"] / 1e4
        return True

    def run_hedges(sym: str, ns: Optional[int]) -> None:
        left = []
        for item in pending.get(sym, ()):
            if (ns is None or item[0] <= ns) and hedge(sym, item[1], item[2], item[3]):
                continue
            left.append(item)
        if sym in pending:
            pending[sym] = left

    def on_trade(sym: str, side: str, px: float, ts_ms: int, ns: int) -> None:
        if not feed.mins["bitget"]:
            res["bg_trades_no_clock"] += 1
            return
        t_e = min(ns, ts_ms * 1_000_000 + feed._floor("bitget"))
        top = bg_top.get(sym)
        if top is None:
            return
        bg_bid, bg_ask = top
        now = ref_at(sym, t_e)
        mid = None if now is None else (now[0] + now[1]) / 2
        for L in latencies_ms:
            lat = int(L * 1_000_000)
            ref = ref_at(sym, t_e - lat)
            if ref is None:
                continue
            for m in margins_bps:
                key = (m, L)
                c = coins[key][sym]
                if side == "sell":                          # a taker sold: can it have hit our bid?
                    quote = ref[0] * (1 - m / 1e4)
                    tol = quote * PX_TOL
                    if c.busy_bid > t_e or quote >= bg_ask - tol or not (
                            px < quote - tol or (px <= quote + tol and quote > bg_bid + tol)):
                        continue
                    q = quote_usd / quote
                    if abs(c.pos_bg + q) * quote > max_inv_usd and abs(c.pos_bg + q) > abs(c.pos_bg):
                        continue
                    c.pos_bg += q
                    c.cash -= q * quote * (1 + fm)
                    c.busy_bid = ns + lat
                    edge = None if mid is None else (mid / quote - 1) * 1e4
                    fside = "bid"
                else:
                    quote = ref[1] * (1 + m / 1e4)
                    tol = quote * PX_TOL
                    if c.busy_ask > t_e or quote <= bg_bid + tol or not (
                            px > quote + tol or (px >= quote - tol and quote < bg_ask - tol)):
                        continue
                    q = quote_usd / quote
                    if abs(c.pos_bg - q) * quote > max_inv_usd and abs(c.pos_bg - q) > abs(c.pos_bg):
                        continue
                    c.pos_bg -= q
                    c.cash += q * quote * (1 - fm)
                    c.busy_ask = ns + lat
                    edge = None if mid is None else (quote / mid - 1) * 1e4
                    fside = "ask"
                f = {"sym": sym, "t_ns": t_e, "side": fside, "price": quote, "qty": q, "edge_bps": edge,
                     "hedge_px": None, "pair_bps": None, "pair_usd": None}
                s = sims[key]
                s["fills"].append(f)
                s["max_inv_usd"] = max(s["max_inv_usd"], abs(c.pos_bg) * quote)
                pending[sym].append((ns + lat, key, f, q))

    n = 0
    for ns, conn, payload in pa.events(root, since_ns):
        n += 1
        if progress and n % 5_000_000 == 0:
            progress(f"… {n:,} pesan dibaca, sampai {time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime(ns / 1e9))}")
        res["first_ns"] = ns if res["first_ns"] is None else res["first_ns"]
        res["last_ns"] = ns
        venue = conn.split("-")[0]
        if payload.startswith("#"):
            if '"ev":"disconnect"' in payload or '"ev":"stop"' in payload or '"ev":"start"' in payload:
                for sym in conn_syms.get(conn, ()):
                    if venue == "binance":
                        run_hedges(sym, ns)
                        bn_last.pop(sym, None)
                        hist[sym].append((ns, None, None))
                    else:
                        bg_top.pop(sym, None)
            continue
        if venue == "binance":
            if not payload.startswith('{"stream":"') or payload.find('@bookTicker"', 11, 60) < 0:
                continue
            p = pa.parse_binance(payload)
            if p is None or (symbols and p[0] not in symbols):
                continue
            sym, bid, bq, ask, aq = p
            conn_syms[conn].add(sym)
            run_hedges(sym, ns)
            bn_last[sym] = (bid, bq, ask, aq)
            h = hist[sym]
            if not h or h[-1][1] != bid or h[-1][2] != ask:
                h.append((ns, bid, ask))
            while len(h) > 1 and h[1][0] <= ns - HIST_NS:
                h.popleft()
            continue
        if payload.find('"channel":"books1"', 0, 120) >= 0:
            m = pa._BG_TS.search(payload)
            if m:
                feed.add("bitget", ns, int(m[1]))
            p = pa.parse_bitget(payload)
            if p is not None and (not symbols or p[0] in symbols):
                bg_top[p[0]] = (p[1], p[3])
                conn_syms[conn].add(p[0])
            continue
        trades = parse_bitget_trades(payload)
        if not trades:
            continue
        res["bg_trade_msgs"] += 1
        res["bg_trades"] += len(trades)
        res["bg_multi_msgs"] += len(trades) > 1
        for sym, side, px, _, ts_ms in trades:
            if not symbols or sym in symbols:
                on_trade(sym, side, px, ts_ms, ns)
    res["msgs"] = n
    for sym in list(pending):
        run_hedges(sym, None)
    for key in keys:                                        # close what is left, taker on both venues
        total = 0.0
        for sym, c in coins[key].items():
            bt, nt = bg_top.get(sym), bn_last.get(sym)
            if c.pos_bg and bt:
                c.cash += c.pos_bg * (bt[0] * (1 - fbg) if c.pos_bg > 0 else bt[1] * (1 + fbg))
            if c.pos_bn and nt:
                c.cash += c.pos_bn * (nt[0] * (1 - fbn) if c.pos_bn > 0 else nt[2] * (1 + fbn))
            total += c.cash
        sims[key]["usd_total"] = total
    return res


# ── report ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def _n(x, fmt="{:.1f}") -> str:
    return "–" if x is None else fmt.format(x)


def report(res: dict) -> str:
    P = res["params"]
    out = ["# Maker di Bitget + hedge taker di Binance (jalur 2), dari rekaman perp", ""]
    if res["first_ns"] is None:
        return "\n".join(out + ["Tidak ada data.", ""])
    days = max((res["last_ns"] - res["first_ns"]) / DAY_NS, 1e-9)
    out += [f"{pa.md.utc(res['first_ns'])} → {pa.md.utc(res['last_ns'])} ({days * 24:.1f} jam). Kutipan ${P['quote_usd']:,.0f} "
            f"per sisi, inventori maksimal ${P['max_inv_usd']:,.0f} per koin. Fee: maker Bitget {P['fee_maker_bg']:g}, "
            f"taker Binance {P['fee_taker_bn']:g}, taker Bitget {P['fee_taker_bg']:g} bps.", "", "## 1. Data", "",
            f"- Pesan: {res['msgs']:,}. Pesan trade Bitget: {res['bg_trade_msgs']:,}, berisi {res['bg_trades']:,} trade; "
            f"**{res['bg_multi_msgs']:,} pesan berisi lebih dari satu trade** (perp_study hanya membaca trade pertama: "
            "B-15).",
            f"- Trade Bitget sebelum jam Bitget diketahui (belum ada books1): {res['bg_trades_no_clock']:,} (dilewati).", "",
            "## 2. Kisi margin × latensi (semua koin)", "",
            "| m (bps) | L (ms) | Isi | Isi/hari | Isi rugi | Edge vs mid Binance saat isi (bps, rata2) | Net per isi "
            "(bps, rata2) | $ dari isi | $ total termasuk tutup posisi | $/hari | Inventori maks ($) | Hedge > top Binance |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    best = None
    for (m, L), s in res["sims"].items():
        fs = s["fills"]
        done = [f for f in fs if f["pair_bps"] is not None]
        edges = [f["edge_bps"] for f in fs if f["edge_bps"] is not None]
        loss = sum(1 for f in done if f["pair_bps"] < 0)
        out.append(f"| {m:g} | {L:g} | {len(fs):,} | {len(fs) / days:,.1f} | "
                   f"{_n(100 * loss / len(done) if done else None, '{:.0f}')} % | "
                   f"{_n(sum(edges) / len(edges) if edges else None)} | "
                   f"{_n(sum(f['pair_bps'] for f in done) / len(done) if done else None)} | "
                   f"{sum(f['pair_usd'] for f in done):,.2f} | {s['usd_total']:,.2f} | {s['usd_total'] / days:,.2f} | "
                   f"{s['max_inv_usd']:,.0f} | {s['depth_short']:,} |")
        if fs and (best is None or s["usd_total"] > res["sims"][best]["usd_total"]):
            best = (m, L)
    out += ["", "**Edge** = harga isi kita dibanding mid Binance pada saat isi (positif = kita membeli di bawah / menjual di "
            "atas harga wajar; negatif = kutipan basi kita diambil). **Net per isi** = setelah hedge dan fee maker + "
            "taker. **$ total** = akuntansi kas termasuk menutup sisa posisi di akhir sebagai taker di kedua venue.", ""]
    out += [f"## 3. Per koin (konfigurasi dengan $ total terbesar: {'–' if best is None else f'm = {best[0]:g} bps, L = {best[1]:g} ms'})",
            "", "| Koin | Isi | Isi rugi | Net per isi (bps, rata2) | $ dari isi |", "|---|---|---|---|---|"]
    if best is not None:
        per = defaultdict(list)
        for f in res["sims"][best]["fills"]:
            if f["pair_bps"] is not None:
                per[f["sym"]].append(f)
        for sym, fs in sorted(per.items(), key=lambda kv: -sum(f["pair_usd"] for f in kv[1])):
            loss = sum(1 for f in fs if f["pair_bps"] < 0)
            out.append(f"| {sym} | {len(fs):,} | {100 * loss / len(fs):.0f} % | {sum(f['pair_bps'] for f in fs) / len(fs):.1f} "
                       f"| {sum(f['pair_usd'] for f in fs):,.2f} |")
    else:
        out.append("| (tidak ada isi) | | | | |")
    out += ["", "## 4. Per hari (UTC, konfigurasi yang sama; $ dari isi, tanpa tutup posisi)", "",
            "| Hari | Isi | $ dari isi |", "|---|---|---|"]
    if best is not None:
        day: dict = defaultdict(lambda: [0, 0.0])
        for f in res["sims"][best]["fills"]:
            if f["pair_usd"] is not None:
                d = time.strftime("%Y-%m-%d", time.gmtime(f["t_ns"] / 1e9))
                day[d][0] += 1
                day[d][1] += f["pair_usd"]
        for d, (k, usd) in sorted(day.items()):
            out.append(f"| {d} | {k:,} | {usd:,.2f} |")
    out += ["", "## 5. Asumsi dan batas", "",
            "- Isi hanya bila trade menembus harga kita, atau menyentuhnya saat kita sendirian di harga terbaik (antrean "
            "tidak diketahui). Post-only: kutipan yang akan menyilang tidak dipasang.",
            "- Kutipan berlaku L ms setelah harga Binance terlihat; hedge tiba di Binance L ms setelah pesan trade Bitget "
            "diterima. Waktu kejadian trade Bitget = stempel venue + lantai lag feed Bitget.",
            "- Tidak dimodelkan: batas rate dan penolakan order, pengaruh order kita sendiri pada book, funding atas "
            "inventori, kedalaman Binance di bawah level 1 (dihitung saja bila kurang).",
            "- Fee = tier dasar; tier akun Anda belum diverifikasi (G-20).", ""]
    return "\n".join(out)


def _pos_list(s: str) -> tuple:
    try:
        v = tuple(float(x) for x in s.split(",") if x.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a comma separated list of numbers: {s!r}")
    if not v or any(x <= 0 for x in v):
        raise argparse.ArgumentTypeError("values must be > 0")
    return v


def _pos(s: str) -> float:
    try:
        v = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {s!r}")
    if v <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return v


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, help="perp recording directory (md_recorder --market perp)")
    ap.add_argument("--last-hours", type=_pos, default=None)
    ap.add_argument("--symbols", default=None, help="e.g. BTCUSDT,ETHUSDT")
    ap.add_argument("--margins-bps", type=_pos_list, default=(5.0, 10.0, 15.0, 20.0, 30.0))
    ap.add_argument("--latency-ms", type=_pos_list, default=(10.0, 25.0, 50.0))
    ap.add_argument("--quote-usd", type=_pos, default=500.0)
    ap.add_argument("--max-inv-usd", type=_pos, default=2000.0)
    ap.add_argument("--fee-maker-bg", type=float, default=2.0)
    ap.add_argument("--fee-taker-bn", type=float, default=5.0)
    ap.add_argument("--fee-taker-bg", type=float, default=6.0)
    a = ap.parse_args(argv)
    since = None
    if a.last_hours:
        last = 0
        for d in os.listdir(a.data):
            dp = os.path.join(a.data, d)
            if os.path.isdir(dp) and d.split("-")[0] in pa.VENUES:
                for f in os.listdir(dp):
                    if f.endswith(".tsv.gz"):
                        last = max(last, pa.md._file_hour_end_ns(f))
        since = last - int(a.last_hours * 3600e9) if last else None
    res = analyse(a.data, since, set(a.symbols.split(",")) if a.symbols else None, a.margins_bps, a.latency_ms,
                  a.quote_usd, a.max_inv_usd, a.fee_maker_bg, a.fee_taker_bn, a.fee_taker_bg,
                  progress=lambda msg: print(msg, file=sys.stderr, flush=True))
    sys.stdout.write(report(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
