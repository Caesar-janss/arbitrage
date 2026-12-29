"""Weekly BTC/ETH funding watch: when is carry worth a look again?"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import funding_watch as fw  # noqa: E402

H = 3_600_000
NOW = 1_800_000_000_000


def rows(rate, n=100, step=8):
    return [(NOW - (k * step + 1) * H, rate(k) if callable(rate) else rate) for k in range(n)]


class ParserTest(unittest.TestCase):
    def test_okx_uses_the_settled_rate(self):
        j = {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "fundingRate": "0.0009", "realizedRate": "0.0001",
                                    "fundingTime": "1799999000000"}]}
        self.assertEqual(fw.parse_okx(j), [(1799999000000, 0.0001)])
        with self.assertRaises(ValueError):
            fw.parse_okx({"code": "50011", "msg": "limit", "data": []})

    def test_bitget(self):
        j = {"code": "00000", "data": [{"symbol": "BTCUSDT", "fundingRate": "-0.0002", "fundingTime": "1799999000000"}]}
        self.assertEqual(fw.parse_bitget(j), [(1799999000000, -0.0002)])
        with self.assertRaises(ValueError):
            fw.parse_bitget({"code": "40034", "msg": "x"})


class SummaryTest(unittest.TestCase):
    def test_annualised_from_what_settled_in_30_days(self):
        s = fw.summary(rows(0.0001), NOW)
        self.assertAlmostEqual(s["ann"], 90 * 0.0001 / 30 * 365)          # 10.95 %/year, 8 h interval
        self.assertEqual(s["pos"], 1.0)
        self.assertAlmostEqual(fw.summary(rows(0.00005, 200, 4), NOW)["ann"], 180 * 0.00005 / 30 * 365)

    def test_rows_older_than_30_days_do_not_count(self):
        self.assertAlmostEqual(fw.summary(rows(lambda k: 0.0001 if k < 90 else 9.0), NOW)["ann"], 0.1095)

    def test_too_little_or_stale_history_is_refused(self):
        with self.assertRaises(ValueError):
            fw.summary(rows(0.0001, 60), NOW)
        with self.assertRaises(ValueError):
            fw.summary(rows(0.0001), NOW + 3 * 24 * H)

    def test_alert_needs_both_height_and_persistence(self):
        self.assertTrue(fw.worth({"ann": 0.20, "pos": 0.80}))
        self.assertFalse(fw.worth({"ann": 0.199, "pos": 1.0}))
        self.assertFalse(fw.worth({"ann": 0.90, "pos": 0.79}))


class ReportTest(unittest.TestCase):
    def run_main(self, get):
        d = tempfile.mkdtemp()
        env = {"GITHUB_STEP_SUMMARY": os.path.join(d, "s"), "GITHUB_OUTPUT": os.path.join(d, "o")}
        with mock.patch.dict(os.environ, env), mock.patch.object(fw, "_get", get), \
                mock.patch.object(fw.time, "time", lambda: NOW / 1000), mock.patch("builtins.print"):
            code = fw.main()
        return code, *(open(env[k]).read() for k in ("GITHUB_STEP_SUMMARY", "GITHUB_OUTPUT"))

    @staticmethod
    def api(rate, okx=True):
        def get(url):
            if "okx" in url:
                if not okx:
                    raise OSError("blocked")
                return {"code": "0", "data": [{"realizedRate": str(rate), "fundingTime": str(t)} for t, _ in rows(0)]}
            return {"code": "00000", "data": [{"fundingRate": str(rate), "fundingTime": str(t)} for t, _ in rows(0)]}
        return get

    def test_low_funding_no_alert(self):
        code, s, o = self.run_main(self.api(0.0001))
        self.assertEqual((code, o.strip()), (0, "alert=false"))
        self.assertIn("| BTC | okx | +11.0 % | +5.5 % | 100 % | tunggu |", s)

    def test_high_funding_alerts_even_if_one_source_is_down(self):
        code, s, o = self.run_main(self.api(0.0003, okx=False))
        self.assertEqual((code, o.strip()), (0, "alert=true"))
        self.assertIn("layak ditinjau", s)
        self.assertIn("okx: data tidak tersedia", s)

    def test_no_source_at_all_fails_loudly(self):
        def get(url):
            raise OSError("x")
        code, _, o = self.run_main(get)
        self.assertEqual((code, o.strip()), (2, "alert=false"))


if __name__ == "__main__":
    unittest.main()
