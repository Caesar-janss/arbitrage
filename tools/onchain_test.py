#!/usr/bin/env python3
"""Active-address growth + trend on 22 coins: locked rule, judged on days after 2026-05-23. Public data, no orders.

Rule (fixed 2026-12-29, before any later price or address count was read): each Monday close, among coins with full data
take the quarter with the highest growth of active addresses (30-day mean / 180-day mean), equal shares, each multiplied by
the trend signal and volatility size of trend_paper; the rest is cash. Long only. Filled at the next close, 15 bps.
Fails, and is dropped without another variant, when it does not beat the BTC+ETH trend rule or falls more than 30 %."""
import datetime as dt
import json
import os
import sys
import time
import urllib.request

import trend_paper as tp

COINS = tuple("aave ada algo bch bnb btc dash doge dot eos etc eth link ltc neo trx uni xlm xmr xrp xtz zec".split())
FAST, SLOW, TOP, MAX_DD = 30, 180, 0.25, -0.30
START, MIN_COINS = tp.UNSEEN_FROM, 12
DAY = dt.timedelta(days=1)


def _mean(a: dict, d: dt.date, n: int):
    v = [a[d - DAY * k] for k in range(n) if d - DAY * k in a]
    return sum(v) / len(v) if len(v) >= 0.8 * n else None


def growth(a: dict, d: dt.date):
    f, s = _mean(a, d, FAST), _mean(a, d, SLOW)
    return f / s - 1 if f is not None and s else None


def weights(w: dict, d: dt.date) -> dict:
    ok = {}
    for c, x in w.items():
        days = [d - DAY * k for k in range(tp.WARMUP - 1, -1, -1)]
        g = growth(x["adr"], d)
        if g is not None and all(t in x["px"] for t in days):
            ok[c] = (g, [x["px"][t] for t in days])
    if not ok:
        return {}
    q = max(1, round(len(ok) * TOP))
    top = sorted(ok, key=lambda c: -ok[c][0])[:q]
    return {c: tp.signal(ok[c][1]) * tp.size(ok[c][1]) / q for c in top}


def simulate(w: dict, start: dt.date, end: dt.date, rule=weights) -> dict:
    held, orders, days, decisions, d = {}, {}, [], [], start
    while d <= end:
        cost = 0.0
        if d in orders:
            new = orders.pop(d)
            cost = sum(abs(new.get(c, 0.0) - held.get(c, 0.0)) for c in {*new, *held}) * tp.COST
            held = new
        gain = 0.0
        for c, x in held.items():
            p = w[c]["px"]
            if x and d in p and d - DAY in p:                                # a missing price earns nothing that day
                gain += x * (p[d] / p[d - DAY] - 1)
        days.append({"day": d, "ret": gain - cost})
        if d.weekday() == 0:
            t = rule(w, d)
            decisions.append({"day": d, "w": t})
            orders[d + 2 * DAY] = t
        d += DAY
    return {"days": days, "decisions": decisions}


def equal(w: dict, d: dt.date) -> dict:
    ok = [c for c, x in w.items() if d in x["px"]]
    return {c: 1 / len(ok) for c in ok}


def verdict(a: dict, trend: dict) -> tuple:
    bad = []
    if a["ret"] <= trend["ret"]:
        bad.append("tidak mengalahkan trend BTC+ETH")
    if a["mdd"] < MAX_DD:
        bad.append(f"turun lebih dalam dari {-100 * MAX_DD:.0f} %")
    return not bad, "; ".join(bad) or "mengalahkan trend BTC+ETH dan turunnya di dalam batas"


def parse(j) -> dict:
    if "data" not in j:
        raise ValueError(str(j)[:200])
    out = {"px": {}, "adr": {}}
    for r in j["data"]:
        d = dt.date.fromisoformat(r["time"][:10])
        for k, m in (("px", "PriceUSD"), ("adr", "AdrActCnt")):
            if r.get(m) is not None:
                out[k][d] = float(r[m])
    return out


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "onchain-test/1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def fetch() -> tuple:
    w, notes = {}, []
    s = START - DAY * (tp.WARMUP + 10)
    for c in COINS:
        try:
            x = parse(_get("https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?frequency=1d&page_size=10000"
                           f"&assets={c}&metrics=PriceUSD,AdrActCnt&start_time={s}"))
            if x["px"] and x["adr"]:
                w[c] = x
        except (OSError, ValueError, KeyError) as e:
            notes.append(f"{c}: {str(e)[:120]}")
        time.sleep(0.7)                                                      # public limit: 10 requests per 6 s
    return w, notes


def report(w: dict) -> str:
    if len(w) < MIN_COINS or not {"btc", "eth"} <= set(w):
        raise ValueError(f"cuma {len(w)} koin punya data (minimal {MIN_COINS}, termasuk btc dan eth)")
    end = min(max(w[c]["px"]) for c in ("btc", "eth"))
    sim = simulate(w, START, end)
    used = [sum(1 for x in w.values() if growth(x["adr"], o["day"]) is not None) for o in sim["decisions"]]
    if min(used) < MIN_COINS:
        raise ValueError(f"di satu minggu cuma {min(used)} koin punya data alamat (minimal {MIN_COINS})")
    pair = {c: {d: p for d, p in w[c.lower()]["px"].items() if d <= end} for c in tp.COINS}
    t = tp.simulate(pair, START)["days"]
    st = {"a": tp.stats([r["ret"] for r in sim["days"]]), "t": tp.stats([r["trend"] for r in t]),
          "b": tp.stats([r["btc"] for r in t]), "e": tp.stats([r["ret"] for r in simulate(w, START, end, equal)["days"]])}
    out = [f"# Pertumbuhan pengguna + trend ({START} → {end}, {len(sim['days'])} hari)", "",
           "Aturan dikunci 2026-12-29, sebelum data periode ini dibaca. Setelah fee, sebelum pajak.", "",
           "| Model | Hasil | Turun terdalam |", "|---|---|---|"]
    for k, n in (("a", "**Pengguna tumbuh + trend**"), ("t", "Trend BTC+ETH"), ("b", "BTC beli & tahan"),
                 ("e", "Semua koin rata")):
        out.append(f"| {n} | {100 * st[k]['ret']:+.1f} % | {100 * st[k]['mdd']:.1f} % |")
    ok, why = verdict(st["a"], st["t"])
    last = sim["decisions"][-1]
    pos = ", ".join(f"{c.upper()} {100 * x:.0f} %" for c, x in sorted(last["w"].items(), key=lambda z: -z[1]) if x)
    miss = [c for c in COINS if c not in w]
    out += ["", f"**{'LOLOS' if ok else 'GAGAL'}**: {why}.", "", f"Posisi {last['day']}: {pos or '100 % kas'}.",
            f"Koin dengan data alamat per minggu: {min(used)}–{max(used)}. Tanpa data: {', '.join(miss) or '–'}.", ""]
    return "\n".join(out)


def main() -> int:
    w, notes = fetch()
    try:
        txt = report(w)
    except (ValueError, KeyError) as e:
        print(f"GAGAL membaca data: {e}", *notes, sep="\n", file=sys.stderr)
        return 2
    txt += "".join(f"- {n}\n" for n in notes)
    print(txt)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
