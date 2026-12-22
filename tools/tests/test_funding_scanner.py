"""
Tests for tools/funding_scanner.py (Stage 2 path 1: funding carry across venues, public REST only).

Parser fixtures follow the field names on the official doc pages read 2026-12-01 (Binance USDⓈ-M premiumIndex /
bookTicker / 24hr / fundingInfo, Bitget v3 market tickers + current-fund-rate, Bybit v5 tickers linear). `--probe` on the
VM is the ground truth; these tests pin the parsing and the analysis, not the venues.
"""
from __future__ import annotations

import calendar
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import funding_scanner as fs  # noqa: E402
import md_recorder as md  # noqa: E402

TOOL = os.path.join(os.path.dirname(__file__), "..", "funding_scanner.py")
H = 3_600_000                                                    # one hour in ms
START = calendar.timegm((2026, 12, 1, 0, 0, 0)) * 1000 + 60_000     # 00:01Z, just after an 8 h settlement


def nxt(t_ms: int, int_h: float = 8) -> int:
    """The next settlement strictly after t (venues label the CURRENT period with its settlement time)."""
    step = int(int_h * H)
    return (t_ms // step + 1) * step


def row(rate, next_ms, int_h=8.0, mark=100.0, index=100.0, bid=99.99, ask=100.01, turn=1e9):
    return [rate, next_ms, int_h, mark, index, bid, ask, turn]


# ── parsers ────────────────────────────────────────────────────────────────────────────────────────────────────────
class BaseTest(unittest.TestCase):
    def test_plain_usdt_perp(self):
        self.assertEqual(fs.norm_base("BTCUSDT"), ("BTC", 1))

    def test_multiplier_prefixes_are_normalised(self):
        self.assertEqual(fs.norm_base("1000PEPEUSDT"), ("PEPE", 1000))
        self.assertEqual(fs.norm_base("10000SATSUSDT"), ("SATS", 10000))
        self.assertEqual(fs.norm_base("1000000MOGUSDT"), ("MOG", 1000000))
        self.assertEqual(fs.norm_base("1MBABYDOGEUSDT"), ("BABYDOGE", 1000000))

    def test_tokens_that_only_start_with_a_digit_are_not_scaled(self):
        self.assertEqual(fs.norm_base("1INCHUSDT"), ("1INCH", 1))
        self.assertEqual(fs.norm_base("1000USDT"), ("1000", 1))                 # nothing after the prefix: a token name

    def test_dated_contracts_other_quotes_and_garbage_are_rejected(self):
        for s in ("BTCUSDT_261225", "BTC-26DEC25", "BTCPERP", "BTCUSDC", "USDT", "", None, "ETH-USDT", "ETH_USDT"):
            self.assertIsNone(fs.norm_base(s), s)


class ParserTest(unittest.TestCase):
    NEXT = 1764576000000

    def test_binance_joins_premium_index_book_ticker_24h_and_interval(self):
        prem = [{"symbol": "BTCUSDT", "markPrice": "90000.0", "indexPrice": "90010.0", "lastFundingRate": "0.00010000",
                 "interestRate": "0.0001", "nextFundingTime": self.NEXT, "time": 1},
                {"symbol": "ETHUSDT", "markPrice": "3000", "indexPrice": "3001", "lastFundingRate": "-0.0002",
                 "nextFundingTime": self.NEXT - 4 * H, "time": 1},
                {"symbol": "1000PEPEUSDT", "markPrice": "0.012", "indexPrice": "0.012", "lastFundingRate": "0.0003",
                 "nextFundingTime": self.NEXT, "time": 1},
                {"symbol": "BTCUSDT_261225", "markPrice": "91000", "indexPrice": "90010", "lastFundingRate": "",
                 "nextFundingTime": 0, "time": 1},
                {"symbol": "OLDUSDT", "markPrice": "1", "indexPrice": "1", "lastFundingRate": "0.0001",
                 "nextFundingTime": 0, "time": 1},                                  # settling / delisted: no schedule
                {"symbol": "NORATEUSDT", "markPrice": "1", "indexPrice": "1", "lastFundingRate": "",
                 "nextFundingTime": self.NEXT, "time": 1}]
        book = [{"symbol": "BTCUSDT", "bidPrice": "89999.9", "bidQty": "5", "askPrice": "90000.1", "askQty": "3"},
                {"symbol": "1000PEPEUSDT", "bidPrice": "0.01199", "bidQty": "1", "askPrice": "0.01201", "askQty": "1"}]
        t24 = [{"symbol": "BTCUSDT", "quoteVolume": "12345678901.5"}, {"symbol": "ETHUSDT", "quoteVolume": "5000000000"}]
        q = fs.parse_binance([prem, book, t24], {"ETHUSDT": 4.0})
        self.assertEqual(sorted(q), ["BTC", "ETH", "PEPE"])
        self.assertEqual(q["BTC"], [0.0001, self.NEXT, 8.0, 90000.0, 90010.0, 89999.9, 90000.1, 12345678901.5])
        self.assertEqual(q["ETH"][2], 4.0)                                     # interval from fundingInfo
        self.assertEqual(q["ETH"][5:7], [None, None])                         # not in bookTicker: unknown, not zero
        self.assertAlmostEqual(q["PEPE"][3], 0.012 / 1000, places=15)           # price per ONE token
        self.assertAlmostEqual(q["PEPE"][5], 0.01199 / 1000, places=15)
        self.assertIsNone(q["PEPE"][7])                                       # not in 24hr

    def test_binance_funding_info(self):
        info = [{"symbol": "ETHUSDT", "adjustedFundingRateCap": "0.02", "fundingIntervalHours": 4, "disclaimer": False},
                {"symbol": "XUSDT", "fundingIntervalHours": "1"}, {"symbol": "BAD"}]
        self.assertEqual(fs.parse_binance_info(info), {"ETHUSDT": 4.0, "XUSDT": 1.0})

    def test_bitget_rate_interval_and_next_come_from_current_fund_rate(self):
        tick = {"code": "00000", "data": [
            {"symbol": "BTCUSDT", "category": "USDT-FUTURES", "bid1Price": "89999", "ask1Price": "90001",
             "markPrice": "90000", "indexPrice": "90005", "fundingRate": "0.00005", "turnover24h": "5000000000"},
            {"symbol": "ETHUSDT", "bid1Price": "2999", "ask1Price": "3001", "markPrice": "3000", "indexPrice": "3000",
             "fundingRate": "0.0001", "turnover24h": "100"}]}
        fund = {"code": "00000", "data": [
            {"symbol": "BTCUSDT", "fundingRate": "0.00006", "fundingRateInterval": "4", "nextUpdate": str(self.NEXT)}]}
        q = fs.parse_bitget([tick, fund], None)
        self.assertEqual(list(q), ["BTC"])                                     # ETH: no settlement time known -> skipped
        self.assertEqual(q["BTC"], [0.00006, self.NEXT, 4.0, 90000.0, 90005.0, 89999.0, 90001.0, 5e9])

    def test_bybit_keeps_usdt_perpetuals_only(self):
        j = {"retCode": 0, "result": {"category": "linear", "list": [
            {"symbol": "BTCUSDT", "markPrice": "90000", "indexPrice": "90004", "fundingRate": "0.0001",
             "nextFundingTime": str(self.NEXT), "fundingIntervalHour": "8", "bid1Price": "89999.5",
             "ask1Price": "90000.5", "turnover24h": "8000000000"},
            {"symbol": "BTCPERP", "markPrice": "90000", "fundingRate": "0.0001", "nextFundingTime": str(self.NEXT)},
            {"symbol": "BTC-26DEC25", "markPrice": "91000", "fundingRate": "", "nextFundingTime": "0"},
            {"symbol": "SOLUSDT", "markPrice": "150", "indexPrice": "150", "fundingRate": "-0.0001",
             "nextFundingTime": str(self.NEXT), "fundingIntervalHour": "", "bid1Price": "", "ask1Price": "150.01",
             "turnover24h": "1"}]}, "time": 1}
        q = fs.parse_bybit([j], None)
        self.assertEqual(sorted(q), ["BTC", "SOL"])
        self.assertEqual(q["BTC"], [0.0001, self.NEXT, 8.0, 90000.0, 90004.0, 89999.5, 90000.5, 8e9])
        self.assertEqual(q["SOL"][2], 8.0)                                     # empty interval -> venue default
        self.assertIsNone(q["SOL"][5])

    def test_okx_uses_the_current_period_settlement_and_derives_the_interval(self):
        # shape verified by `--probe` on md-tokyo 2026-12-01 (the OKX docs page was too large to read)
        fund = {"code": "0", "data": [
            {"instId": "BTC-USDT-SWAP", "fundingRate": "0.0001", "fundingTime": str(self.NEXT),
             "nextFundingTime": str(self.NEXT + 8 * H)},
            {"instId": "BTC-USD-SWAP", "fundingRate": "0.0001", "fundingTime": str(self.NEXT),
             "nextFundingTime": str(self.NEXT + 8 * H)},                        # coin-margined: not USDT
            {"instId": "ETH-USDT-SWAP", "fundingRate": "-0.0002", "fundingTime": str(self.NEXT),
             "nextFundingTime": str(self.NEXT + 4 * H)}]}
        tick = {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "last": "90000", "bidPx": "89999.9", "askPx": "90000.1",
                                       "volCcy24h": "50000"}]}
        mark = {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "markPx": "90000.5"}]}
        q = fs.parse_okx([fund, tick, mark], None)
        self.assertEqual(sorted(q), ["BTC", "ETH"])
        self.assertEqual(q["BTC"], [0.0001, self.NEXT, 8.0, 90000.5, None, 89999.9, 90000.1, 50000 * 90000.0])
        self.assertEqual(q["ETH"][1:3], [self.NEXT, 4.0])
        self.assertEqual(q["ETH"][3:], [None, None, None, None, None])

    def test_parsers_survive_error_shapes(self):
        for p in (fs.parse_binance, fs.parse_bitget, fs.parse_bybit, fs.parse_okx):
            self.assertEqual(p([{"code": "40001"}, None, None], None), {})
            self.assertEqual(p([], None), {})


# ── fetching and recording ─────────────────────────────────────────────────────────────────────────────────────────
class FakeFetcher:
    def __init__(self, routes: dict, stop_after: int | None = None, stop: threading.Event | None = None):
        self.routes, self.calls, self.stop_after, self.stop = routes, [], stop_after, stop

    def get(self, v, path):
        self.calls.append((v.name, path))
        r = self.routes.get((v.name, path))
        if isinstance(r, Exception):
            raise r
        if r is None:
            raise RuntimeError(f"no route {v.name} {path}")
        return r

    def close(self):
        pass


def bybit_payload(sym_rates: dict, next_ms=1764576000000):
    return {"retCode": 0, "result": {"list": [
        {"symbol": s + "USDT", "markPrice": "100", "indexPrice": "100", "fundingRate": str(r), "nextFundingTime": str(next_ms),
         "fundingIntervalHour": "8", "bid1Price": "99.99", "ask1Price": "100.01", "turnover24h": "1e9"}
        for s, r in sym_rates.items()]}}


def venues_two():
    a = fs.PerpVenue("bybit", "h", ("/a",), fs.parse_bybit)
    b = fs.PerpVenue("other", "h", ("/b",), fs.parse_bybit, meta_path="/m", meta_parse=lambda j: {"m": j})
    return a, b


class SnapshotTest(unittest.TestCase):
    def test_ok_and_meta_refresh(self):
        a, b = venues_two()
        f = FakeFetcher({("other", "/m"): 1, ("other", "/b"): bybit_payload({"BTC": 0.0001})})
        s = fs.snapshot(f, b)
        self.assertIn("BTC", s["q"])
        self.assertEqual(b.meta, {"m": 1})
        fs.snapshot(f, b)
        self.assertEqual([c for c in f.calls if c[1] == "/m"], [("other", "/m")])     # meta fetched once per hour

    def test_failure_and_empty_parse_are_errors_not_exceptions(self):
        a, _ = venues_two()
        self.assertIn("boom", fs.snapshot(FakeFetcher({("bybit", "/a"): RuntimeError("boom")}), a)["err"])
        self.assertIn("0 perps", fs.snapshot(FakeFetcher({("bybit", "/a"): {"result": {"list": []}}}), a)["err"])


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _read(self):
        files = fs.round_files(self.root)
        lines = [p for f in files for _, p in md.read_file(f) if not p.startswith("#")]
        return [json.loads(x) for x in lines]

    def test_rounds_are_written_with_shared_bases_only_and_errors_isolated(self):
        a, b = venues_two()
        f = FakeFetcher({("bybit", "/a"): bybit_payload({"BTC": 0.0001, "ONLYA": 0.0002}),
                         ("other", "/m"): 0, ("other", "/b"): bybit_payload({"BTC": 0.0003})})
        code = fs.scan([a, b], self.root, threading.Event(), f, interval=0.01, max_rounds=3, log=lambda m: None)
        self.assertEqual(code, 0)
        rs = self._read()
        self.assertEqual(len(rs), 3)
        self.assertEqual(sorted(rs[0]["v"]["bybit"]["q"]), ["BTC"])            # ONLYA can never form a pair
        f.routes[("other", "/b")] = RuntimeError("down")
        fs.scan([a, b], self.root, threading.Event(), f, interval=0.01, max_rounds=1, log=lambda m: None)
        last = self._read()[-1]["v"]
        self.assertIn("down", last["other"]["err"])
        self.assertEqual(last["bybit"]["q"], {})                               # nothing shared this round

    def test_spot_rows_are_written_only_for_coins_with_a_perpetual(self):
        perp = fs.PerpVenue("bybit", "h", ("/a",), fs.parse_bybit)
        spot = fs.PerpVenue("bybit_spot", "h", ("/s",), fs.parse_bybit_spot)
        spot2 = fs.PerpVenue("okx_spot", "h", ("/s2",), fs.parse_bybit_spot)
        book = {"result": {"list": [
            {"symbol": "BTCUSDT", "bid1Price": "99.99", "ask1Price": "100.01", "turnover24h": "1e9"},
            {"symbol": "SPOTUSDT", "bid1Price": "1", "ask1Price": "1.01", "turnover24h": "1e9"}]}}
        f = FakeFetcher({("bybit", "/a"): bybit_payload({"BTC": 0.0001}), ("bybit_spot", "/s"): book,
                         ("okx_spot", "/s2"): book})
        fs.scan([perp, spot, spot2], self.root, threading.Event(), f, interval=0.01, max_rounds=1, log=lambda m: None)
        v = self._read()[0]["v"]
        self.assertEqual(sorted(v["bybit_spot"]["q"]), ["BTC"])                # SPOT is on two spot venues, no perp
        self.assertEqual(sorted(v["okx_spot"]["q"]), ["BTC"])
        self.assertEqual(sorted(v["bybit"]["q"]), ["BTC"])

    def test_disk_full_stops_with_code_3(self):
        a, b = venues_two()
        f = FakeFetcher({("bybit", "/a"): bybit_payload({"BTC": 0.0001}), ("other", "/m"): 0,
                         ("other", "/b"): bybit_payload({"BTC": 0.0001})})
        code = fs.scan([a, b], self.root, threading.Event(), f, interval=0.01, max_rounds=5,
                       free_bytes=lambda p: 0, log=lambda m: None)
        self.assertEqual(code, fs.EXIT_DISK_FULL)
        self.assertEqual(self._read(), [])


# ── analysis ───────────────────────────────────────────────────────────────────────────────────────────────────────
class TrackTest(unittest.TestCase):
    T = nxt(START)                                                          # 08:00Z

    def test_settled_rate_is_the_last_observation_with_the_old_label(self):
        tr = fs.Track()
        tr.observe(self.T - 20 * 60_000, 0.0001, self.T, 8)
        tr.observe(self.T - 60_000, 0.0002, self.T, 8)
        tr.observe(self.T + 60_000, 0.0009, self.T + 8 * H, 8)
        self.assertEqual(tr.settles, [(self.T, 0.0002, 8)])
        self.assertEqual(tr.missed, 0)

    def test_old_label_still_shown_shortly_after_the_settlement_counts(self):       # B-13: labels switch AFTER T
        tr = fs.Track()
        tr.observe(self.T - 60_000, 0.0001, self.T, 8)
        tr.observe(self.T + 90_000, 0.0003, self.T, 8)
        tr.observe(self.T + 150_000, 0.0009, self.T + 8 * H, 8)
        self.assertEqual(tr.settles, [(self.T, 0.0003, 8)])

    def test_a_stale_last_observation_is_a_missed_settlement(self):
        tr = fs.Track()
        tr.observe(self.T - 30 * 60_000, 0.0001, self.T, 8)                  # then a 35 min outage
        tr.observe(self.T + 5 * 60_000, 0.0009, self.T + 8 * H, 8)
        self.assertEqual((tr.settles, tr.missed), ([], 1))

    def test_a_label_stuck_long_after_the_settlement_is_missed(self):
        tr = fs.Track()
        tr.observe(self.T - 60_000, 0.0001, self.T, 8)
        tr.observe(self.T + 20 * 60_000, 0.0001, self.T, 8)                   # stuck 20 min past T
        tr.observe(self.T + 21 * 60_000, 0.0009, self.T + 8 * H, 8)
        self.assertEqual((tr.settles, tr.missed), ([], 1))

    def test_skipped_intervals_count_as_missed(self):
        tr = fs.Track()
        tr.observe(self.T - 60_000, 0.0001, self.T, 8)
        tr.observe(self.T + 16 * H + 60_000, 0.0009, self.T + 24 * H, 8)      # down for the next two settlements
        self.assertEqual(tr.settles, [(self.T, 0.0001, 8)])                    # T itself was seen fresh just before
        self.assertEqual(tr.missed, 2)

    def test_first_observation_and_a_label_going_back_settle_nothing(self):
        tr = fs.Track()
        tr.observe(self.T - 60_000, 0.0001, self.T, 8)
        tr.observe(self.T - 30_000, 0.0001, self.T - 8 * H, 8)                # venue glitch
        self.assertEqual((tr.settles, tr.missed), ([], 0))


def write_rounds(root: str, specs: dict, hours: float, step_min: float = 5, start: int = START):
    """specs: {venue: fn(t_ms) -> {base: row} | None (venue down)}."""
    w = md.HourlyWriter(root, "rounds", flush_s=0)
    t = start
    while t < start + hours * H:
        snaps = {}
        for v, fn in specs.items():
            q = fn(t)
            snaps[v] = {"t0": t * 10**6, "t1": t * 10**6, "q": q} if q is not None else {"t0": t * 10**6, "t1": t * 10**6,
                                                                                          "err": "down"}
        w.write(t * 10**6, json.dumps({"t": t * 10**6, "v": snaps}))
        t += int(step_min * 60_000)
    w.close()


def const(rate, int_h=8.0, **kw):
    return lambda t: {"X": row(rate, nxt(t, int_h), int_h, **kw)}


class PairAnalysisTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_(self, specs, hours=96.0, **kw):
        write_rounds(self.root, specs, hours)
        return fs.analyse(fs.round_files(self.root), **kw)

    def pair(self, a, base="X"):
        rows = [p for p in a["pairs"] if p["base"] == base]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    def test_constant_spread_short_the_payer_venue(self):
        p = self.pair(self.run_({"binance": const(0.0003), "bybit": const(0.0001)}))
        self.assertEqual((p["a"], p["b"], p["short"], p["long"], p["status"]), ("binance", "bybit", "binance", "bybit", "ok"))
        self.assertAlmostEqual(p["h1_bps_day"], 6.0, places=6)                 # 2 bps per 8 h
        self.assertAlmostEqual(p["oos_bps_day"], 6.0, places=6)
        self.assertAlmostEqual(p["oos_pct_yr"], 6.0 * 365 / 100, places=6)
        self.assertAlmostEqual(p["breakeven_days"], 22.0 / 6.0, places=6)
        self.assertAlmostEqual(p["consistent"], 1.0, places=9)

    def test_the_side_comes_from_the_first_half_only(self):
        mid = START + 48 * H

        def flips(t):                                                       # pays 3 bps, then nothing
            return {"X": row(0.0003 if t < mid else 0.0, nxt(t))}
        p = self.pair(self.run_({"binance": flips, "bybit": const(0.0001)}))
        self.assertEqual(p["short"], "binance")
        self.assertGreater(p["h1_bps_day"], 0)
        self.assertLess(p["oos_bps_day"], 0)                                   # no hindsight: the flip costs
        self.assertIsNone(p["breakeven_days"])

    def test_a_negative_first_half_shorts_the_other_venue(self):
        p = self.pair(self.run_({"binance": const(-0.0002), "bybit": const(0.0001)}))
        self.assertEqual((p["short"], p["long"]), ("bybit", "binance"))
        self.assertAlmostEqual(p["oos_bps_day"], 9.0, places=6)

    def test_mixed_intervals_accrue_per_hour(self):
        p = self.pair(self.run_({"binance": const(0.0001, 4.0), "bybit": const(0.0002, 8.0)}))
        self.assertAlmostEqual(p["h1_bps_day"], 0.0, places=6)                  # 6 bps/day on both venues
        self.assertAlmostEqual(p["oos_bps_day"], 0.0, places=6)

    def test_different_tokens_behind_one_ticker_are_excluded(self):
        a = self.run_({"binance": const(0.0003), "bybit": const(0.0001, mark=200.0, bid=199.9, ask=200.1)})
        self.assertEqual(self.pair(a)["status"], "identity")
        self.assertEqual(a["ranked"], [])

    def test_thin_markets_are_excluded(self):
        a = self.run_({"binance": const(0.0003, turn=4e6), "bybit": const(0.0001)}, min_turnover=5e6)
        self.assertEqual(self.pair(a)["status"], "liquidity")
        self.assertEqual(a["ranked"], [])

    def test_too_few_settlements_in_a_half_is_data(self):
        def down_early(t):                                                  # first settlement seen: Dec 2 16:00 only
            return None if t < START + 38 * H else {"X": row(0.0003, nxt(t))}
        p = self.pair(self.run_({"binance": down_early, "bybit": const(0.0001)}))
        self.assertEqual(p["status"], "data")

    def test_daily_consistency_counts_days_with_the_chosen_sign(self):
        def wobble(t):                                                      # day 3 of 4 reverses
            day = (t - START) // (24 * H)
            return {"X": row(-0.0002 if day == 2 else 0.0003, nxt(t))}
        p = self.pair(self.run_({"binance": wobble, "bybit": const(0.0001)}))
        self.assertEqual(p["short"], "binance")
        self.assertAlmostEqual(p["consistent"], 3 / 4, places=9)

    def test_entry_cost_uses_bid_and_ask_of_the_chosen_side(self):
        # short binance (sell at its bid 99.95), long bybit (buy at its ask 100.05): 10 bps to get in
        p = self.pair(self.run_({"binance": const(0.0003, bid=99.95, ask=100.0),
                                 "bybit": const(0.0001, bid=99.0, ask=100.05)}))
        self.assertAlmostEqual(p["entry_bps_p50"], (100.05 / 99.95 - 1) * 1e4, places=6)

    def test_basis_is_mark_a_over_mark_b(self):
        p = self.pair(self.run_({"binance": const(0.0003, mark=100.05), "bybit": const(0.0001, mark=100.0)}))
        self.assertAlmostEqual(p["basis_p50"], 5.0, places=6)

    def test_ranking_keeps_ok_pairs_best_out_of_sample_first(self):
        def two(r_x, r_y):
            return lambda t: {"X": row(r_x, nxt(t)), "Y": row(r_y, nxt(t))}
        a = self.run_({"binance": two(0.0003, 0.0009), "bybit": two(0.0001, 0.0001)})
        self.assertEqual([p["base"] for p in a["ranked"]], ["Y", "X"])

    def test_venue_stats_count_rounds_errors_and_settlements(self):
        def flaky(t):
            return None if (t - START) // 60_000 % 60 == 0 else {"X": row(0.0001, nxt(t))}
        a = self.run_({"binance": const(0.0003), "bybit": flaky}, hours=24)
        st = a["venues"]
        self.assertEqual(st["binance"]["err"], 0)
        self.assertEqual(st["bybit"]["err"], 24)                               # one per hour
        self.assertEqual(st["binance"]["settles"], 2)                           # 08:00, 16:00 (00:00 next day is outside)
        self.assertEqual(st["binance"]["missed"], 0)

    def test_round_files_last_hours_is_relative_to_the_newest_data(self):
        write_rounds(self.root, {"binance": const(0.0003), "bybit": const(0.0001)}, 96)
        all_f, last = fs.round_files(self.root), fs.round_files(self.root, 48)
        self.assertEqual(len(all_f), 96)
        self.assertEqual(len(last), 48)
        self.assertEqual(last, all_f[-48:])

    def test_since_drops_older_rounds(self):
        write_rounds(self.root, {"binance": const(0.0003), "bybit": const(0.0001)}, 96)
        a = fs.analyse(fs.round_files(self.root), since_ns=(START + 72 * H) * 10**6)
        self.assertGreaterEqual(a["first_ns"], (START + 72 * H) * 10**6)


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_report_sections_and_cli(self):
        write_rounds(self.root, {"binance": const(0.0003), "bybit": const(0.0001, turn=1e3)}, 96)
        write_rounds(self.root, {"binance": lambda t: {"Z": row(0.0004, nxt(t))},
                                 "bitget": lambda t: {"Z": row(0.0001, nxt(t))}}, 96, start=START + 1000)
        txt = fs.report(fs.analyse(fs.round_files(self.root)))
        for s in ("## 1. Data", "## 2. Peringkat", "## 3. Dikecualikan", "| Z | binance/bitget |", "likuiditas"):
            self.assertIn(s, txt)
        out = subprocess.run([sys.executable, TOOL, "--report", self.root, "--last-hours", "48"], capture_output=True,
                             text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("## 2. Peringkat", out.stdout)

    def test_report_on_an_empty_directory(self):
        out = subprocess.run([sys.executable, TOOL, "--report", self.root], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("tidak ada data", out.stdout)

    def test_cli_rejects_bad_arguments(self):
        for args in (["--interval", "5"], ["--venues", "binance"], ["--venues", "binance,nope"],
                     ["--report", self.root, "--last-hours", "0"]):
            r = subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, args)


if __name__ == "__main__":
    unittest.main()


# ── B-16: the label spacing, not the venue's reported interval, says how long a period was ────────────────────────────
class IntervalTest(unittest.TestCase):
    T = nxt(START)

    def test_a_reported_interval_shorter_than_the_label_spacing_counts_no_missed_settlement(self):
        tr, T = fs.Track(), self.T
        for k, r in enumerate((0.0001, 0.0002, 0.0003)):                        # venue says 4 h, settles every 8 h
            tr.observe(T + k * 8 * H - 60_000, r, T + k * 8 * H, 4)
            tr.observe(T + k * 8 * H + 60_000, r + 0.0001, T + (k + 1) * 8 * H, 4)
        self.assertEqual(tr.missed, 0)
        self.assertEqual(tr.settles, [(T, 0.0001, 4), (T + 8 * H, 0.0002, 8.0), (T + 16 * H, 0.0003, 8.0)])
        self.assertEqual(tr.int_mismatch, 2)

    def test_a_reported_interval_longer_than_the_label_spacing_gives_the_real_period(self):
        tr, T = fs.Track(), self.T
        for k in range(3):                                                    # venue says 8 h, settles every 4 h
            tr.observe(T + k * 4 * H - 60_000, 0.0001, T + k * 4 * H, 8)
            tr.observe(T + k * 4 * H + 60_000, 0.0001, T + (k + 1) * 4 * H, 8)
        self.assertEqual([s[2] for s in tr.settles], [8, 4.0, 4.0])
        self.assertEqual((tr.missed, tr.int_mismatch), (0, 2))

    def test_after_a_gap_the_known_spacing_estimates_the_missed_settlements_and_is_forgotten(self):
        tr, T = fs.Track(), self.T
        tr.observe(T - 60_000, 0.0001, T, 4)
        tr.observe(T + 60_000, 0.0001, T + 8 * H, 4)                          # spacing 8 h learned
        tr.observe(T + 8 * H + 30 * 60_000, 0.0001, T + 16 * H, 4)            # down 8.5 h: T + 8 h missed, nothing else
        self.assertEqual((tr.missed, tr.missed_at), (1, [T + 8 * H]))
        self.assertIsNone(tr.period_h)

    def test_missed_settlement_times_are_kept(self):
        tr, T = fs.Track(), self.T
        tr.observe(T - 60_000, 0.0001, T, 8)
        tr.observe(T + 16 * H + 60_000, 0.0009, T + 24 * H, 8)
        self.assertEqual(tr.missed_at, [T + 8 * H, T + 16 * H])

    def test_a_gap_shorter_than_half_an_hour_cannot_hide_a_settlement(self):
        tr, T = fs.Track(), self.T
        tr.observe(T - 9 * 60_000, 0.0001, T, 4)                              # last old label 9 min before T
        tr.observe(T + 20 * 60_000, 0.0001, T + 8 * H, 4)                     # 29 min later: continuous
        self.assertEqual((tr.missed, tr.period_h), (0, 8.0))

    def test_analysis_accrues_per_real_period_and_reports_the_mismatch(self):
        root = tempfile.mkdtemp()
        try:
            write_rounds(root, {"binance": lambda t: {"X": row(0.0003, nxt(t, 8), 4.0)},
                                "bybit": const(0.0001)}, 96)
            a = fs.analyse(fs.round_files(root))
            p = [x for x in a["pairs"] if x["base"] == "X"][0]
            self.assertAlmostEqual(p["oos_bps_day"], 6.0, places=6)          # old rule: 15 (rate over 4 h)
            self.assertEqual(a["venues"]["binance"]["missed"], 0)            # old rule: one per settlement
            self.assertGreater(a["venues"]["binance"]["mismatch"], 0)
            self.assertEqual(a["venues"]["bybit"]["mismatch"], 0)
            self.assertIn("Jarak label ≠ interval venue", fs.report(a))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class SampleTest(unittest.TestCase):
    def test_a_capped_sample_stays_uniform_and_bounded(self):
        s = fs.Sample(cap=4)
        for i in range(100):
            s.add(i)
        self.assertLessEqual(len(s.xs), 4)
        self.assertGreater(s.stride, 1)
        self.assertEqual(s.xs, list(range(0, 100, s.stride)))
        self.assertEqual(s.q(0.0), 0)

    def test_basis_samples_are_capped_in_the_analysis(self):
        root = tempfile.mkdtemp()
        try:
            write_rounds(root, {"binance": const(0.0003, mark=100.05), "bybit": const(0.0001)}, 96)   # 1,152 rounds
            a = fs.analyse(fs.round_files(root), basis_every=1, basis_cap=64)
            self.assertLessEqual(a["basis_n_max"], 64)
            self.assertGreater(a["basis_n_max"], 16)
            self.assertAlmostEqual([p for p in a["pairs"] if p["base"] == "X"][0]["basis_p50"], 5.0, places=6)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_the_entry_cost_column_is_not_presented_as_a_one_way_gain(self):
        root = tempfile.mkdtemp()
        try:
            write_rounds(root, {"binance": const(0.0003), "bybit": const(0.0001)}, 48)
            txt = fs.report(fs.analyse(fs.round_files(root)))
            self.assertNotIn("keluar kira-kira sama", txt)
            self.assertIn("dibayar balik", txt)
            self.assertIn("spread dan perubahan basis tidak termasuk", txt)
        finally:
            shutil.rmtree(root, ignore_errors=True)


# ── forward test: the pair choice is made on data before the cut only, then judged after it ───────────────────────────
CUT = START + 72 * H                                                          # 2026-12-04 00:01Z, on the 5-min grid
LAST = START + 144 * H - 5 * 60_000                                           # last round written for 144 h


def price_bps(in_s=99.99, in_l=100.01, out_s=100.01, out_l=99.99):
    return ((in_s - out_s) / in_s + (out_l - in_l) / in_l) * 1e4


class ForwardTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_fw(self, specs, hours=144.0, **kw):
        write_rounds(self.root, specs, hours)
        return fs.forward(fs.round_files(self.root), CUT * 10**6, **kw)

    def one(self, fw):
        self.assertEqual(len(fw["selected"]), 1, fw["selected"])
        return fw["selected"][0]

    def test_the_rule_filters_and_one_pair_per_coin(self):
        def bn(t):
            d = (t - START) // (24 * H)
            return {"X": row(0.0003, nxt(t)),                                       # 6 bps/day vs bybit
                    "Y": row(0.0009, nxt(t), turn=5e6),                             # thin: out
                    "Z": row(0.0006, nxt(t), mark=101.0 if (t // (5 * 60_000)) % 3 == 0 else 100.0),   # wide basis: out
                    "W": row(0.0010 if d == 0 else 0.00005, nxt(t)),                # right way 2 days of 3: out
                    "Q": row(0.0001 if t < CUT else 0.0020, nxt(t)),                # only after the cut: never
                    "V": row(0.0012, nxt(t), turn=5e6 if t < CUT else 5e7),          # thick only after the cut: out
                    "U": row(0.0011, nxt(t), mark=100.0 if t < CUT or (t // (5 * 60_000)) % 3 else 101.0)}   # in
        fw = self.run_fw({"binance": bn, "bybit": lambda t: {k: row(0.0001, nxt(t)) for k in "XYZWQVU"},
                          "okx": lambda t: {"X": row(0.00005, nxt(t))}})            # X binance/okx 7.5 > binance/bybit 6
        self.assertEqual([(p["base"], p["a"], p["b"], p["short"], p["long"]) for p in fw["selected"]],
                         [("U", "binance", "bybit", "binance", "bybit"), ("X", "binance", "okx", "binance", "okx")])
        self.assertAlmostEqual(fw["selected"][1]["spread_bps_day"], 7.5, places=6)
        self.assertEqual(fw["candidates"], 4)                                        # U and the three X pairs

    def test_top_n_by_spread_over_the_whole_selection_window(self):
        def bn(t):
            return {c: row(0.0001 + 0.0001 * (i + 1), nxt(t)) for i, c in enumerate("ABCDEFGHIJKL")}
        fw = self.run_fw({"binance": bn, "bybit": lambda t: {c: row(0.0001, nxt(t)) for c in "ABCDEFGHIJKL"}})
        self.assertEqual([p["base"] for p in fw["selected"]], list("LKJIHGFEDC"))

    def test_pnl_of_a_constant_spread(self):
        fw = self.run_fw({"binance": const(0.0003), "bybit": const(0.0001)}, capital=1000.0)
        p = self.one(fw)
        self.assertEqual((p["entry_ns"], p["exit_ns"]), (CUT * 10**6, LAST * 10**6))
        self.assertEqual(p["n_settles"], (8, 8))                                   # Dec 4 08:00 ... Dec 6 16:00
        self.assertAlmostEqual(p["funding_bps"], 16.0, places=6)
        self.assertAlmostEqual(p["price_bps"], price_bps(), places=6)
        self.assertAlmostEqual(p["net_bps"], 16.0 + price_bps() - 22.0, places=6)
        self.assertAlmostEqual(fw["per_leg_usd"], 500.0, places=9)
        self.assertAlmostEqual(fw["usd_total"], p["net_bps"] / 1e4 * 500.0, places=9)
        self.assertAlmostEqual(fw["usd_per_day"], fw["usd_total"] / ((LAST - CUT) / (24 * H)), places=9)

    def test_no_hindsight_the_side_chosen_before_the_cut_is_kept(self):
        fw = self.run_fw({"binance": lambda t: {"X": row(0.0003 if t < CUT else -0.0003, nxt(t))},
                          "bybit": const(0.0001)})
        p = self.one(fw)
        self.assertEqual(p["short"], "binance")
        self.assertAlmostEqual(p["funding_bps"], -32.0, places=6)

    def test_settlements_before_the_entry_do_not_count(self):
        def by(t):
            return None if CUT <= t < CUT + 9 * H else {"X": row(0.0001, nxt(t))}
        p = self.one(self.run_fw({"binance": const(0.0003), "bybit": by}))
        self.assertEqual(p["entry_ns"], (CUT + 9 * H) * 10**6)
        self.assertAlmostEqual(p["funding_bps"], 14.0, places=6)                   # Dec 4 08:00 is before the entry

    def test_missed_settlements_are_filled_with_that_venues_mean_and_counted(self):
        def by(t):
            return None if CUT + 30 * H <= t < CUT + 50 * H else {"X": row(0.0001, nxt(t))}
        p = self.one(self.run_fw({"binance": const(0.0003), "bybit": by}))
        self.assertEqual(p["missed"], 3)
        self.assertAlmostEqual(p["funding_bps"], 16.0, places=6)

    def test_largest_adverse_move_per_leg(self):
        def bn(t):
            m = 130.0 if CUT + 24 * H <= t < CUT + 25 * H else 100.0
            return {"X": row(0.0003, nxt(t), mark=m)}
        def by(t):
            m = 80.0 if CUT + 30 * H <= t < CUT + 31 * H else 100.0
            return {"X": row(0.0001, nxt(t), mark=m)}
        p = self.one(self.run_fw({"binance": bn, "bybit": by}))
        self.assertAlmostEqual(p["adv_short"], 0.30, places=9)
        self.assertAlmostEqual(p["adv_long"], 0.20, places=9)

    def test_daily_rows_if_closed_at_the_end_of_each_day(self):
        fw = self.run_fw({"binance": const(0.0003), "bybit": const(0.0001)})
        p = self.one(fw)
        self.assertEqual([d["day"] for d in p["daily"]], ["2026-12-04", "2026-12-05", "2026-12-06"])
        self.assertEqual([round(d["funding_bps"], 6) for d in p["daily"]], [4.0, 10.0, 16.0])
        self.assertAlmostEqual(p["daily"][-1]["net_bps"], p["net_bps"], places=9)
        self.assertAlmostEqual(fw["daily"][-1]["usd"], fw["usd_total"], places=9)

    def test_a_pair_without_quotes_after_the_cut_is_not_entered(self):
        fw = self.run_fw({"binance": lambda t: {"X": row(0.0003, nxt(t))} if t < CUT else {},
                          "bybit": const(0.0001)})
        p = self.one(fw)
        self.assertFalse(p["entered"])
        self.assertIsNone(fw["per_leg_usd"])
        self.assertEqual(fw["usd_total"], 0.0)

    def test_entered_without_any_exit_quote_counts_as_not_entered(self):
        fw = self.run_fw({"binance": lambda t: {"X": row(0.0003, nxt(t), ask=None if t >= CUT else 100.01)},
                          "bybit": const(0.0001)})
        self.assertFalse(self.one(fw)["entered"])
        self.assertIsNone(fw["per_leg_usd"])

    def test_report_and_cli(self):
        write_rounds(self.root, {"binance": const(0.0003), "bybit": const(0.0001)}, 144)
        txt = fs.report_forward(fs.forward(fs.round_files(self.root), CUT * 10**6))
        for s in ("## 1. Pasangan terpilih", "## 2. Hasil per pasangan", "## 3. Portofolio", "## 4. Per hari",
                  "| X | binance / bybit |", "dikunci"):
            self.assertIn(s, txt)
        ok = subprocess.run([sys.executable, TOOL, "--report", self.root, "--forward-from", "2026-12-04T00:01Z",
                             "--capital", "2000"], capture_output=True, text=True, timeout=120)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("## 3. Portofolio", ok.stdout)
        self.assertIn("$2,000", ok.stdout)
        late = subprocess.run([sys.executable, TOOL, "--report", self.root, "--forward-from", "2027-01-01"],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(late.returncode, 0, late.stderr)
        self.assertIn("belum ada data evaluasi", late.stdout)
        for bad in (["--report", self.root, "--forward-from", "kemarin"],
                    ["--report", self.root, "--forward-from", "2026-12-04", "--last-hours", "48"],
                    ["--forward-from", "2026-12-04"], ["--report", self.root, "--forward-from", "2026-12-04",
                                                       "--capital", "0"]):
            r = subprocess.run([sys.executable, TOOL, *bad], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, bad)


# ── B-19: two contracts on one venue under one name (Binance CAT stock perp vs 1000CAT) ─────────────────────────────
class CollisionTest(unittest.TestCase):
    NEXT = ParserTest.NEXT

    def bn(self, rows):
        prem = [{"symbol": s, "markPrice": m, "indexPrice": m, "lastFundingRate": "0.0001", "nextFundingTime": self.NEXT}
                for s, m, _ in rows]
        t24 = [{"symbol": s, "quoteVolume": v} for s, _, v in rows]
        return fs.parse_binance([prem, [], t24], {})

    def test_different_assets_under_one_name_are_dropped_whatever_the_order(self):
        rows = [("BTCUSDT", "90000", "1e9"), ("CATUSDT", "600", "2e7"), ("1000CATUSDT", "6.0", "5e7")]
        for rs in (rows, rows[::-1]):
            self.assertEqual(sorted(self.bn(rs)), ["BTC"])

    def test_a_third_contract_cannot_bring_a_dropped_name_back(self):
        rows = [("CATUSDT", "600", "2e7"), ("1000CATUSDT", "6.0", "5e7"), ("CAT2USDT", "1", "1"), ("1000000CATUSDT", "6000", "9e9")]
        self.assertNotIn("CAT", self.bn(rows))

    def test_the_same_token_under_two_multipliers_keeps_the_more_liquid_contract(self):
        rows = [("PEPEUSDT", "0.0000121", "1e6"), ("1000PEPEUSDT", "0.012", "5e8")]
        for rs in (rows, rows[::-1]):
            q = self.bn(rs)
            self.assertEqual(q["PEPE"][7], 5e8)
            self.assertAlmostEqual(q["PEPE"][3], 0.000012, places=12)

    def test_every_venue_parser_drops_a_collision(self):
        bg = fs.parse_bitget([{"data": [{"symbol": s, "markPrice": m, "indexPrice": m, "bid1Price": m, "ask1Price": m,
                                         "turnover24h": "1e7"} for s, m in (("CATUSDT", "600"), ("1000CATUSDT", "6"))]},
                              {"data": [{"symbol": s, "fundingRate": "0.0001", "fundingRateInterval": "8",
                                         "nextUpdate": str(self.NEXT)} for s in ("CATUSDT", "1000CATUSDT")]}], None)
        by = fs.parse_bybit([{"result": {"list": [{"symbol": s, "fundingRate": "0.0001", "nextFundingTime": str(self.NEXT),
                                                   "markPrice": m, "indexPrice": m, "bid1Price": m, "ask1Price": m,
                                                   "turnover24h": "1e7"} for s, m in (("CATUSDT", "600"),
                                                                                     ("1000CATUSDT", "6"))]}}], None)
        insts = ("CAT-USDT-SWAP", "1000CAT-USDT-SWAP")
        ok = fs.parse_okx([{"data": [{"instId": i, "fundingRate": "0.0001", "fundingTime": str(self.NEXT),
                                      "nextFundingTime": str(self.NEXT + 8 * H)} for i in insts]},
                           {"data": [{"instId": i, "last": m, "bidPx": m, "askPx": m, "volCcy24h": "1e5"}
                                     for i, m in zip(insts, ("600", "6"))]},
                           {"data": [{"instId": i, "markPx": m} for i, m in zip(insts, ("600", "6"))]}], None)
        for name, q in (("bitget", bg), ("bybit", by), ("okx", ok)):
            self.assertNotIn("CAT", q, name)

    def test_a_flapping_label_is_counted(self):
        tr, T = fs.Track(), nxt(START)
        for k in range(8):
            tr.observe(START + k * 60_000, 0.0001, T if k % 2 == 0 else T + 4 * H, 4 if k % 2 == 0 else 8)
        self.assertEqual(tr.back, 3)

    def test_a_stale_response_showing_a_passed_settlement_is_ignored(self):
        tr, T = fs.Track(), nxt(START)
        tr.observe(T - 60_000, 0.0001, T, 8)
        tr.observe(T + 60_000, 0.0002, T + 8 * H, 8)
        tr.observe(T + 120_000, 0.0001, T, 8)                                  # another server, not yet rolled over
        tr.observe(T + 180_000, 0.0002, T + 8 * H, 8)
        self.assertEqual((tr.settles, tr.missed, tr.back), ([(T, 0.0001, 8)], 0, 0))   # no double count, no flap

    def flap_rounds(self, root, hours=96):
        def bn(t):
            k = (t - START) // (5 * 60_000)
            return {"X": row(0.0003, nxt(t)), "C": row(0.0020, nxt(t) + (4 * H if k % 2 else 0), 8.0 if k % 2 else 4.0)}
        write_rounds(root, {"binance": bn, "bybit": lambda t: {"X": row(0.0001, nxt(t)), "C": row(0.0001, nxt(t))}}, hours)

    def test_analysis_drops_a_flapping_coin_and_keeps_it_out_of_the_venue_counts(self):
        root = tempfile.mkdtemp()
        try:
            self.flap_rounds(root)
            a = fs.analyse(fs.round_files(root))
            st = {p["base"]: p["status"] for p in a["pairs"]}
            self.assertEqual(st, {"X": "ok", "C": "ambiguous"})
            self.assertEqual(a["venues"]["binance"]["flap"], 1)
            self.assertEqual(a["venues"]["binance"]["missed"], 0)                 # the flapping coin's misses are not counted
            self.assertEqual(a["venues"]["bybit"]["flap"], 0)
            txt = fs.report(a)
            self.assertIn("nama bentrok", txt)
            self.assertIn("binance 1", txt)
            self.assertIn("Respons basi", txt)
            self.assertEqual(a["venues"]["binance"]["stale"], 0)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_two_genuine_schedule_changes_do_not_drop_a_coin(self):
        root = tempfile.mkdtemp()
        try:
            def bn(t):
                moved = START + 18 * H <= t < START + 18 * H + 5 * 60_000 or START + 50 * H <= t < START + 50 * H + 5 * 60_000
                return {"X": row(0.0003, nxt(t) - (4 * H if moved and nxt(t) - 4 * H > t else 0))}
            write_rounds(root, {"binance": bn, "bybit": const(0.0001)}, 96)
            a = fs.analyse(fs.round_files(root))
            self.assertEqual([p["status"] for p in a["pairs"]], ["ok"])
            self.assertEqual(a["venues"]["binance"]["flap"], 0)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_forward_selection_skips_a_flapping_coin(self):
        root = tempfile.mkdtemp()
        try:
            self.flap_rounds(root, 144)
            fw = fs.forward(fs.round_files(root), CUT * 10**6)
            self.assertEqual([p["base"] for p in fw["selected"]], ["X"])
            self.assertEqual(fw["ambiguous"], 1)
            self.assertIn("nama bentrok", fs.report_forward(fw))
        finally:
            shutil.rmtree(root, ignore_errors=True)


# ── carry on one venue: long spot + short perpetual on the same exchange (spot rows recorded since 2026-12-11) ───────
def srow(bid=99.99, ask=100.01, turn=1e9):
    return [None, None, None, None, None, bid, ask, turn]


CUT1 = START + 72 * H


class SpotParserTest(unittest.TestCase):
    def test_binance_spot_book_ticker_and_24h_mini(self):
        book = [{"symbol": "BTCUSDT", "bidPrice": "90000.0", "bidQty": "1", "askPrice": "90000.1", "askQty": "1"},
                {"symbol": "ETHBTC", "bidPrice": "0.03", "askPrice": "0.031"},
                {"symbol": "XUSDT", "bidPrice": "0", "askPrice": "0"}]
        t24 = [{"symbol": "BTCUSDT", "quoteVolume": "1500000000.5", "lastPrice": "90000"}]
        q = fs.parse_binance_spot([book, t24], None)
        self.assertEqual(q, {"BTC": [None, None, None, None, None, 90000.0, 90000.1, 1500000000.5]})

    def test_bybit_bitget_okx_spot(self):
        by = fs.parse_bybit_spot([{"result": {"category": "spot", "list": [
            {"symbol": "BTCUSDT", "bid1Price": "90000", "bid1Size": "1", "ask1Price": "90001", "ask1Size": "1",
             "turnover24h": "800000000"}, {"symbol": "BTCUSDC", "bid1Price": "1", "ask1Price": "1"}]}}], None)
        self.assertEqual(by, {"BTC": [None, None, None, None, None, 90000.0, 90001.0, 8e8]})
        bg = fs.parse_bitget_spot([{"code": "00000", "data": [
            {"category": "SPOT", "symbol": "BTCUSDT", "lastPrice": "90253.5", "ask1Price": "90253.5",
             "bid1Price": "90253.49", "turnover24h": "677732572.225658"}]}], None)
        self.assertEqual(bg["BTC"][5:], [90253.49, 90253.5, 677732572.225658])
        ok = fs.parse_okx_spot([{"code": "0", "data": [
            {"instType": "SPOT", "instId": "BTC-USDT", "bidPx": "90000", "askPx": "90000.1", "volCcy24h": "900000000"},
            {"instType": "SPOT", "instId": "BTC-USDC", "bidPx": "1", "askPx": "1"},
            {"instType": "SPOT", "instId": "BTC-USDT-SWAP", "bidPx": "1", "askPx": "1"}]}], None)
        self.assertEqual(ok, {"BTC": [None, None, None, None, None, 90000.0, 90000.1, 9e8]})

    def test_a_crossed_spot_book_is_dropped(self):
        self.assertEqual(fs.parse_binance_spot([[{"symbol": "BTCUSDT", "bidPrice": "90001", "askPrice": "90000"}], []],
                                               None), {})

    def test_one_spot_token_under_two_multipliers_keeps_the_more_liquid_book(self):
        book = [{"symbol": "PEPEUSDT", "bidPrice": "0.0000120", "askPrice": "0.0000121"},
                {"symbol": "1000PEPEUSDT", "bidPrice": "0.0120", "askPrice": "0.0121"}]
        t24 = [{"symbol": "PEPEUSDT", "quoteVolume": "1e6"}, {"symbol": "1000PEPEUSDT", "quoteVolume": "5e8"}]
        self.assertEqual(fs.parse_binance_spot([book, t24], None)["PEPE"][7], 5e8)

    def test_spot_collision_uses_the_mid_price(self):
        book = [{"symbol": "CATUSDT", "bidPrice": "600", "askPrice": "601"},
                {"symbol": "1000CATUSDT", "bidPrice": "6", "askPrice": "6.01"}]
        self.assertNotIn("CAT", fs.parse_binance_spot([book, []], None))

    def test_spot_venues_are_scanned(self):
        vs = {v.name: v for v in fs.default_venues()}
        self.assertEqual(vs["binance_spot"].host, "api.binance.com")
        self.assertEqual(vs["binance_spot"].paths, ("/api/v3/ticker/bookTicker", "/api/v3/ticker/24hr?type=MINI"))
        self.assertEqual(vs["bybit_spot"].paths, ("/v5/market/tickers?category=spot",))
        self.assertEqual(vs["bitget_spot"].paths, ("/api/v3/market/tickers?category=SPOT",))
        self.assertEqual(vs["okx_spot"].paths, ("/api/v5/market/tickers?instType=SPOT",))

    def test_spot_rows_are_kept_only_for_coins_with_a_perpetual(self):
        snaps = {"binance": {"q": {"X": row(0.0001, 1)}}, "binance_spot": {"q": {"X": srow(), "SPOTONLY": srow()}},
                 "bybit_spot": {"q": {"SPOTONLY": srow()}}}
        fs._keep(snaps)
        self.assertEqual(sorted(snaps["binance_spot"]["q"]), ["X"])            # X kept: perp + spot on one venue
        self.assertEqual(snaps["bybit_spot"]["q"], {})
        idr = {"indodax": {"q": {"A": [1], "B": [1]}}, "binance": {"q": {"A": [1]}}}
        fs._keep(idr)                                                         # the IDR scanner's venues: unchanged rule
        self.assertEqual(sorted(idr["indodax"]["q"]), ["A"])


class Carry1Test(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def report_of(self, specs, hours=96):
        write_rounds(self.root, specs, hours)
        return fs.analyse(fs.round_files(self.root), basis_every=1)

    def test_out_of_sample_carry_on_one_venue(self):
        def bn(t):
            return {"X": row(0.0003, nxt(t), mark=100.05, index=99.9), "N": row(-0.0002, nxt(t)), "S": row(0.0004, nxt(t)),
                    "T": row(0.0005, nxt(t))}
        a = self.report_of({"binance": bn, "binance_spot": lambda t: {"X": srow(), "N": srow(), "T": srow(turn=5e5),
                                                                      "SP": srow()},
                            "bybit": lambda t: {"X": row(0.0001, nxt(t))}})
        c = {(p["base"], p["venue"]): p for p in a["carry1"]}
        x = c[("X", "binance")]
        self.assertEqual(x["status"], "ok")
        self.assertAlmostEqual(x["h1_bps_day"], 9.0, places=6)
        self.assertAlmostEqual(x["oos_bps_day"], 9.0, places=6)
        self.assertEqual(x["fee_rt"], 30.0)
        self.assertAlmostEqual(x["breakeven_days"], 30.0 / 9.0, places=9)
        self.assertEqual(x["positive_days"], 1.0)
        self.assertAlmostEqual(x["basis_p50"], 5.0, places=6)                  # perp mark vs spot mid, not the index
        self.assertAlmostEqual(x["entry_bps_p50"], (100.01 / 99.99 - 1) * 1e4, places=6)
        self.assertEqual(c[("N", "binance")]["status"], "negative")            # would need to short spot
        self.assertEqual(c[("T", "binance")]["status"], "liquidity")           # spot turnover below the floor
        self.assertNotIn(("S", "binance"), c)                                  # no spot market on that venue
        self.assertNotIn(("SP", "binance"), c)                                 # spot only, no perpetual
        self.assertNotIn(("X", "bybit"), c)
        self.assertEqual([p["base"] for p in a["carry1_ranked"]], ["X"])
        self.assertNotIn("binance_spot", a["venues"])                          # spot is not a funding venue
        self.assertEqual(len(a["pairs"]), 1)                                   # X binance/bybit only
        txt = fs.report(a)
        self.assertIn("## 4. Carry satu venue", txt)
        self.assertIn("| X | binance |", txt)
        self.assertIn("perlu short spot", txt)

    def test_before_spot_recording_the_index_stands_in_for_spot(self):
        a = self.report_of({"binance": lambda t: {"X": row(0.0003, nxt(t), mark=100.03, index=100.0)},
                            "binance_spot": lambda t: {"X": srow()} if t >= START + 90 * H else None})
        x = a["carry1"][0]
        self.assertEqual(x["status"], "ok")
        self.assertAlmostEqual(x["basis_p10"], 3.0, places=6)                  # index while spot was not recorded
        self.assertAlmostEqual(x["basis_p90"], 3.0, places=6)                  # spot mid 100.0 later: also 3.0

    def test_no_spot_data_at_all(self):
        a = self.report_of({"binance": const(0.0003), "bybit": const(0.0001)}, 48)
        self.assertEqual(a["carry1"], [])
        self.assertIn("belum ada data spot", fs.report(a))


class Forward1Test(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_fw(self, specs, hours=144.0, **kw):
        write_rounds(self.root, specs, hours)
        return fs.forward(fs.round_files(self.root), CUT1 * 10**6, mode="carry1", **kw)

    def test_rule_and_one_venue_per_coin(self):
        def bn(t):
            d = (t - START) // (24 * H)
            return {"X": row(0.0003, nxt(t)),                                          # 9 bps/day
                    "Y": row(0.0006, nxt(t), turn=5e6),                                # thin perp: out
                    "W": row(0.0006 if d == 0 else -0.0001, nxt(t)),                  # positive 1 day of 3: out
                    "Z": row(0.0006, nxt(t), mark=101.0 if (t // (5 * 60_000)) % 3 == 0 else 100.0),   # wide: out
                    "L": row(0.0009, nxt(t)),                                          # spot only after the cut: out
                    "Q": row(-0.0001 if t < CUT1 else 0.0030, nxt(t)),                # positive only after: never
                    "F": row(0.0020, nxt(t) + (4 * H if (t // (5 * 60_000)) % 2 else 0),   # two contracts, one name
                             8.0 if (t // (5 * 60_000)) % 2 else 4.0)}
        def bns(t):
            s = {k: srow() for k in "XYWZQF"}
            s["Y"] = srow()
            if t >= CUT1:
                s["L"] = srow()
            return s
        fw = self.run_fw({"binance": bn, "binance_spot": bns,
                          "bybit": lambda t: {"X": row(0.0004, nxt(t)), "V": row(0.0010, nxt(t))},
                          "bybit_spot": lambda t: {"X": srow(), "V": srow(turn=1e6)}})              # V thin spot: out
        self.assertEqual([(p["base"], p["short"], p["long"]) for p in fw["selected"]], [("X", "bybit", "bybit_spot")])
        self.assertAlmostEqual(fw["selected"][0]["spread_bps_day"], 12.0, places=6)
        self.assertEqual(fw["candidates"], 2)                                  # X on binance and on bybit
        self.assertEqual(fw["mode"], "carry1")
        self.assertEqual(fw["ambiguous"], 1)

    def test_mostly_positive_days_with_a_negative_mean_are_not_selected(self):
        tr = fs.Track()
        D = 24 * H
        tr.settles = [(START + d * D + 8 * H, 0.00001, 8.0) for d in range(5)] + [(START + 2 * D + 16 * H, -0.0010, 8.0)]
        bs = [(0.0, 1.0)] * 10
        turn = {("binance", "X"): 1e9, ("binance_spot", "X"): 1e9}
        self.assertEqual(fs._positive_days(tr, START, START + 5 * D), 0.8)
        self.assertIsNone(fs._select1("binance", "X", tr, turn, bs, START, START + 5 * D, dict(fs.FWD1_RULE)))

    def test_pnl_entry_exit_and_venue_fee(self):
        fw = self.run_fw({"binance": lambda t: {"X": row(0.0003, nxt(t), bid=100.00, ask=100.02)},
                          "binance_spot": lambda t: {"X": srow(99.99, 100.01)}}, capital=1000.0)
        p = fw["selected"][0]
        self.assertTrue(p["entered"])
        self.assertEqual(p["n_settles"], (8, 0))
        self.assertAlmostEqual(p["funding_bps"], 24.0, places=6)               # 8 x 3 bps, the spot leg pays nothing
        price = ((100.00 - 100.02) / 100.00 + (99.99 - 100.01) / 100.01) * 1e4   # sell perp bid, buy spot ask; reverse
        self.assertAlmostEqual(p["price_bps"], price, places=6)
        self.assertEqual(p["fee_bps"], 30.0)
        self.assertAlmostEqual(p["net_bps"], 24.0 + price - 30.0, places=6)
        self.assertAlmostEqual(fw["per_leg_usd"], 500.0, places=9)
        self.assertEqual(p["adv_long"], 0.0)

    def test_report_and_cli(self):
        write_rounds(self.root, {"binance": const(0.0003), "binance_spot": lambda t: {"X": srow()}}, 144)
        txt = fs.report_forward(fs.forward(fs.round_files(self.root), CUT1 * 10**6, mode="carry1"))
        for s in ("carry satu venue", "## 1. Pasangan terpilih", "| X | binance |", "## 3. Portofolio"):
            self.assertIn(s, txt)
        ok = subprocess.run([sys.executable, TOOL, "--report", self.root, "--forward-from", "2026-12-04T00:01Z",
                             "--carry1"], capture_output=True, text=True, timeout=120)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("carry satu venue", ok.stdout)
        bad = subprocess.run([sys.executable, TOOL, "--report", self.root, "--carry1"], capture_output=True, text=True,
                             timeout=60)
        self.assertEqual(bad.returncode, 2)


# ── forward test: a short leg at 1x is liquidated near +90 % (2026-12-18: FIGHT +121 %, RIVER +144 %, BTW +151 %) ─────
class LiquidationTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def spike(self, rate, t, lo=CUT + 24 * H, hi=CUT + 25 * H, peak=200.0):
        if lo <= t < hi:
            return row(rate, nxt(t), mark=peak, bid=peak - 0.01, ask=peak + 0.01)
        return row(rate, nxt(t))

    def test_both_scenarios_after_a_short_squeeze(self):
        write_rounds(self.root, {"binance": lambda t: {"X": self.spike(0.0003, t)},
                                 "bybit": lambda t: {"X": self.spike(0.0001, t)}}, 144)
        fw = fs.forward(fs.round_files(self.root), CUT * 10**6)
        p = fw["selected"][0]
        self.assertEqual(p["liq_ns"], (CUT + 24 * H) * 10**6)
        hold_long = (99.99 / 100.01 - 1) * 1e4                                # long kept to the end: price came back
        self.assertAlmostEqual(p["net_liq_hold"], (3 * 3 - 3 * 1) - 5 * 1 - 1e4 + hold_long - 22, places=6)
        close_long = (199.99 / 100.01 - 1) * 1e4                              # long closed at the liquidation round
        self.assertAlmostEqual(p["net_liq_close"], (3 * 3 - 3 * 1) - 1e4 + close_long - 22, places=6)
        self.assertEqual(fw["n_liq"], 1)
        self.assertAlmostEqual(fw["usd_liq_hold"], p["net_liq_hold"] / 1e4 * fw["per_leg_usd"], places=9)
        self.assertAlmostEqual(fw["usd_liq_close"], p["net_liq_close"] / 1e4 * fw["per_leg_usd"], places=9)
        txt = fs.report_forward(fw)
        self.assertIn("Skenario likuidasi", txt)
        self.assertIn("| X | binance / bybit | 2026-12-05", txt)

    def test_below_the_threshold_nothing_changes(self):
        write_rounds(self.root, {"binance": lambda t: {"X": self.spike(0.0003, t, peak=189.9)},
                                 "bybit": const(0.0001)}, 144)
        fw = fs.forward(fs.round_files(self.root), CUT * 10**6)
        p = fw["selected"][0]
        self.assertIsNone(p["liq_ns"])
        self.assertEqual(fw["n_liq"], 0)
        self.assertAlmostEqual(fw["usd_liq_hold"], fw["usd_total"], places=12)
        self.assertAlmostEqual(fw["usd_liq_close"], fw["usd_total"], places=12)

    def test_no_long_bid_at_liquidation_falls_back_to_holding(self):
        def by(t):
            r = self.spike(0.0001, t)
            if CUT + 24 * H <= t < CUT + 25 * H:
                r[fs.R_BID] = None
            return {"X": r}
        write_rounds(self.root, {"binance": lambda t: {"X": self.spike(0.0003, t)}, "bybit": by}, 144)
        fw = fs.forward(fs.round_files(self.root), CUT * 10**6)
        p = fw["selected"][0]
        self.assertIsNone(p["net_liq_close"])
        self.assertAlmostEqual(fw["usd_liq_close"], fw["usd_liq_hold"], places=12)
        self.assertNotIn("_liq", p)

    def test_carry_on_one_venue_uses_the_spot_bid_at_liquidation(self):
        def bns(t):
            return {"X": srow(199.99, 200.01)} if CUT1 + 24 * H <= t < CUT1 + 25 * H else {"X": srow()}
        write_rounds(self.root, {"binance": lambda t: {"X": self.spike(0.0003, t, CUT1 + 24 * H, CUT1 + 25 * H)},
                                 "binance_spot": bns}, 144)
        fw = fs.forward(fs.round_files(self.root), CUT1 * 10**6, mode="carry1")
        p = fw["selected"][0]
        self.assertEqual(p["liq_ns"], (CUT1 + 24 * H) * 10**6)
        self.assertAlmostEqual(p["net_liq_close"], 3 * 3 - 1e4 + (199.99 / 100.01 - 1) * 1e4 - 30, places=6)
        self.assertAlmostEqual(p["net_liq_hold"], 3 * 3 - 1e4 + (99.99 / 100.01 - 1) * 1e4 - 30, places=6)
