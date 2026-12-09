import datetime as dt
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from breakaway_gap_backtest import (
	add_indicators, find_signals, load_symbols, simulate_trades, summarize_by_symbol,
)


def frame(rows):
	"""rows: (open, high, low, close, ema, signal, gap_fill)."""
	start = dt.date(2026, 1, 1)
	return pd.DataFrame([
		{"date": start + dt.timedelta(days=i), "open": o, "high": h, "low": l,
		 "close": c, "ema": e, "signal": s, "gap_fill": g, "prev_rsi": 5.0}
		for i, (o, h, l, c, e, s, g) in enumerate(rows)
	])


QUIET = (100, 101, 99.5, 100, 105, "NONE", None)


class BreakawayGapTests(unittest.TestCase):
	def test_rsi_is_computed_on_ema_and_hits_extremes(self):
		rising = pd.DataFrame({"close": [float(v) for v in range(1, 41)]})
		falling = pd.DataFrame({"close": [float(v) for v in range(40, 0, -1)]})
		self.assertAlmostEqual(add_indicators(rising)["rsi"].iloc[-1], 100.0)
		self.assertAlmostEqual(add_indicators(falling)["rsi"].iloc[-1], 0.0)
		self.assertAlmostEqual(add_indicators(rising)["rsi_ma"].iloc[-1], 100.0)
		self.assertTrue(add_indicators(rising)["rsi"].iloc[:10].isna().all())
		smooth = add_indicators(rising)["rsi_ma"]
		self.assertTrue(smooth.iloc[:19].isna().all())
		self.assertTrue(pd.notna(smooth.iloc[19]))

	def test_rsi_smoothing_type_ema_and_sma(self):
		closes = [100 + (7 if i % 5 < 3 else -6) * ((i % 7) + 1) / 4 for i in range(80)]
		days = pd.DataFrame({"close": closes})
		ema_out = add_indicators(days, 21, 10, 10, "ema")
		sma_out = add_indicators(days, 21, 10, 10, "sma")
		rsi = ema_out["rsi"].dropna().tolist()
		alpha, value = 2 / 11, rsi[0]
		for item in rsi[1:]:
			value = alpha * item + (1 - alpha) * value
		self.assertAlmostEqual(ema_out["rsi_ma"].iloc[-1], value)
		self.assertAlmostEqual(sma_out["rsi_ma"].iloc[-1], sum(rsi[-10:]) / 10)
		self.assertNotAlmostEqual(ema_out["rsi_ma"].iloc[-1], sma_out["rsi_ma"].iloc[-1])
		pd.testing.assert_series_equal(ema_out["rsi"], sma_out["rsi"])

	def test_rsi_signal_line_choice(self):
		days = pd.DataFrame({
			"open": [10.0, 12.0], "high": [11.0, 13.0], "low": [9.0, 11.5],
			"close": [10.5, 12.5], "rsi": [5.0, 50.0], "rsi_ma": [30.0, 50.0],
		})
		self.assertEqual(find_signals(days)["signal"].tolist(), ["NONE", "LONG"])
		self.assertEqual(
			find_signals(days, rsi_signal="ma")["signal"].tolist(), ["NONE", "NONE"])

	def test_signals_use_previous_rsi_and_gap_basis(self):
		days = pd.DataFrame({
			"open": [10.0, 11.0, 20.0], "high": [11.0, 12.0, 21.0],
			"low": [9.0, 10.5, 19.0], "close": [10.5, 11.5, 20.5],
			"rsi": [5.0, 50.0, 95.0],
		})
		range_basis = find_signals(days, gap_basis="range")
		self.assertEqual(range_basis["signal"].tolist(), ["NONE", "NONE", "NONE"])
		close_basis = find_signals(days, gap_basis="close")
		self.assertEqual(close_basis["signal"].tolist(), ["NONE", "LONG", "NONE"])
		self.assertEqual(close_basis["gap_fill"].iloc[1], 10.5)
		short = pd.DataFrame({
			"open": [50.0, 45.0], "high": [51.0, 46.0], "low": [49.0, 44.0],
			"close": [50.0, 45.5], "rsi": [92.0, 50.0],
		})
		result = find_signals(short)
		self.assertEqual(result["signal"].tolist(), ["NONE", "SHORT"])
		self.assertEqual(result["gap_fill"].iloc[1], 49.0)

	def test_long_reversion_target_and_r_multiple(self):
		days = frame([QUIET, (100, 102, 99, 101, 105, "LONG", 98),
			(101, 107, 100, 106, 105, "NONE", None)])
		trades = simulate_trades(days, "X", quantity=10, exit_mode="reversion")
		self.assertEqual(trades["exit_reason"].tolist(), ["ema target"])
		self.assertEqual(trades["exit_price"].tolist(), [106.0])
		self.assertEqual(trades["r_multiple"].tolist(), [3.0])
		self.assertEqual(trades["net_p&l"].tolist(), [60.0])

	def test_stop_on_entry_day_and_gap_through_stop(self):
		same_day = frame([QUIET, (100, 102, 97, 101, 105, "LONG", 98)])
		trade = simulate_trades(same_day).iloc[0]
		self.assertEqual((trade["exit_reason"], trade["exit_price"], trade["r_multiple"]),
			("stop", 98.0, -1.0))
		gap_through = frame([QUIET, (100, 102, 99, 101, 105, "LONG", 98),
			(96, 97, 95, 96, 105, "NONE", None)])
		trade = simulate_trades(gap_through).iloc[0]
		self.assertEqual((trade["exit_reason"], trade["exit_price"], trade["r_multiple"]),
			("stop (gap through)", 96.0, -2.0))

	def test_cross_back_waits_until_price_is_beyond_ema(self):
		days = frame([QUIET, (100, 102, 99, 101, 105, "LONG", 98),
			(101, 107, 100, 106, 105, "NONE", None),
			(106, 106, 103, 104, 105, "NONE", None)])
		trade = simulate_trades(days, exit_mode="cross-back").iloc[0]
		self.assertEqual((trade["exit_reason"], trade["exit_price"], trade["r_multiple"]),
			("ema cross", 104.0, 2.0))
		self.assertEqual(trade["days_held"], 2)

	def test_short_trade_mirrors_long(self):
		days = frame([QUIET, (100, 101, 99, 99, 95, "SHORT", 102),
			(99, 99, 93, 94, 95, "NONE", None)])
		trade = simulate_trades(days, exit_mode="reversion").iloc[0]
		self.assertEqual((trade["side"], trade["exit_price"], trade["r_multiple"]),
			("SHORT", 94.0, 3.0))
		stopped = frame([QUIET, (100, 101, 99, 99, 95, "SHORT", 102),
			(100, 103, 99, 100, 95, "NONE", None)])
		trade = simulate_trades(stopped).iloc[0]
		self.assertEqual((trade["exit_reason"], trade["r_multiple"]), ("stop", -1.0))

	def test_one_trade_at_a_time_and_end_of_data_exit(self):
		days = frame([QUIET, (100, 102, 99, 101, 105, "LONG", 98),
			(101, 103, 99, 102, 105, "SHORT", 105),
			(102, 104, 100, 103, 105, "NONE", None)])
		trades = simulate_trades(days)
		self.assertEqual(len(trades), 1)
		self.assertEqual(trades["exit_reason"].tolist(), ["end of data"])
		self.assertEqual(trades["exit_price"].tolist(), [103.0])

	def test_start_date_skips_warmup_signals(self):
		days = frame([QUIET, (100, 102, 99, 101, 105, "LONG", 98), QUIET])
		self.assertTrue(simulate_trades(days, start_date=dt.date(2026, 1, 3)).empty)

	def test_load_symbols_plain_and_nse_csv_formats(self):
		with tempfile.TemporaryDirectory() as folder:
			plain = Path(folder, "plain.txt")
			plain.write_text("# watchlist\ninfy\n TCS \n\nINFY\n", encoding="utf-8")
			self.assertEqual(load_symbols(plain), ["INFY", "TCS"])
			nse = Path(folder, "nifty.csv")
			nse.write_text("Company Name,Industry,Symbol,Series\n"
				"Infosys Ltd.,IT,INFY,EQ\nTata Consultancy,IT,TCS,EQ\n", encoding="utf-8-sig")
			self.assertEqual(load_symbols(nse), ["INFY", "TCS"])
			empty = Path(folder, "empty.txt")
			empty.write_text("# nothing\n", encoding="utf-8")
			with self.assertRaises(ValueError):
				load_symbols(empty)

	def test_summary_by_symbol_sorted_by_average_r(self):
		trades = pd.DataFrame({
			"symbol": ["A", "A", "B"], "r_multiple": [2.0, -1.0, 5.0],
			"net_p&l": [20.0, -10.0, 50.0],
		})
		summary = summarize_by_symbol(trades, ["A", "B", "C"])
		self.assertEqual(summary["symbol"].tolist(), ["B", "A", "C"])
		self.assertEqual(summary["trades"].tolist(), [1, 2, 0])
		self.assertEqual(summary["win_rate_pct"].tolist(), [100.0, 50.0, 0.0])
		self.assertEqual(summary["avg_r"].tolist(), [5.0, 0.5, 0.0])


if __name__ == "__main__":
	unittest.main()
