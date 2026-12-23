"""Unit tests for Calmwater's pure logic (no network)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bind
import bot


class TagTests(unittest.TestCase):
    def test_tag_format(self):
        self.assertEqual(bot.make_tag("0123abcd", 7), "mf1.0123abcd.7")

    def test_tag_rejects_placeholder(self):
        with self.assertRaises(ValueError):
            bot.make_tag("00000000", 1)

    def test_tag_rejects_bad_counter(self):
        with self.assertRaises(ValueError):
            bot.make_tag("0123abcd", 0)


class BindNonceTests(unittest.TestCase):
    def test_nonce_shape_and_determinism(self):
        nonce = bind.compute_bind_nonce(
            "predicted-stocks-week-01", "acct-1", "agt_example")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(nonce, bind.compute_bind_nonce(
            "predicted-stocks-week-01", "acct-1", "agt_example"))

    def test_nonce_depends_on_agent(self):
        a = bind.compute_bind_nonce("predicted-stocks-week-01", "x", "agt_a")
        b = bind.compute_bind_nonce("predicted-stocks-week-01", "x", "agt_b")
        self.assertNotEqual(a, b)


class TrendTests(unittest.TestCase):
    def test_short_history_is_downtrend(self):
        self.assertEqual(bot.trend_score([100.0] * 10), -1.0)
        self.assertEqual(bot.target_fraction(-1.0), 0.02)

    def test_steady_rise_is_risk_on(self):
        closes = [100.0 + i for i in range(30)]
        self.assertGreater(bot.trend_score(closes), 0.02)
        self.assertEqual(bot.target_fraction(bot.trend_score(closes)), 0.08)

    def test_steady_fall_shrinks_target(self):
        closes = [130.0 - i for i in range(30)]
        self.assertLess(bot.trend_score(closes), -0.02)

    def test_target_bands(self):
        self.assertEqual(bot.target_fraction(0.05), 0.08)
        self.assertEqual(bot.target_fraction(0.01), 0.05)
        self.assertEqual(bot.target_fraction(-0.01), 0.03)
        self.assertEqual(bot.target_fraction(-0.05), 0.02)


class VolatilityTests(unittest.TestCase):
    def test_flat_tape_has_no_volatility(self):
        self.assertEqual(bot.realized_volatility([100.0] * 30), 0.0)
        self.assertEqual(bot.volatility_dampener(0.0), 1.0)

    def test_jumpy_tape_is_dampened(self):
        closes = [100.0, 103.0] * 15
        vol = bot.realized_volatility(closes)
        self.assertGreater(vol, 0.015)
        self.assertEqual(bot.volatility_dampener(vol), 0.5)

    def test_dampener_bands(self):
        self.assertEqual(bot.volatility_dampener(0.005), 1.0)
        self.assertEqual(bot.volatility_dampener(0.012), 0.75)
        self.assertEqual(bot.volatility_dampener(0.03), 0.5)


class BasketTests(unittest.TestCase):
    def test_pick_most_underweight(self):
        held = {"SPY": 4000.0, "QQQ": 0.0, "AAPL": 0.0, "MSFT": 0.0}
        self.assertEqual(bot.pick_symbol(held, 5000.0), "QQQ")

    def test_pick_from_empty_is_spy(self):
        self.assertEqual(bot.pick_symbol({}, 5000.0), "SPY")

    def test_weights_sum_to_one(self):
        self.assertAlmostEqual(sum(bot.BASKET.values()), 1.0)


class SessionTests(unittest.TestCase):
    def test_five_sessions(self):
        self.assertEqual(len(bot.SESSIONS), 5)

    def test_early_close_on_24th(self):
        start, end = bot.SESSIONS[1]
        self.assertEqual(end, "2026-12-24T18:00:00Z")
        self.assertLess(bot.parse_ts(end) - bot.parse_ts(start), 4 * 3600)

    def test_session_lookup(self):
        inside = bot.parse_ts("2026-12-23T15:00:00Z")
        self.assertIsNotNone(bot.session_at(inside))
        outside = bot.parse_ts("2026-12-25T15:00:00Z")
        self.assertIsNone(bot.session_at(outside))
        self.assertEqual(
            bot.next_session_start(outside),
            bot.parse_ts("2026-12-28T14:30:00Z"))


if __name__ == "__main__":
    unittest.main()
