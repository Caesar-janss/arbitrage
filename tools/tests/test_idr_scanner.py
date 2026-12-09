"""
Tests for tools/idr_scanner.py (Stage 2 path 3: a local IDR exchange vs Binance spot, converted through the local
USDT/IDR book). Indodax fields from the official public REST docs (github btcid/indodax-official-api-docs, read
2026-12-01); Binance spot bookTicker as in spread_scanner (VERIFIED). `--probe` on the VM is the ground truth.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import idr_scanner as ix  # noqa: E402
import md_recorder as md  # noqa: E402

TOOL = os.path.join(os.path.dirname(__file__), "..", "idr_scanner.py")
T0 = 1_764_547_200_000                                            # 2026-12-01 00:00Z, ms


class ParserTest(unittest.TestCase):
    def test_indodax_pairs_fees_and_status(self):
        pairs = [{"id": "btcidr", "symbol": "BTCIDR", "base_currency": "idr", "traded_currency": "btc",
                  "ticker_id": "btc_idr", "trade_fee_percent_taker": 0.3, "trade_fee_percent_maker": "0.1",
                  "is_maintenance": "0", "is_market_suspended": 0, "disable_deposit": "false"},
                 {"id": "ethidr", "ticker_id": "eth_idr", "traded_currency": "eth", "base_currency": "idr",
                  "is_maintenance": 1},
                 {"id": "solidr", "ticker_id": "sol_idr", "traded_currency": "sol", "base_currency": "idr",
                  "is_market_suspended": "1"},
                 {"id": "xrpidr", "ticker_id": "xrp_idr", "traded_currency": "xrp", "base_currency": "idr",
                  "disable_deposit": True},
                 {"id": "btcusdt", "ticker_id": "btc_usdt", "traded_currency": "btc", "base_currency": "usdt"}]
        m = ix.parse_indodax_pairs(pairs)
        self.assertEqual(m["BTC"], {"taker": 30.0, "maker": 10.0, "status": 0})
        self.assertEqual(m["ETH"]["status"] & ix.ST_MAINT, ix.ST_MAINT)
        self.assertEqual(m["SOL"]["status"] & ix.ST_SUSPENDED, ix.ST_SUSPENDED)
        self.assertEqual(m["XRP"]["status"] & ix.ST_NO_DEPOSIT, ix.ST_NO_DEPOSIT)
        self.assertNotIn("BTCUSDT", m)
        self.assertEqual(len(m), 4)                                            # usdt-quoted pair ignored

    def test_indodax_ticker_all_idr_pairs_with_fees_from_meta(self):
        j = {"tickers": {"btc_idr": {"high": "1", "low": "1", "vol_btc": "10", "vol_idr": "15000000000",
                                     "last": "1000000000", "buy": "999000000", "sell": "1001000000",
                                     "server_time": 1764547200},
                         "usdt_idr": {"vol_idr": "50000000000", "last": "16500", "buy": "16490", "sell": "16510"},
                         "doge_usdt": {"buy": "0.1", "sell": "0.11"},
                         "bad_idr": {"buy": "0", "sell": "5"}}}
        meta = {"BTC": {"taker": 30.0, "maker": 10.0, "status": 0}}
        q = ix.parse_indodax([j], meta)
        self.assertEqual(q["BTC"], [999000000.0, 1001000000.0, 15000000000.0, 30.0, 0, 1764547200.0])   # + server_time
        self.assertIsNone(q["USDT"][5])
        self.assertEqual(q["USDT"][:3], [16490.0, 16510.0, 50000000000.0])
        self.assertIsNone(q["USDT"][3])                                        # fee unknown: the report uses the default
        self.assertEqual(sorted(q), ["BTC", "USDT"])                           # not doge_usdt, not the zero bid

    def test_binance_spot_book_ticker_plus_the_usdt_anchor(self):
        j = [{"symbol": "BTCUSDT", "bidPrice": "60600", "bidQty": "1", "askPrice": "60601", "askQty": "2"},
             {"symbol": "ETHBTC", "bidPrice": "0.03", "bidQty": "1", "askPrice": "0.031", "askQty": "1"},
             {"symbol": "XUSDT", "bidPrice": "0", "bidQty": "0", "askPrice": "0", "askQty": "0"}]
        q = ix.parse_binance_spot([j], None)
        self.assertEqual(q["BTC"], [60600.0, 60601.0, 1.0, 2.0])
        self.assertEqual(q["USDT"], [1.0, 1.0, None, None])                     # so keep_shared keeps the local USDT book
        self.assertEqual(sorted(q), ["BTC", "USDT"])

    def test_error_shapes(self):
        self.assertEqual(ix.parse_indodax([{"error": "x"}], {}), {})
        self.assertEqual(ix.parse_binance_spot([{"code": -1}], None), {})                 # failure stays a failure
        self.assertEqual(ix.parse_indodax_pairs({"error": 1}), {})


# ── analysis on synthetic rounds ───────────────────────────────────────────────────────────────────────────────────
def idx_row(bid, ask, vol=1e10, fee=30.0, status=0, srv=None):
    r = [bid, ask, vol, fee, status]
    return r if srv is None else r + [srv]                                    # rows recorded before 2026-12-09 have 5


def bn_row(bid, ask):
    return [bid, ask, 10.0, 10.0]


def write(root, rounds):
    w = md.HourlyWriter(root, "rounds", flush_s=0)
    for t_ms, idx, bn in rounds:
        v = {"indodax": {"t0": t_ms * 10**6, "t1": t_ms * 10**6, "q": idx} if idx is not None else
             {"t0": t_ms * 10**6, "t1": t_ms * 10**6, "err": "down"},
             "binance": {"t0": t_ms * 10**6, "t1": t_ms * 10**6, "q": {**bn, "USDT": [1.0, 1.0, None, None]}}}
        w.write(t_ms * 10**6, json.dumps({"t": t_ms * 10**6, "v": v}))
    w.close()


USDT = idx_row(16490.0, 16510.0, fee=20.0)


def rounds(n, coin_idx, coin_bn, start=0, step_s=10, usdt=USDT):
    return [(T0 + (start + i) * step_s * 1000, {"X": coin_idx(i), "USDT": usdt(i) if callable(usdt) else usdt},
             {"X": coin_bn(i)}) for i in range(n)]


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run_(self, rs, **kw):
        write(self.root, rs)
        return ix.analyse(ix.round_files(self.root), **kw)

    @staticmethod
    def net_a(idx_ask, bn_bid, usdt_bid=16490.0, f_coin=30.0, f_bn=10.0, f_usdt=20.0):
        return ((bn_bid * usdt_bid) / idx_ask - 1) * 1e4 - f_coin - f_bn - f_usdt

    def test_three_leg_net_in_both_directions(self):
        a = self.run_(rounds(10, lambda i: idx_row(1_000_000.0, 1_001_000.0), lambda i: bn_row(61.0, 61.01)))
        c = a["coins"]["X"]
        exp_a = self.net_a(1_001_000.0, 61.0)                                  # buy Indodax, sell Binance, sell USDT local
        exp_b = (1_000_000.0 / (61.01 * 16510.0) - 1) * 1e4 - 30 - 10 - 20     # buy Binance, sell Indodax, buy USDT local
        self.assertAlmostEqual(c["A"]["net_p50"], exp_a, places=6)
        self.assertAlmostEqual(c["B"]["net_p50"], exp_b, places=6)

    def test_an_episode_needs_min_rounds_in_a_row_and_counts_duration(self):
        good, bad = idx_row(980_000.0, 980_500.0), idx_row(1_000_000.0, 1_001_000.0)   # good: ~2.6 % cheaper locally
        seq = [good, good, good, bad, good, bad, good, good, bad]             # runs of 3, 1 (too short) and exactly 2
        a = self.run_(rounds(len(seq), lambda i: seq[i], lambda i: bn_row(61.0, 61.01)), min_rounds=2)
        e = a["coins"]["X"]["A"]
        self.assertEqual(e["episodes"], 2)
        self.assertAlmostEqual(e["dur_s_p50"], 20.0, places=6)                 # rounds at 0, 10, 20 s
        self.assertGreater(e["net_max"], 0)

    def test_a_round_without_the_coin_breaks_the_episode(self):
        good = idx_row(980_000.0, 980_500.0)
        rs = rounds(4, lambda i: good, lambda i: bn_row(61.0, 61.01))
        rs[2] = (rs[2][0], {"USDT": USDT}, {})                                  # coin missing in round 3
        a = self.run_(rs, min_rounds=2)
        self.assertEqual(a["coins"]["X"]["A"]["episodes"], 1)                   # 2 rounds, then 1: not one run of 3
        self.assertAlmostEqual(a["coins"]["X"]["A"]["dur_s_p50"], 10.0, places=6)   # rounds 1-2, not 1-4
        self.assertEqual(a["coins"]["X"]["A"]["rounds"], 3)

    def test_thin_local_markets_are_not_ranked(self):
        a = self.run_(rounds(5, lambda i: idx_row(980_000.0, 980_500.0, vol=1e8), lambda i: bn_row(61.0, 61.01)),
                      min_vol_usd=50_000.0)                                    # 1e8 IDR / 16,500 = ~$6k a day
        self.assertEqual(a["ranked"], [])
        self.assertGreater(a["coins"]["X"]["A"]["pos_share"], 0)

    def test_fee_default_when_the_pair_has_none(self):
        usdt_nofee = [16490.0, 16510.0, 5e10, None, 0]
        a = self.run_(rounds(3, lambda i: idx_row(1_000_000.0, 1_001_000.0), lambda i: bn_row(61.0, 61.01),
                             usdt=usdt_nofee), idx_fee_bps=25.0)
        self.assertAlmostEqual(a["coins"]["X"]["A"]["net_p50"], self.net_a(1_001_000.0, 61.0, f_usdt=25.0), places=6)

    def test_suspended_or_no_deposit_pairs_are_not_counted(self):
        a = self.run_(rounds(5, lambda i: idx_row(900_000.0, 900_500.0, status=ix.ST_NO_DEPOSIT),
                             lambda i: bn_row(61.0, 61.01)))
        self.assertEqual(a["coins"]["X"]["blocked_rounds"], 5)
        self.assertEqual(a["coins"]["X"]["A"]["rounds"], 0)

    def test_a_different_token_behind_the_ticker_is_excluded(self):
        a = self.run_(rounds(5, lambda i: idx_row(10_000_000.0, 10_010_000.0), lambda i: bn_row(61.0, 61.01)))
        self.assertEqual(a["coins"]["X"]["identity_rounds"], 5)                # ~10x apart
        self.assertEqual(a["coins"]["X"]["A"]["rounds"], 0)

    def test_premium_and_direction_share(self):
        # local mid 1,000,500 / usdt mid 16,500 = 60.636; Binance mid 61.005 -> local is ~60 bps CHEAPER
        a = self.run_(rounds(4, lambda i: idx_row(1_000_000.0, 1_001_000.0), lambda i: bn_row(61.0, 61.01)))
        c = a["coins"]["X"]
        self.assertAlmostEqual(c["prem_p50"], ((1_000_500.0 / 16500.0) / 61.005 - 1) * 1e4, places=6)

    def test_rounds_without_the_local_usdt_book_are_skipped(self):
        rs = [(T0 + i * 10_000, {"X": idx_row(1_000_000.0, 1_001_000.0)}, {"X": bn_row(61.0, 61.01)}) for i in range(3)]
        a = self.run_(rs)
        self.assertEqual(a["no_usdt_rounds"], 3)

    def test_venue_errors_are_counted(self):
        rs = rounds(3, lambda i: idx_row(1_000_000.0, 1_001_000.0), lambda i: bn_row(61.0, 61.01))
        rs.append((T0 + 40_000, None, {"X": bn_row(61.0, 61.01)}))
        a = self.run_(rs)
        self.assertEqual(a["venues"]["indodax"]["err"], 1)
        self.assertEqual(a["venues"]["indodax"]["ok"], 3)

    def test_ranking_prefers_coins_with_net_positive_time(self):
        good, bad = idx_row(980_000.0, 980_500.0), idx_row(1_000_000.0, 1_001_000.0)

        def three(i):                                                       # Y always, Z half of the time, X never
            return {"X": bad, "Y": good, "Z": good if i % 2 == 0 else bad, "USDT": USDT}
        b = bn_row(61.0, 61.01)
        rs = [(T0 + i * 10_000, three(i), {"X": b, "Y": b, "Z": b}) for i in range(6)]
        a = self.run_(rs)
        self.assertEqual([r[:2] for r in a["ranked"]], [("Y", "A"), ("Z", "A")])


class ArtifactTest(unittest.TestCase):
    """Stale-quote check (first 128 h report): positive rounds came in direction B, many coins at once, up to 900 bps."""

    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def build(self):
        rs = []
        for i in range(6):
            t = T0 + i * 10_000
            ts = t / 1000
            drop = i == 2                                                       # Binance -100 bps, Indodax 30 s old
            idx = {f"C{k}": idx_row(1_010_000.0, 1_010_500.0, srv=ts - (30 if drop else 1)) for k in range(5)}
            idx["S1"] = idx_row(1_030_000.0 if i == 4 else 1_010_000.0, 1_030_500.0 if i == 4 else 1_010_500.0,
                                srv=ts - 1)
            idx["USDT"] = USDT
            bnq = {f"C{k}": bn_row(60.39, 60.40) if drop else bn_row(61.0, 61.01) for k in range(5)}
            bnq["S1"] = bn_row(61.0, 61.01)
            rs.append((t, idx, bnq))
        write(self.root, rs)
        return ix.analyse(ix.round_files(self.root))

    def test_simultaneous_positives_binance_move_and_quote_age(self):
        a = self.build()["artifact"]
        b = a["B"]
        self.assertEqual((b["pos"], b["clustered"], b["k_max"]), (6, 5, 5))     # exactly 5 at once after the drop, 1 alone
        self.assertAlmostEqual(b["mv_pos_p50"], abs(60.395 / 61.005 - 1) * 1e4, places=6)
        self.assertAlmostEqual(b["age_pos_p50"], 30.0, places=6)
        self.assertAlmostEqual(a["mv_all_p50"], 0.0, places=6)
        self.assertAlmostEqual(a["age_all_p50"], 1.0, places=6)
        self.assertEqual(a["A"]["pos"], 0)
        self.assertEqual(a["cluster_k"], 5)

    def test_report_section(self):
        txt = ix.report(self.build())
        self.assertIn("## 2b. Uji artefak", txt)
        self.assertIn("| beli Binance → jual Indodax | 6 | 5 (83 %)", txt)

    def test_a_usdt_idr_jump_shows_as_the_cause_of_simultaneous_positives(self):
        rs = []
        for i in range(6):
            u = idx_row(16_160.0, 16_180.0, fee=20.0) if i == 3 else USDT       # USDT/IDR mid -200 bps for one round
            idx = {f"C{k}": idx_row(1_010_000.0, 1_010_500.0) for k in range(5)}
            idx["USDT"] = u
            rs.append((T0 + i * 10_000, idx, {f"C{k}": bn_row(61.0, 61.01) for k in range(5)}))
        write(self.root, rs)
        a = ix.analyse(ix.round_files(self.root))["artifact"]
        self.assertEqual((a["B"]["pos"], a["B"]["clustered"]), (5, 5))
        self.assertAlmostEqual(a["B"]["umv_pos_p50"], abs(16_170 / 16_500 - 1) * 1e4, places=6)
        self.assertAlmostEqual(a["B"]["mv_pos_p50"], 0.0, places=9)           # Binance did not move
        self.assertAlmostEqual(a["umv_all_p50"], 0.0, places=9)
        self.assertIn("Gerak USDT/IDR p50 positif", ix.report(ix.analyse(ix.round_files(self.root))))

    def test_no_usdt_move_across_a_round_without_the_usdt_book(self):
        rs = []
        for i in range(5):
            u = None if i == 2 else (idx_row(16_160.0, 16_180.0, fee=20.0) if i == 3 else USDT)
            idx = {"X": idx_row(1_010_000.0, 1_010_500.0)}
            if u:
                idx["USDT"] = u
            rs.append((T0 + i * 10_000, idx, {"X": bn_row(61.0, 61.01)}))
        write(self.root, rs)
        b = ix.analyse(ix.round_files(self.root))["artifact"]["B"]
        self.assertEqual(b["pos"], 1)
        self.assertIsNone(b["umv_pos_p50"])                                    # previous USDT/IDR book is 2 rounds old

    def test_no_binance_move_across_a_round_the_coin_was_missing(self):
        rs = []
        for i in range(5):
            idx = {"USDT": USDT} if i == 2 else {"X": idx_row(1_030_000.0 if i == 3 else 1_010_000.0,
                                                              1_030_500.0 if i == 3 else 1_010_500.0), "USDT": USDT}
            rs.append((T0 + i * 10_000, idx, {"X": bn_row(60.39, 60.40) if i == 3 else bn_row(61.0, 61.01)}))
        write(self.root, rs)
        b = ix.analyse(ix.round_files(self.root))["artifact"]["B"]
        self.assertEqual(b["pos"], 1)                                          # round 3, right after the gap
        self.assertIsNone(b["mv_pos_p50"])                                     # its previous Binance mid is 2 rounds old

    def test_old_rows_without_server_time(self):
        write(self.root, rounds(5, lambda i: idx_row(980_000.0, 980_500.0), lambda i: bn_row(61.0, 61.01)))
        a = ix.analyse(ix.round_files(self.root))["artifact"]
        self.assertIsNone(a["age_all_p50"])
        self.assertIsNone(a["A"]["age_pos_p50"])
        self.assertGreater(a["A"]["pos"], 0)
        self.assertEqual(a["A"]["clustered"], 0)                               # one coin: never 5 at once


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_report_and_cli(self):
        write(self.root, rounds(30, lambda i: idx_row(980_000.0, 980_500.0), lambda i: bn_row(61.0, 61.01)))
        txt = ix.report(ix.analyse(ix.round_files(self.root)))
        for s in ("## 1. Data", "## 2. Peringkat", "| X | beli Indodax → jual Binance |", "## 3. Premi"):
            self.assertIn(s, txt)
        out = subprocess.run([sys.executable, TOOL, "--report", self.root], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("## 2. Peringkat", out.stdout)

    def test_empty_and_bad_arguments(self):
        out = subprocess.run([sys.executable, TOOL, "--report", self.root], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("tidak ada data", out.stdout)
        for args in (["--interval", "2"], ["--report", self.root, "--last-hours", "-1"]):
            r = subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, args)


if __name__ == "__main__":
    unittest.main()
