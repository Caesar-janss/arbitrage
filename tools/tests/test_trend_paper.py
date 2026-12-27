"""Trend BTC+ETH paper test: locked rule, no look-ahead, costs, data checks."""
import datetime as dt
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import trend_paper as tp  # noqa: E402

D0 = dt.date(2025, 1, 1)


def series(fn, n=400):
    return {D0 + dt.timedelta(days=i): fn(i) for i in range(n)}


def wavy(i, up=0.002):
    return 100 * math.exp(up * i + 0.02 * math.sin(i * 1.7))


class RuleTest(unittest.TestCase):
    def test_rule_is_locked(self):
        self.assertEqual((tp.LOOKBACKS, tp.TARGET_VOL, tp.VOL_DAYS, tp.COST), ((30, 60, 120), 0.40, 60, 0.0015))
        self.assertEqual(tp.UNSEEN_FROM, dt.date(2026, 5, 24))

    def test_signal_counts_the_lookbacks_that_are_up(self):
        up = [wavy(i) for i in range(200)]
        self.assertEqual(tp.signal(up), 1.0)
        self.assertEqual(tp.signal(up[::-1]), 0.0)
        p = [100.0] * 200
        p[-1 - 30], p[-1 - 60], p[-1 - 120] = 90.0, 110.0, 110.0
        self.assertAlmostEqual(tp.signal(p), 1 / 3)

    def test_size_shrinks_when_volatility_is_above_target(self):
        calm = [100 * (1.001 if i % 2 else 1.0) for i in range(200)]
        wild = [100 * (1.10 if i % 2 else 1.0) for i in range(200)]
        self.assertEqual(tp.size(calm), 1.0)
        rets = [wild[i] / wild[i - 1] - 1 for i in range(140, 200)]
        m = sum(rets) / 60
        vol = math.sqrt(sum((r - m) ** 2 for r in rets) / 59 * 365)
        self.assertAlmostEqual(tp.size(wild), 0.40 / vol)


class SimTest(unittest.TestCase):
    def test_monday_decision_is_filled_one_day_later(self):
        px = {"BTC": series(wavy), "ETH": series(wavy)}
        s = tp.simulate(px, D0 + dt.timedelta(days=200))
        first = next(r for r in s["days"] if r["held"]["BTC"] > 0)
        self.assertEqual(first["day"].weekday(), 2)              # decided Monday close, filled Tuesday close, earns Wed
        w = s["decisions"][0]["w"]["BTC"]
        d = first["day"]
        r = sum(w * (px[c][d] / px[c][d - dt.timedelta(days=1)] - 1) for c in px)
        self.assertAlmostEqual(first["trend"], r - 2 * w * tp.COST, places=12)

    def test_future_prices_do_not_change_past_results(self):
        px = {"BTC": series(wavy), "ETH": series(lambda i: wavy(i, 0.001))}
        a = tp.simulate(px, D0 + dt.timedelta(days=200))
        cut = D0 + dt.timedelta(days=299)
        self.assertEqual(cut.weekday(), 0)                       # a decision day: it may use this close, not the next
        q = {c: {d: (p if d <= cut else p * 3) for d, p in v.items()} for c, v in px.items()}
        b = tp.simulate(q, D0 + dt.timedelta(days=200))
        for k in ("days", "decisions"):
            self.assertEqual([r for r in a[k] if r["day"] <= cut], [r for r in b[k] if r["day"] <= cut])

    def test_falling_market_stays_in_cash(self):
        px = {c: series(lambda i: wavy(i, -0.004)) for c in ("BTC", "ETH")}
        s = tp.simulate(px, D0 + dt.timedelta(days=200))
        self.assertTrue(all(r["trend"] == 0 for r in s["days"]))
        self.assertLess(tp.stats([r["btc"] for r in s["days"]])["ret"], -0.3)

    def test_stats(self):
        s = tp.stats([0.10, -0.50, 0.20])
        self.assertAlmostEqual(s["ret"], 1.1 * .5 * 1.2 - 1)
        self.assertAlmostEqual(s["mdd"], -0.5)

    def test_verdict_uses_the_locked_limits(self):
        ok = {"ret": 0.0, "mdd": -0.10}
        self.assertTrue(tp.verdict(ok, {"ret": 0.09, "mdd": -.3})[0])
        self.assertFalse(tp.verdict(ok, {"ret": 0.11, "mdd": -.3})[0])          # > 10 points behind sized BTC
        self.assertFalse(tp.verdict({"ret": 0.5, "mdd": -0.31}, {"ret": 0, "mdd": 0})[0])


class DataTest(unittest.TestCase):
    def test_parsers_drop_the_unfinished_day(self):
        t = lambda d: int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp())
        today = dt.date(2026, 12, 24); y = today - dt.timedelta(days=1)
        cb = [[t(today), 1, 2, 1, 99.0, 5], [t(y), 1, 2, 1, 50.0, 5]]
        self.assertEqual(tp.parse_coinbase(cb, today), {y: 50.0})
        kr = {"error": [], "result": {"XXBTZUSD": [[t(y), "1", "2", "1", "51.5", "1", "9", 3],
                                                   [t(today), "1", "2", "1", "99", "1", "9", 3]], "last": 1}}
        self.assertEqual(tp.parse_kraken(kr, today), {y: 51.5})
        with self.assertRaises(ValueError):
            tp.parse_kraken({"error": ["EGeneral"]}, today)

    def test_a_missing_day_or_disagreeing_sources_stop_the_run(self):
        a = series(wavy, 50)
        tp.check(a, dict(a), "BTC")
        b = dict(a); del b[D0 + dt.timedelta(days=20)]
        with self.assertRaises(ValueError):
            tp.check(b, a, "BTC")
        c = dict(a); c[D0 + dt.timedelta(days=30)] *= 1.05
        with self.assertRaises(ValueError):
            tp.check(a, c, "BTC")

    def test_report(self):
        px = {c: {dt.date(2025, 9, 1) + dt.timedelta(days=i): wavy(i) for i in range(480)} for c in ("BTC", "ETH")}
        txt = tp.report(px, 1000.0)
        for s in ("Sinyal terakhir", "belum pernah dilihat", "BTC beli & tahan", "Bukan bukti profit"):
            self.assertIn(s, txt)


if __name__ == "__main__":
    unittest.main()
