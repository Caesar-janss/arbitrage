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
        # UNVERIFIED shape (OKX docs page too large to read 2026-12-01): `--probe` on the VM confirms or refutes it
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
