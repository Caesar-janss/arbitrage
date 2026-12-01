"""
Tests for tools/maker_study.py (Stage 2 path 2): resting quotes on Bitget priced off Binance, hedged on Binance.

Clock: tpa.Rec times are OUR receive times in ms. Bitget books1 arrive with a 5 ms lag, which becomes the feed-lag floor,
so a trade received with lag 5 happened (in our clock) at its receive time, and one received with lag 25 happened 20 ms
before we saw it. Binance top 100.00 / 100.02, Bitget top 99.99 / 100.03 unless a test says otherwise.
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import maker_study as mk  # noqa: E402
import test_pair_analysis as tpa  # noqa: E402
from test_pair_analysis import bg, bn, server_ms  # noqa: E402

TOOL = os.path.join(os.path.dirname(__file__), "..", "maker_study.py")
BN0 = (100.00, 50, 100.02, 50)
BG0 = (99.99, 50, 100.03, 50)
FEES = 2 + 5                                                      # Bitget maker + Binance taker, bps


def bgtrades(sym: str, trades: list, action: str = "update") -> str:
    """Bitget USDT-FUTURES trade push carrying one or more trades: (taker side, price, size, venue ts ms)."""
    data = ",".join('{"ts":"%d","price":"%s","size":"%s","side":"%s","tradeId":"%d"}' % (ts, px, sz, side, i)
                    for i, (side, px, sz, ts) in enumerate(trades))
    return ('{"action":"%s","arg":{"instType":"USDT-FUTURES","channel":"trade","instId":"%s"},"data":[%s],"ts":1}'
            % (action, sym, data))


class Base(unittest.TestCase):
    def setUp(self):
        self.rec = tpa.Rec()

    def tearDown(self):
        self.rec.close()

    def std(self, bg_top=BG0, until=3000):
        self.rec.add("binance-0", 0, bn("BTCUSDT", *BN0))
        self.books(bg_top, 0, until)

    def books(self, top, start, until):
        t = start
        while t <= until:
            self.rec.add("bitget-0", t, bg("BTCUSDT", *top, ts=server_ms(t, 5)))
            t += 100

    def sweep(self, recv_ms, side, px, lag=5, size=100):
        self.rec.add("bitget-0", recv_ms, bgtrades("BTCUSDT", [(side, px, size, server_ms(recv_ms, lag))]))

    def run_(self, **kw):
        kw.setdefault("margins_bps", (5, 10, 15, 20, 30))
        kw.setdefault("latencies_ms", (1, 25))
        kw.setdefault("quote_usd", 500.0)
        kw.setdefault("max_inv_usd", 10_000.0)
        return mk.analyse(self.rec.write(), **kw)

    @staticmethod
    def fills(res, m, L):
        return res["sims"][(m, L)]["fills"]


class ParseTest(unittest.TestCase):
    def test_every_trade_of_a_message_is_read_and_history_snapshots_are_skipped(self):
        p = bgtrades("BTCUSDT", [("sell", 99.98, 1, 10), ("buy", 100.1, 2, 11)])
        self.assertEqual(mk.parse_bitget_trades(p), [("BTCUSDT", "sell", 99.98, 1.0, 10), ("BTCUSDT", "buy", 100.1, 2.0, 11)])
        self.assertEqual(mk.parse_bitget_trades(bgtrades("BTCUSDT", [("sell", 1, 1, 1)], action="snapshot")), [])
        self.assertEqual(mk.parse_bitget_trades(bgtrades("BTCUSDT", [("weird", 1, 1, 1)])), [])
        self.assertEqual(mk.parse_bitget_trades(bg("BTCUSDT", *BG0)), [])
        self.assertEqual(mk.parse_bitget_trades("not json"), [])


class FillTest(Base):
    def test_a_sweep_through_our_bid_fills_the_margins_it_crosses(self):
        self.std()
        self.sweep(1500, "sell", 99.80)
        res = self.run_()
        for L in (1, 25):
            self.assertEqual([m for m in (5, 10, 15, 20, 30) if self.fills(res, m, L)], [5, 10, 15], L)
        f = self.fills(res, 10, 1)[0]
        self.assertEqual(f["side"], "bid")
        self.assertAlmostEqual(f["price"], 99.9, places=9)
        self.assertAlmostEqual(f["hedge_px"], 100.00, places=9)
        self.assertAlmostEqual(f["pair_bps"], (100.00 / 99.9 - 1) * 1e4 - FEES, places=6)
        self.assertAlmostEqual(f["edge_bps"], (100.01 / 99.9 - 1) * 1e4, places=6)          # vs Binance mid
        self.assertLess(self.fills(res, 5, 1)[0]["pair_bps"], 0)              # margin below the fees loses anyway

    def test_a_stale_quote_is_picked_off_only_when_our_update_is_too_slow(self):
        self.std()
        self.rec.add("binance-0", 1000, bn("BTCUSDT", 99.50, 50, 99.52, 50))   # Binance drops 50 bps
        self.sweep(1030, "sell", 99.90, lag=25)                                # happened at 1010 in our clock
        res = self.run_()
        self.assertEqual(self.fills(res, 5, 1), [])                            # requoted by 1001
        f = self.fills(res, 5, 25)                                             # still the 100.00-based bid at 1010
        self.assertEqual(len(f), 1)
        self.assertAlmostEqual(f[0]["price"], 99.95, places=9)
        self.assertAlmostEqual(f[0]["hedge_px"], 99.50, places=9)
        self.assertAlmostEqual(f[0]["pair_bps"], (99.50 / 99.95 - 1) * 1e4 - FEES, places=6)
        self.assertLess(f[0]["edge_bps"], -40)                                 # adverse selection, measured
        self.assertEqual(self.fills(res, 10, 25), [])                          # 99.90: touched, not alone at the top

    def test_a_touch_fills_only_when_we_are_alone_at_the_best_price(self):
        self.std(bg_top=(99.85, 50, 100.03, 50))                               # our m=10 bid 99.90 is above theirs
        self.sweep(1500, "sell", 99.90)
        self.assertEqual(len(self.fills(self.run_(), 10, 1)), 1)

    def test_a_touch_at_a_shared_level_does_not_fill(self):
        self.std(bg_top=(99.90, 50, 100.03, 50))                               # same price as our bid: queue unknown
        self.sweep(1500, "sell", 99.90)
        self.assertEqual(self.fills(self.run_(), 10, 1), [])

    def test_ask_side_touch_rules_mirror_the_bid_side(self):
        ask10 = round(100.02 * 1.001, 6)                                        # our m=10 ask 100.12002
        self.std(bg_top=(99.99, 50, 100.20, 50))                               # alone below their 100.20
        self.sweep(1500, "buy", ask10)
        self.assertEqual(len(self.fills(self.run_(), 10, 1)), 1)
        self.tearDown()
        self.setUp()
        self.std(bg_top=(99.99, 50, ask10, 50))                                # shared level: queue unknown
        self.sweep(1500, "buy", ask10)
        self.assertEqual(self.fills(self.run_(), 10, 1), [])

    def test_a_post_only_quote_that_would_cross_is_not_resting(self):
        self.std(bg_top=(99.80, 50, 99.85, 50))                                # Bitget ask below our m=10 / m=15 bids
        self.sweep(1500, "sell", 99.70)
        res = self.run_()
        self.assertEqual([m for m in (5, 10, 15, 20, 30) if self.fills(res, m, 1)], [20])

    def test_an_ask_fill_is_hedged_by_buying_binance(self):
        self.std()
        self.sweep(1500, "buy", 100.30)
        f = self.fills(self.run_(), 10, 1)[0]
        self.assertEqual(f["side"], "ask")
        self.assertAlmostEqual(f["price"], 100.02 * 1.001, places=9)
        self.assertAlmostEqual(f["hedge_px"], 100.02, places=9)
        self.assertAlmostEqual(f["pair_bps"], (100.02 * 1.001 / 100.02 - 1) * 1e4 - FEES, places=6)

    def test_after_a_fill_that_side_is_away_until_the_new_order_is_live(self):
        self.std()
        for t in (1500, 1510, 1600):
            self.sweep(t, "sell", 99.80)
        res = self.run_()
        self.assertEqual(len(self.fills(res, 10, 25)), 2)                      # 1510 is before 1500 + 25
        self.assertEqual(len(self.fills(res, 10, 1)), 3)

    def test_the_ask_side_is_away_too_and_independently_of_the_bid(self):
        self.std()
        for t in (1500, 1510, 1600):
            self.sweep(t, "buy", 100.30)
        self.sweep(1505, "sell", 99.80)                                        # the bid is not blocked by an ask fill
        sides = [f["side"] for f in self.fills(self.run_(), 10, 25)]
        self.assertEqual(sorted(sides), ["ask", "ask", "bid"])

    def test_the_side_is_away_from_when_we_LEARN_of_the_fill_not_from_when_it_happened(self):
        self.std()
        self.sweep(1530, "sell", 99.80, lag=25)                                # happened at 1510, seen at 1530
        self.sweep(1520 + 20, "sell", 99.80, lag=5)                           # happened at 1540 < 1530 + 25
        self.assertEqual(len(self.fills(self.run_(), 10, 25)), 1)

    def test_the_hedge_leaves_when_we_learn_of_the_fill(self):
        self.std()
        self.sweep(1530, "sell", 99.80, lag=25)                                # happened 1510, seen 1530
        self.rec.add("binance-0", 1540, bn("BTCUSDT", 100.10, 50, 100.12, 50))
        self.rec.add("binance-0", 1600, bn("BTCUSDT", 100.50, 50, 100.52, 50))
        f = self.fills(self.run_(), 10, 25)[0]                                 # quote at 1510 - 25: the 100.00 one
        self.assertAlmostEqual(f["hedge_px"], 100.10, places=9)                # at 1530 + 25 = 1555, not 1535

    def test_a_post_only_ask_that_would_cross_is_not_resting(self):
        self.std(bg_top=(100.15, 50, 100.20, 50))                              # Bitget bid above our m=10 ask 100.12
        self.sweep(1500, "buy", 100.40)                                        # m=15 ask 100.170 > 100.15: resting
        res = self.run_()
        self.assertEqual([m for m in (5, 10, 15, 20, 30) if self.fills(res, m, 1)], [15, 20, 30])

    def test_the_inventory_cap_blocks_the_side_that_would_grow_it(self):
        self.std()
        self.sweep(1500, "sell", 99.80)
        self.sweep(1600, "sell", 99.80)                                        # would make the long $1,000 > $600
        self.sweep(1700, "buy", 100.30)                                        # reduces it: allowed
        res = self.run_(max_inv_usd=600.0)
        self.assertEqual([f["side"] for f in self.fills(res, 10, 1)], ["bid", "ask"])

    def test_the_hedge_uses_the_binance_top_in_force_when_it_arrives(self):
        self.std()
        self.sweep(1500, "sell", 99.80)
        self.rec.add("binance-0", 1510, bn("BTCUSDT", 100.10, 50, 100.12, 50))
        self.rec.add("binance-0", 1600, bn("BTCUSDT", 100.50, 50, 100.52, 50))
        res = self.run_()
        self.assertAlmostEqual(self.fills(res, 10, 1)[0]["hedge_px"], 100.00, places=9)     # at 1501
        self.assertAlmostEqual(self.fills(res, 10, 25)[0]["hedge_px"], 100.10, places=9)    # at 1525

    def test_a_thin_binance_top_is_counted(self):
        self.rec.add("binance-0", 0, bn("BTCUSDT", 100.00, 1, 100.02, 1))     # $100 at the top, quote $500
        self.books(BG0, 0, 3000)
        self.sweep(1500, "sell", 99.80)
        self.assertEqual(self.run_()["sims"][(10, 1)]["depth_short"], 1)

    def test_no_binance_quote_after_a_disconnect_until_new_data(self):
        self.std()
        self.rec.add("binance-0", 1200, tpa.meta("disconnect"))
        self.sweep(1500, "sell", 99.80)
        self.rec.add("binance-0", 2000, bn("BTCUSDT", *BN0))
        self.sweep(2500, "sell", 99.80)
        res = self.run_()
        for L in (1, 25):
            self.assertEqual([round(f["t_ns"] / 1e6 - tpa.BASE_NS / 1e6) for f in self.fills(res, 10, L)], [2500], L)

    def test_trades_before_the_bitget_clock_is_known_are_skipped_and_counted(self):
        self.rec.add("binance-0", 0, bn("BTCUSDT", *BN0))
        self.sweep(500, "sell", 99.80)                                         # no books1 yet: no lag floor
        self.books(BG0, 1000, 2000)
        res = self.run_()
        self.assertEqual(res["bg_trades_no_clock"], 1)
        self.assertEqual(self.fills(res, 10, 1), [])

    def test_the_second_trade_of_a_message_can_fill(self):
        self.std()
        self.rec.add("bitget-0", 1500, bgtrades("BTCUSDT", [("sell", 99.98, 1, server_ms(1500, 5)),
                                                            ("sell", 99.80, 1, server_ms(1500, 5))]))
        res = self.run_()
        self.assertEqual(len(self.fills(res, 10, 1)), 1)
        self.assertEqual((res["bg_trade_msgs"], res["bg_trades"], res["bg_multi_msgs"]), (1, 2, 1))


class PnlTest(Base):
    def test_cash_accounting_with_the_unwind_at_the_end(self):
        self.std()
        self.sweep(1500, "sell", 99.80)
        res = self.run_()
        q = 500.0 / 99.9
        cash = -q * 99.9 * 1.0002 + q * 100.00 * (1 - 0.0005)                 # maker buy Bitget, taker sell Binance
        cash += q * 99.99 * (1 - 0.0006) - q * 100.02 * (1 + 0.0005)          # unwind both legs as taker at the end
        s = res["sims"][(10, 1)]
        self.assertAlmostEqual(s["usd_total"], cash, places=9)
        self.assertAlmostEqual(s["fills"][0]["pair_usd"], q * 99.9 * s["fills"][0]["pair_bps"] / 1e4, places=9)
        self.assertAlmostEqual(s["max_inv_usd"], 500.0, places=6)
        self.assertEqual(res["sims"][(20, 1)]["usd_total"], 0.0)

    def test_fees_are_parameters(self):
        self.std()
        self.sweep(1500, "sell", 99.80)
        f = self.fills(self.run_(fee_maker_bg=0.0, fee_taker_bn=4.5), 10, 1)[0]
        self.assertAlmostEqual(f["pair_bps"], (100.00 / 99.9 - 1) * 1e4 - 4.5, places=6)


class ReportTest(Base):
    def test_report_sections(self):
        self.std()
        self.sweep(1500, "sell", 99.80)
        self.sweep(1700, "buy", 100.30)
        txt = mk.report(self.run_())
        for s in ("## 1. Data", "lebih dari satu trade", "## 2. Kisi margin × latensi", "| 10 | 25 |",
                  "## 3. Per koin", "## 4. Per hari", "## 5. Asumsi"):
            self.assertIn(s, txt)

    def test_report_without_fills(self):
        self.std()
        txt = mk.report(self.run_())
        self.assertIn("## 2. Kisi margin × latensi", txt)
        self.assertNotIn("Traceback", txt)

    def test_cli(self):
        self.std()
        self.sweep(1500, "sell", 99.80)
        root = self.rec.write()
        out = subprocess.run([sys.executable, TOOL, "--data", root, "--margins-bps", "10,20", "--latency-ms", "1,25",
                              "--quote-usd", "500"], capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("| 20 | 25 |", out.stdout)
        for bad in (["--margins-bps", "x"], ["--latency-ms", "0"], ["--quote-usd", "-1"]):
            r = subprocess.run([sys.executable, TOOL, "--data", root, *bad], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2, bad)


if __name__ == "__main__":
    unittest.main()
