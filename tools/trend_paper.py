#!/usr/bin/env python3
"""Trend BTC+ETH, long or cash: locked-rule paper test on public daily closes. No keys, no orders, no state.

Every run downloads the closes and recomputes everything from UNSEEN_FROM, so nothing has to be stored.
Rule (fixed 2026-12-24, before any price after 2026-05-23 was read): each Monday close (UTC), per coin
weight = 1/2 x share of {30, 60, 120}-day lookbacks that are up x min(1, 40 % / 60-day volatility); the rest is cash.
Filled at the next day's close. Cost 15 bps of the traded amount (10 fee + 5 slippage). Tax is not included."""
import argparse
import datetime as dt
import json
import math
import os
import sys
import urllib.request

COINS = ("BTC", "ETH")
LOOKBACKS, TARGET_VOL, VOL_DAYS, COST = (30, 60, 120), 0.40, 60, 0.0015
UNSEEN_FROM = dt.date(2026, 5, 24)          # the design data ended on 2026-05-23
MAX_LAG, MAX_DD = 0.10, -0.30               # locked fail limits: points behind sized BTC, deepest fall
WARMUP = 200
DAY = dt.timedelta(days=1)


def signal(p: list) -> float:
    return sum(p[-1] > p[-1 - n] for n in LOOKBACKS) / len(LOOKBACKS)


def size(p: list) -> float:
    r = [p[i] / p[i - 1] - 1 for i in range(len(p) - VOL_DAYS, len(p))]
    m = sum(r) / len(r)
    vol = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1) * 365)
    return min(1.0, TARGET_VOL / vol) if vol > 0 else 1.0


def simulate(px: dict, start: dt.date) -> dict:
    """Decided on Monday's close d, filled at the close of d+1, earning from d+2. Starts in cash."""
    end = min(max(v) for v in px.values())
    zero = {c: 0.0 for c in px}
    held, sized, orders = dict(zero), 0.0, {}
    days, decisions = [], []
    d = start
    while d <= end:
        fill = orders.pop(d, None)
        cost = bcost = 0.0
        if fill:
            cost = sum(abs(fill["w"][c] - held[c]) for c in px) * COST
            bcost = abs(fill["sized"] - sized) * COST
            held, sized = fill["w"], fill["sized"]
        ret = {c: px[c][d] / px[c][d - DAY] - 1 for c in px}
        days.append({"day": d, "held": held, "trend": sum(held[c] * ret[c] for c in px) - cost,
                     "sized": sized * ret["BTC"] - bcost, "btc": ret["BTC"]})
        if d.weekday() == 0:
            hist = {c: [px[c][d - DAY * k] for k in range(WARMUP - 1, -1, -1)] for c in px}
            o = {"day": d, "w": {c: signal(hist[c]) * size(hist[c]) / len(px) for c in px}, "sized": size(hist["BTC"])}
            decisions.append(o)
            orders[d + 2 * DAY] = o
        d += DAY
    return {"days": days, "decisions": decisions}


def stats(r: list) -> dict:
    e = peak = 1.0
    mdd = 0.0
    for x in r:
        e *= 1 + x
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    return {"ret": e - 1, "mdd": mdd}


def verdict(trend: dict, sized: dict) -> tuple:
    bad = []
    if trend["ret"] < sized["ret"] - MAX_LAG:
        bad.append(f"tertinggal > {100 * MAX_LAG:.0f} poin dari BTC yang ukurannya diatur")
    if trend["mdd"] < MAX_DD:
        bad.append(f"turun lebih dalam dari {-100 * MAX_DD:.0f} %")
    return not bad, "; ".join(bad) or "di dalam kedua batas"


# ── data ──
def _day(ts) -> dt.date:
    return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).date()


def parse_coinbase(j, today: dt.date) -> dict:
    """[[time, low, high, open, close, volume], ...]; the unfinished day is dropped."""
    if not isinstance(j, list):
        raise ValueError(f"coinbase: {str(j)[:200]}")
    return {_day(r[0]): float(r[4]) for r in j if _day(r[0]) < today}


def parse_kraken(j, today: dt.date) -> dict:
    """{"error": [], "result": {PAIR: [[time, open, high, low, close, ...]], "last": n}}"""
    if j.get("error") or "result" not in j:
        raise ValueError(f"kraken: {j.get('error')}")
    rows = next(v for k, v in j["result"].items() if k != "last")
    return {_day(r[0]): float(r[4]) for r in rows if _day(r[0]) < today}


def check(a: dict, b: dict, coin: str, tol: float = 0.02) -> None:
    n = (max(a) - min(a)).days + 1
    if n != len(a):
        raise ValueError(f"{coin}: {n - len(a)} hari hilang dari data utama")
    off = [d for d in a if d in b and abs(a[d] / b[d] - 1) > tol]
    if off:
        raise ValueError(f"{coin}: dua sumber berbeda > {100 * tol:.0f} % pada {off[0]} ({a[off[0]]} vs {b[off[0]]})")


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "trend-paper/1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fetch(coin: str, today: dt.date) -> dict:
    a, s = {}, UNSEEN_FROM - DAY * (WARMUP + 10)
    while s < today:
        e = min(s + DAY * 299, today)
        a.update(parse_coinbase(_get(f"https://api.exchange.coinbase.com/products/{coin}-USD/candles?granularity=86400"
                                     f"&start={s}T00:00:00Z&end={e}T00:00:00Z"), today))
        s = e + DAY
    pair = {"BTC": "XBTUSD"}.get(coin, coin + "USD")
    check(a, parse_kraken(_get(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=1440"), today), coin)
    if max(a) < today - 2 * DAY:
        raise ValueError(f"{coin}: data berhenti di {max(a)}")
    return a


def report(px: dict, capital: float) -> str:
    s = simulate(px, UNSEEN_FROM)
    days, last = s["days"], s["decisions"][-1]
    out = [f"# Trend BTC+ETH: uji kertas ({days[0]['day']} → {days[-1]['day']}, {len(days)} hari)", "",
           "Semua hari di sini **belum pernah dilihat** saat aturan dikunci (2026-12-24).", "",
           f"## Sinyal terakhir (penutupan Senin {last['day']})", "", "| Aset | Bobot | Dari modal |", "|---|---|---|"]
    for c, w in last["w"].items():
        out.append(f"| {c} | {100 * w:.1f} % | ${capital * w:,.0f} |")
    cash = 1 - sum(last["w"].values())
    out += [f"| Kas | {100 * cash:.1f} % | ${capital * cash:,.0f} |", "", "## Hasil (setelah fee, sebelum pajak)", "",
            "| Model | Hasil | Turun terdalam | Modal akhir |", "|---|---|---|---|"]
    st = {k: stats([r[k] for r in days]) for k in ("trend", "sized", "btc")}
    for k, n in (("trend", "**Trend BTC+ETH**"), ("sized", "BTC, ukuran diatur volatilitas"), ("btc", "BTC beli & tahan")):
        out.append(f"| {n} | {100 * st[k]['ret']:+.1f} % | {100 * st[k]['mdd']:.1f} % | ${capital * (1 + st[k]['ret']):,.0f} |")
    ok, why = verdict(st["trend"], st["sized"])
    out += ["", f"**{'LOLOS' if ok else 'GAGAL'}** batas yang dikunci: {why}.", "",
            "Bukan bukti profit: untuk membedakan skill dari kebetulan perlu bertahun-tahun data. Bukan nasihat keuangan.", "",
            "| Bulan | Trend | BTC |", "|---|---|---|"]
    for m in sorted({r["day"].strftime("%Y-%m") for r in days}):
        q = [r for r in days if r["day"].strftime("%Y-%m") == m]
        out.append(f"| {m} | {100 * stats([r['trend'] for r in q])['ret']:+.1f} % | {100 * stats([r['btc'] for r in q])['ret']:+.1f} % |")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capital", type=float, default=1000.0)
    a = ap.parse_args(argv)
    today = dt.datetime.now(dt.timezone.utc).date()
    try:
        txt = report({c: fetch(c, today) for c in COINS}, a.capital)
    except (OSError, ValueError) as e:
        print(f"GAGAL mengambil data: {e}", file=sys.stderr)
        return 2
    print(txt)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
