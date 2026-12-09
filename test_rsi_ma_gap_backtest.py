import unittest

import pandas as pd

from rsi_ma_gap_backtest import build_orders


class RsiMaGapBacktestTests(unittest.TestCase):
	def history(self, opens, closes, rsi_ma):
		return pd.DataFrame({
			"date": pd.date_range("2026-01-01", periods=len(opens), freq="D"),
			"open": opens, "close": closes, "rsi_ma": rsi_ma,
		})

	def test_entry_and_exit_fill_next_open_after_confirmed_gaps(self):
		history = self.history(
			[100, 101, 106, 120, 119],
			[100, 105, 110, 120, 115],
			[8, 11, 80, 91, 95],
		)
		orders, position = build_orders(history)
		self.assertEqual(orders["side"].tolist(), ["BUY", "SELL"])
		self.assertEqual(orders["date"].tolist(), [history.at[2, "date"], history.at[4, "date"]])
		self.assertEqual(orders["price"].tolist(), [106, 119])
		self.assertTrue(pd.isna(orders.at[0, "realized_pnl"]))
		self.assertEqual(orders.at[1, "realized_pnl"], 13)
		self.assertIsNone(position)

	def test_no_entry_when_next_open_is_not_gap_up(self):
		history = self.history([100, 101, 104], [100, 105, 103], [8, 11, 12])
		orders, position = build_orders(history)
		self.assertTrue(orders.empty)
		self.assertIsNone(position)


if __name__ == "__main__":
	unittest.main()