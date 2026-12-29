#!/usr/bin/env python3
"""Weekly BTC/ETH funding watch: says when carry (long spot + short perpetual) is worth a look again. Public data only.

Alert (fixed 2026-12-29): funding settled over the last 30 days is >= 20 %/year of notional AND positive on >= 80 % of
settlements. At 1x, capital is 2 x notional, so the return on capital is half. An alert starts a review, not a trade."""
import json
import os
import sys
import time
import urllib.request

COINS = ("BTC", "ETH")
DAYS, MIN_ANN, MIN_POS = 30, 0.20, 0.80
DAY_MS = 86_400_000


def parse_okx(j) -> list:
    if j.get("code") != "0" or not j.get("data"):
        raise ValueError(f"code {j.get('code')} {j.get('msg')}")
    return [(int(r["fundingTime"]), float(r["realizedRate"])) for r in j["data"]]


def parse_bitget(j) -> list:
    if j.get("code") != "00000" or not j.get("data"):
        raise ValueError(f"code {j.get('code')} {j.get('msg')}")
    return [(int(r["fundingTime"]), float(r["fundingRate"])) for r in j["data"]]


SOURCES = {
    "okx": ("https://www.okx.com/api/v5/public/funding-rate-history?instId={}-USDT-SWAP&limit=100", parse_okx),
    "bitget": ("https://api.bitget.com/api/v2/mix/market/history-fund-rate?symbol={}USDT&productType=usdt-futures"
               "&pageSize=100", parse_bitget),
}


def summary(rows: list, now_ms: int) -> dict:
    if min(t for t, _ in rows) > now_ms - (DAYS - 1) * DAY_MS:
        raise ValueError(f"riwayat kurang dari {DAYS} hari")
    if max(t for t, _ in rows) < now_ms - DAY_MS:
        raise ValueError("data basi")
    r = [x for t, x in rows if now_ms - DAYS * DAY_MS < t <= now_ms]
    return {"ann": sum(r) / DAYS * 365, "pos": sum(x > 0 for x in r) / len(r)}


def worth(s: dict) -> bool:
    return s["ann"] >= MIN_ANN and s["pos"] >= MIN_POS


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "funding-watch/1"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _append(var: str, text: str) -> None:
    if os.environ.get(var):
        with open(os.environ[var], "a", encoding="utf-8") as f:
            f.write(text)


def main() -> int:
    now = int(time.time() * 1000)
    out = [f"# Pantauan funding BTC/ETH ({DAYS} hari terakhir)", "",
           "| Koin | Venue | Funding/tahun | Dari modal (1×) | Settlement positif | Status |", "|---|---|---|---|---|---|"]
    alert, good, notes = False, 0, []
    for c in COINS:
        for v, (url, parse) in SOURCES.items():
            try:
                s = summary(parse(_get(url.format(c))), now)
            except (OSError, ValueError, KeyError, TypeError) as e:
                notes.append(f"- {c} {v}: data tidak tersedia ({e})")
                continue
            good += 1
            alert |= worth(s)
            out.append(f"| {c} | {v} | {100 * s['ann']:+.1f} % | {100 * s['ann'] / 2:+.1f} % | {100 * s['pos']:.0f} % | "
                       f"{'**layak ditinjau**' if worth(s) else 'tunggu'} |")
    out += ["", *notes, "", f"Batas: ≥ {100 * MIN_ANN:.0f} %/tahun dan positif ≥ {100 * MIN_POS:.0f} %. Sebelum fee "
            "(±30 bps buka+tutup) dan pajak. Layak ditinjau bukan sinyal beli.", ""]
    txt = "\n".join(out)
    print(txt)
    _append("GITHUB_STEP_SUMMARY", txt)
    _append("GITHUB_OUTPUT", f"alert={str(alert).lower()}\n")
    return 0 if good else 2


if __name__ == "__main__":
    sys.exit(main())
