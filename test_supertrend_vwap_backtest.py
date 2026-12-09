import datetime as dt
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from supertrend_vwap_backtest import build_order_frame, build_signal_frame, main


class SupertrendVwapBacktestTests(unittest.TestCase):
	def candles(self, prices=(100, 102, 98), volumes=None, date="2026-10-01"):
		volumes = volumes or [100] * len(prices)
		return pd.DataFrame([
			{"date": timestamp, "open": price, "high": price, "low": price,
				"close": price, "volume": volume}
			for price, volume, start in zip(prices, volumes,
				pd.date_range(f"{date} 09:15", periods=len(prices), freq="5min"))
			for timestamp in pd.date_range(start, periods=5, freq="min")
		])

	def signals(self, timestamps, directions, prices=None):
		timestamps = pd.to_datetime(timestamps)
		return pd.DataFrame({
			"source_timestamp": timestamps, "first_minute": timestamps,
			"timestamp": timestamps + pd.Timedelta(minutes=5),
			"open": prices or [100] * len(timestamps), "signal": directions,
			"supertrend_direction": [{"LONG": 1, "SHORT": -1}.get(signal, 0)
				for signal in directions],
		})

	def test_weighted_vwap_bands_and_exact_supertrend_settings(self):
		date = dt.date(2026, 10, 1)
		with patch("supertrend_vwap_backtest.calculate_supertrend", return_value=(
			pd.Series([99, 99, 99]), pd.Series([0, 1, -1]),
		)) as indicator:
			result = build_signal_frame(self.candles(volumes=[100, 300, 100]), date, date)
		self.assertEqual(indicator.call_args.args[1:], (7, 3))
		self.assertEqual(result["vwap"].tolist(), [100, 101.5, 100.8])
		self.assertAlmostEqual(result["vwap_upper_band"].iloc[1], 101.5 + 2 * (0.75 ** 0.5))
		self.assertEqual(result["signal"].tolist(), ["NONE", "NONE", "SHORT"])
		self.assertEqual(result["supertrend_signal"].tolist(), [None, True, False])

	def test_current_close_strict_thresholds_independent_of_bands(self):
		date = dt.date(2026, 10, 1)
		prices = [100.2, 100.3, 100.4, 99.8, 99.7, 99.6]
		candles = self.candles(prices)
		candles["open"] = 100.0
		candles["high"] = 101.0
		candles["low"] = 199.0 - candles["close"]
		for multiplier in [0.1, 10]:
			with self.subTest(multiplier=multiplier), patch(
				"supertrend_vwap_backtest.calculate_supertrend", return_value=(
					pd.Series([100] * 6), pd.Series([1, 1, 1, -1, -1, -1]),
				),
			):
				result = build_signal_frame(candles, date, date, multiplier)
			self.assertEqual(result["vwap"].tolist(), [100] * 6)
			self.assertEqual(result["signal"].tolist(),
				["LONG", "NONE", "NONE", "NONE", "NONE", "SHORT"])

	def test_vwap_resets_daily_and_zero_volume_never_triggers(self):
		candles = pd.concat([self.candles(), self.candles([200, 202], date="2026-10-02")])
		result = build_signal_frame(candles, dt.date(2026, 10, 1), dt.date(2026, 10, 2))
		self.assertEqual(result["vwap"].iloc[3], 200)
		zero = build_signal_frame(self.candles([100] * 8, [0] * 8),
			dt.date(2026, 10, 1), dt.date(2026, 10, 1))
		self.assertTrue(zero["vwap"].isna().all())
		self.assertEqual(zero["signal"].unique().tolist(), ["NONE"])

	def test_atr_warmup_and_flat_price_signals(self):
		date = dt.date(2026, 10, 1)
		result = build_signal_frame(self.candles([100] * 8), date, date)
		self.assertEqual(result["signal"].tolist(), ["NONE"] * 8)
		self.assertEqual(result["supertrend_direction"].iloc[:7].tolist(), [0] * 6 + [-1])

	def test_completed_candles_and_no_future_dependency(self):
		date = dt.date(2026, 10, 1)
		candles = self.candles([100, 102, 98, 110, 115, 90, 80, 100, 120])
		full = build_signal_frame(candles, date, date)
		prefix = build_signal_frame(candles.iloc[:40], date, date)
		pd.testing.assert_frame_equal(full.iloc[:8].reset_index(drop=True), prefix)
		partial = build_signal_frame(candles.iloc[:43], date, date)
		self.assertFalse(partial["complete"].iloc[-1])
		self.assertEqual(partial["signal"].iloc[-1], "NONE")
		self.assertTrue(pd.isna(partial["supertrend"].iloc[-1]))

	def test_entries_reversals_repeat_suppression_and_daily_exit(self):
		times = [f"2026-10-01 {time}" for time in
			["09:15", "09:20", "09:25", "09:30", "09:35", "09:40", "15:10", "15:15"]]
		result = build_order_frame(self.signals(times,
			["LONG", "LONG", "SHORT", "SHORT", "LONG", "SHORT", "LONG", "NONE"],
			[100, 101, 102, 103, 104, 105, 110, 111]), "INFY")
		self.assertEqual(result["order_side"].tolist(), ["BUY", "SELL", "BUY", "SELL"])
		self.assertEqual(result["quantity"].tolist(), [1, 2, 2, 1])
		self.assertEqual(result["position_after"].tolist(), [1, -1, 1, 0])
		self.assertEqual(result["price"].tolist(), [101, 103, 105, 110])
		self.assertEqual(result["net_p&l"].dropna().tolist(), [2, -2, 5])
		self.assertEqual(result["reason"].tolist(), ["entry", "reversal", "reversal", "daily exit"])

	def test_supertrend_exits_without_vwap_entry_and_later_reenters(self):
		times = [f"2026-10-01 {time}" for time in
			["09:15", "09:20", "09:25", "09:30", "09:35", "09:40", "15:10"]]
		for initial, opposite, direction in [("LONG", "SHORT", 1), ("SHORT", "LONG", -1)]:
			with self.subTest(initial=initial):
				signals = self.signals(times,
					[initial, "NONE", "NONE", opposite, opposite, "NONE", "NONE"],
					[100, 101, 103, 104, 105, 110, 120])
				signals["supertrend_direction"] = [direction] + [-direction] * 6
				result = build_order_frame(signals)
				self.assertEqual(result["timestamp"].tolist(), list(pd.to_datetime(times)[[1, 2, 4, 6]]))
				self.assertEqual(result["quantity"].tolist(), [1] * 4)
				self.assertEqual(result["position_after"].tolist(), [direction, 0, -direction, 0])
				self.assertEqual(result["signal"].tolist(), [initial, "EXIT", opposite, "EXIT"])
				self.assertEqual(result["reason"].tolist(),
					["entry", "supertrend exit", "entry", "daily exit"])
				self.assertEqual(result["net_p&l"].dropna().tolist(), [2 * direction, -15 * direction])

	def test_no_supertrend_exit_without_completed_direction(self):
		times = [f"2026-10-01 {time}" for time in ["09:15", "09:20", "09:25", "15:10"]]
		signals = self.signals(times, ["LONG", "NONE", "NONE", "NONE"])
		signals["supertrend_direction"] = [1, float("nan"), 0, 0]
		result = build_order_frame(signals)
		self.assertEqual(result["reason"].tolist(), ["entry", "daily exit"])

	def test_no_stale_supertrend_exit_after_gap(self):
		times = [f"2026-10-01 {time}" for time in ["09:15", "09:20", "09:30", "15:10"]]
		signals = self.signals(times, ["LONG", "NONE", "NONE", "NONE"])
		signals["supertrend_direction"] = [1, -1, 0, 0]
		result = build_order_frame(signals)
		self.assertEqual(result["reason"].tolist(), ["entry", "daily exit"])

	def test_first_short_and_fresh_entry_next_day(self):
		times = [f"{day} {time}" for day in ["2026-10-01", "2026-10-02"]
			for time in ["09:15", "09:20", "15:10"]]
		result = build_order_frame(self.signals(times, ["SHORT", "NONE", "NONE"] * 2))
		self.assertEqual(result["order_side"].tolist(), ["SELL", "BUY", "SELL", "BUY"])
		self.assertEqual(result["quantity"].tolist(), [1] * 4)
		self.assertEqual(result["position_after"].tolist(), [-1, 0, -1, 0])

	def test_no_stale_signal_fills_or_entries_at_cutoff(self):
		times = [f"2026-10-01 {time}" for time in ["09:15", "09:25", "15:05", "15:10"]]
		self.assertTrue(build_order_frame(self.signals(times, ["LONG"] * 4)).empty)

	def test_missing_exit_data_is_an_error(self):
		times = [f"2026-10-01 {time}" for time in ["09:15", "09:20", "15:15"]]
		with self.assertRaisesRegex(ValueError, "Missing 15:10"):
			build_order_frame(self.signals(times, ["LONG", "NONE", "NONE"]))

	def test_partial_exit_bar_can_supply_known_open(self):
		times = [f"2026-10-01 {time}" for time in ["09:15", "09:20", "15:10"]]
		signals = self.signals(times, ["LONG", "NONE", "NONE"])
		self.assertEqual(build_order_frame(signals)["position_after"].tolist(), [1, 0])
		signals.loc[2, "first_minute"] += pd.Timedelta(minutes=1)
		with self.assertRaisesRegex(ValueError, "Missing 15:10 exit open"):
			build_order_frame(signals)

	def test_timezone_conversion(self):
		candles = self.candles()
		candles["date"] = candles["date"].dt.tz_localize("Asia/Kolkata").dt.tz_convert("UTC")
		result = build_signal_frame(candles, dt.date(2026, 10, 1), dt.date(2026, 10, 1))
		self.assertEqual(result["source_timestamp"].iloc[0].hour, 9)
		self.assertEqual(str(result["source_timestamp"].dt.tz), "Asia/Kolkata")

	def test_invalid_inputs(self):
		date = dt.date(2026, 10, 1)
		for multiplier in [0, -1, float("nan"), float("inf")]:
			with self.assertRaises(ValueError):
				build_signal_frame(self.candles(), date, date, multiplier)
		for column, value in [("volume", -1), ("close", float("nan")), ("high", 1)]:
			candles = self.candles()
			candles.loc[0, column] = value
			with self.assertRaises(ValueError):
				build_signal_frame(candles, date, date)

	def test_cli_history_and_offline_csv_exports(self):
		candles = self.candles([100 + index % 10 for index in range(75)])
		for offline in [False, True]:
			with self.subTest(offline=offline), tempfile.TemporaryDirectory() as directory:
				root = Path(directory)
				argv = ["supertrend_vwap_backtest.py", "--symbol", "INFY",
					"--from-date", "2026-10-01", "--to-date", "2026-10-01",
					"--output", str(root / "signals.csv"),
					"--orders-output", str(root / "orders.csv")]
				if offline:
					candles.to_csv(root / "candles.csv", index=False)
					argv.extend(["--candles-csv", str(root / "candles.csv")])
				with patch("sys.argv", argv), redirect_stdout(io.StringIO()) as output:
					with patch("supertrend_vwap_backtest.download_candles", return_value=candles) as download:
						main()
				if offline:
					download.assert_not_called()
				else:
					download.assert_called_once_with("INFY", dt.date(2026, 10, 1), dt.date(2026, 10, 1), False)
				orders = pd.read_csv(root / "orders.csv")
				self.assertEqual(len(pd.read_csv(root / "signals.csv")), 75)
				self.assertFalse(orders.empty)
				self.assertEqual(orders["quantity"].iloc[0], 1)
				self.assertTrue(orders["quantity"].isin([1, 2]).all())
				self.assertEqual(orders["position_after"].iloc[-1], 0)
				self.assertIn(orders["reason"].iloc[-1], ["daily exit", "supertrend exit"])
				self.assertTrue((pd.to_datetime(orders["timestamp"]).dt.time <= dt.time(15, 10)).all())
				self.assertIn("supertrend exit", orders["reason"].tolist())
				self.assertIn("Final open position: 0", output.getvalue())


if __name__ == "__main__":
	unittest.main()