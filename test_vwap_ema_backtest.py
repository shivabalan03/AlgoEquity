import datetime as dt
import unittest
from unittest.mock import patch

import pandas as pd

from vwap_ema_backtest import build_order_frame, build_signal_frame, calculate_supertrend


class SupertrendBacktestTests(unittest.TestCase):
	def candles(self, count=20):
		return pd.DataFrame({
			"date": pd.date_range("2026-10-01 09:15", periods=count, freq="min"),
			"open": 10.0, "high": 11.0, "low": 9.0, "close": 10.0, "volume": 100,
		})

	def test_wilder_atr_bands_and_both_reversals(self):
		bars = pd.DataFrame({
			"high": [11, 11, 18, 4], "low": [9, 9, 16, 2],
			"close": [10, 10, 17, 3],
		})
		trend, direction = calculate_supertrend(bars, 2, 3)
		self.assertTrue(pd.isna(trend.iloc[0]))
		self.assertEqual(direction.tolist(), [0, -1, 1, -1])
		self.assertEqual(trend.iloc[1:].tolist(), [16.0, 4.0, 33.0])

	def test_two_matching_bars_and_disagreement_reset(self):
		first = pd.Series([0, 1, 1, -1, -1, -1, 1, 1, 1])
		second = pd.Series([0, 1, 1, 1, -1, -1, -1, 1, 1])
		line = pd.Series(10.0, index=first.index)
		with patch("vwap_ema_backtest.calculate_supertrend", side_effect=[
			(line, first), (line, second),
		]) as indicator:
			signals = build_signal_frame(self.candles(9), dt.date(2026, 10, 1),
				dt.date(2026, 10, 1), timeframe=1)
		self.assertEqual([call.args[1:] for call in indicator.call_args_list],
			[(7, 3), (10, 3)])
		self.assertEqual(signals["signal"].tolist(),
			["NONE", "NONE", "LONG", "NONE", "NONE", "SHORT", "NONE", "NONE", "LONG"])

	def test_warmup_and_no_future_data_dependency(self):
		candles = self.candles()
		date = dt.date(2026, 10, 1)
		full = build_signal_frame(candles, date, date, timeframe=1)
		prefix = build_signal_frame(candles.iloc[:15], date, date, timeframe=1)
		self.assertEqual(full["signal"].iloc[:11].tolist(), ["NONE"] * 10 + ["SHORT"])
		pd.testing.assert_frame_equal(full.iloc[:15].reset_index(drop=True), prefix)

	def test_entry_once_reversals_and_next_bar_fills(self):
		timestamps = pd.date_range("2026-10-01 09:15", periods=9, freq="5min")
		signals = pd.DataFrame({
			"source_timestamp": timestamps,
			"timestamp": timestamps + pd.Timedelta(minutes=5),
			"open": [10, 11, 12, 13, 14, 15, 16, 17, 18],
			"signal": ["NONE", "LONG", "LONG", "NONE", "SHORT", "SHORT",
				"LONG", "LONG", "SHORT"],
		})
		orders = build_order_frame(signals, entry_from=dt.time(0, 0), exit_at=dt.time(23, 59))
		self.assertEqual(orders["quantity"].tolist(), [10, 20, 20])
		self.assertEqual(orders["order_side"].tolist(), ["BUY", "SELL", "BUY"])
		self.assertEqual(orders["position_before"].tolist(), [0, 10, -10])
		self.assertEqual(orders["position_after"].tolist(), [10, -10, 10])
		self.assertEqual(orders["price"].tolist(), [12.0, 15.0, 17.0])
		self.assertEqual(orders["timestamp"].tolist(), list(timestamps[[2, 5, 7]]))
		self.assertEqual(orders["reason"].tolist(), ["entry", "reversal", "reversal"])
		self.assertTrue(pd.isna(orders["net_p&l"].iloc[0]))
		self.assertEqual(orders["net_p&l"].iloc[1:].tolist(), [30.0, -20.0])

	def test_short_entry_and_fixed_quantity(self):
		date = dt.date(2026, 10, 1)
		signals = build_signal_frame(self.candles(), date, date, timeframe=1)
		orders = build_order_frame(signals, entry_from=dt.time(0, 0), exit_at=dt.time(23, 59))
		self.assertEqual(orders["quantity"].tolist(), [10])
		self.assertEqual(orders["position_after"].tolist(), [-10])
		self.assertEqual(orders["timestamp"].iloc[0], signals["source_timestamp"].iloc[11])
		with self.assertRaises(ValueError):
			build_order_frame(signals, quantity=1)

	def test_no_orders_without_warmup_or_next_bar(self):
		date = dt.date(2026, 10, 1)
		for count in (9, 11):
			signals = build_signal_frame(self.candles(count), date, date, timeframe=1)
			self.assertTrue(build_order_frame(
				signals, entry_from=dt.time(0, 0), exit_at=dt.time(23, 59)).empty)

	def test_daily_exit_and_entry_window(self):
		timestamps = pd.to_datetime([
			"2026-10-01 09:50", "2026-10-01 09:55", "2026-10-01 10:00",
			"2026-10-01 15:10", "2026-10-01 15:15", "2026-10-01 15:25",
			"2026-10-02 09:50", "2026-10-02 09:55", "2026-10-02 10:00",
			"2026-10-02 15:15",
		])
		signals = pd.DataFrame({
			"source_timestamp": timestamps,
			"timestamp": timestamps + pd.Timedelta(minutes=5),
			"open": [10, 11, 12, 20, 21, 22, 30, 31, 32, 40],
			"signal": ["NONE", "LONG", "NONE", "SHORT", "NONE", "LONG",
				"SHORT", "SHORT", "NONE", "NONE"],
		})
		orders = build_order_frame(signals)
		self.assertEqual(orders["timestamp"].tolist(), list(timestamps[[2, 4, 8, 9]]))
		self.assertEqual(orders["order_side"].tolist(), ["BUY", "SELL", "SELL", "BUY"])
		self.assertEqual(orders["quantity"].tolist(), [10, 10, 10, 10])
		self.assertEqual(orders["position_after"].tolist(), [10, 0, -10, 0])
		self.assertEqual(orders["price"].tolist(), [12.0, 21.0, 32.0, 40.0])
		self.assertEqual(orders["reason"].tolist(),
			["entry", "daily exit", "entry", "daily exit"])
		self.assertEqual(orders["net_p&l"].dropna().tolist(), [90.0, -80.0])


if __name__ == "__main__":
	unittest.main()