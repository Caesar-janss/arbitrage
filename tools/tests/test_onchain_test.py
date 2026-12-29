"""Active-address growth + trend: locked rule, judged once on days after 2026-05-23."""
import datetime as dt
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import onchain_test as oc  # noqa: E402
import trend_paper as tp  # noqa: E402

D0 = dt.date(2025, 6, 2)                                                     # a Monday
DAY = dt.timedelta(days=1)


def px(up, n=420, k=1.7):
    return {D0 + DAY * i: 100 * math.exp(up * i + 0.02 * math.sin(i * k)) for i in range(n)}


def adr(g, n=420):
    return {D0 + DAY * i: 1000 * math.exp(g * i) for i in range(n)}


def world(growth, up=0.002):
    return {c: {"px": px(up), "adr": adr(g)} for c, g in growth.items()}


class RuleTest(unittest.TestCase):
    def test_rule_is_locked(self):
        self.assertEqual((oc.FAST, oc.SLOW, oc.TOP, oc.MAX_DD), (30, 180, 0.25, -0.30))
        self.assertEqual(len(oc.COINS), 22)
        self.assertEqual(oc.START, dt.date(2026, 5, 24))

    def test_growth(self):
        d = D0 + DAY * 300
        a = {D0 + DAY * i: (200.0 if i > 270 else 100.0) for i in range(301)}
        self.assertAlmostEqual(oc.growth(a, d), 200 / ((30 * 200 + 150 * 100) / 180) - 1)
        for k in range(7):
            del a[d - DAY * k]
        self.assertIsNone(oc.growth(a, d))                                    # 23 of 30 days: too few

    def test_picks_the_fastest_quarter_sized_by_trend(self):
        w = world({"a": .001, "b": .002, "c": .003, "d": .004, "e": 0, "f": 0, "g": 0, "h": -.001})
        d = D0 + DAY * 301
        got = oc.weights(w, d)
        self.assertEqual(sorted(got), ["c", "d"])
        hist = [w["d"]["px"][d - DAY * k] for k in range(tp.WARMUP - 1, -1, -1)]
        self.assertAlmostEqual(got["d"], 0.5 * tp.signal(hist) * tp.size(hist))
        down = world({"a": .001, "b": .002, "c": .003, "d": .004}, up=-.004)
        self.assertEqual(oc.weights(down, d), {"d": 0.0})

    def test_a_coin_without_recent_prices_is_not_eligible(self):
        w = world({"a": .001, "b": .002, "c": .003, "d": .004})
        d = D0 + DAY * 301
        del w["d"]["px"][d - DAY * 5]
        self.assertEqual(sorted(oc.weights(w, d)), ["c"])


class SimTest(unittest.TestCase):
    W = {"a": .001, "b": .002, "c": .003, "d": .004}

    def test_decided_monday_earns_from_wednesday_with_cost(self):
        w = world(self.W)
        r = oc.simulate(w, D0 + DAY * 294, D0 + DAY * 320)["days"]
        self.assertEqual((D0 + DAY * 294).weekday(), 0)
        self.assertEqual([x["ret"] for x in r[:2]], [0.0, 0.0])
        d = r[2]["day"]
        x = oc.weights(w, D0 + DAY * 294)["d"]
        self.assertAlmostEqual(r[2]["ret"], x * (w["d"]["px"][d] / w["d"]["px"][d - DAY] - 1) - x * tp.COST)

    def test_no_look_ahead(self):
        w = world(self.W)
        cut = D0 + DAY * 301
        q = {c: {k: {d: (v if d <= cut else v * (9 if c == "a" else 1)) for d, v in s.items()} for k, s in x.items()}
             for c, x in w.items()}
        a, b = (oc.simulate(z, D0 + DAY * 294, D0 + DAY * 330) for z in (w, q))
        for k in ("days", "decisions"):
            self.assertEqual([x for x in a[k] if x["day"] <= cut], [x for x in b[k] if x["day"] <= cut])

    def test_verdict(self):
        self.assertTrue(oc.verdict({"ret": .02, "mdd": -.1}, {"ret": .01, "mdd": 0})[0])
        self.assertFalse(oc.verdict({"ret": .01, "mdd": -.1}, {"ret": .01, "mdd": 0})[0])
        self.assertFalse(oc.verdict({"ret": .5, "mdd": -.31}, {"ret": .01, "mdd": 0})[0])


class DataTest(unittest.TestCase):
    def test_parse(self):
        t = "T00:00:00.000000000Z"
        j = {"data": [{"asset": "btc", "time": "2026-12-01" + t, "PriceUSD": "5e4", "AdrActCnt": "700000"},
                      {"asset": "btc", "time": "2026-12-02" + t, "PriceUSD": "51000", "AdrActCnt": None},
                      {"asset": "btc", "time": "2026-12-03" + t}]}
        got = oc.parse(j)
        self.assertEqual(got["px"], {dt.date(2026, 12, 1): 5e4, dt.date(2026, 12, 2): 51000.0})
        self.assertEqual(got["adr"], {dt.date(2026, 12, 1): 7e5})
        with self.assertRaises(ValueError):
            oc.parse({"error": {"message": "x"}})

    def test_report_names_missing_coins_and_needs_enough_of_them(self):
        n, base = 480, dt.date(2025, 9, 1)
        mk = lambda g: {"px": {base + DAY * i: v for i, v in enumerate(px(.002, n).values())},
                        "adr": {base + DAY * i: v for i, v in enumerate(adr(g, n).values())}}
        w = {c: mk(i * 1e-4) for i, c in enumerate(oc.COINS) if c != "zec"}
        txt = oc.report(w)
        for s in ("Tanpa data: zec", "Trend BTC+ETH", "Semua koin rata", "Aturan dikunci"):
            self.assertIn(s, txt)
        with self.assertRaises(ValueError):
            oc.report({c: w[c] for c in list(w)[:11]})


if __name__ == "__main__":
    unittest.main()
