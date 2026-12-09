import datetime
import unittest
from unittest.mock import Mock, patch

import pandas as pd

import Index as scan


class RsiScanTests(unittest.TestCase):
    def setUp(self):
        self.client = scan.app.test_client()
        self.now = datetime.datetime.now(scan.IST)
        self.candles = [
            {"date": self.now.isoformat(), "close": 100.0}
            for _ in range(59)
        ] + [{"date": self.now.isoformat(), "close": 110.0}]
        self.daily = [
            {"date": (self.now - datetime.timedelta(days=1)).isoformat(), "close": 100.0},
            {"date": self.now.isoformat(), "close": 105.0},
        ]
        self.kite = Mock()
        self.kite.instruments.return_value = [{"instrument_token": 123}]
        self.kite.historical_data.side_effect = (
            lambda token, start, end, interval:
            self.candles if interval == "5minute" else self.daily
        )

    def run_scan(self, sequences):
        symbols = [f"STOCK{index}" for index in range(len(sequences))]
        token_file = Mock()
        token_file.read_text.return_value = "test-token"
        with (
            patch.object(scan, "TOKEN_FILE", token_file),
            patch.object(scan, "STOCKS_FILE", Mock()),
            patch.object(scan, "read_symbols", return_value=symbols),
            patch.object(scan, "KiteApp", return_value=self.kite),
            patch.object(scan, "calculate_ema_rsi", side_effect=sequences),
        ):
            response = self.client.post("/api/rsi-scan")
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def test_five_minute_history_and_strict_ma_bands(self):
        values = [7, 8, 9, 11, 12, 13, 87, 88, 89, 91, 92, 93]
        data = self.run_scan([pd.Series([value] * 60) for value in values])
        self.assertEqual([row["rsi_based_ma"] for row in data["rows"]], [9, 11, 89, 91])
        self.assertEqual([row["band"] for row in data["rows"]], ["low", "low", "high", "high"])
        self.assertEqual(data["totals"], {"low": 2, "high": 2})
        self.assertEqual(data["settings"]["candle_interval"], "5minute")
        self.assertEqual(data["settings"]["rsi_ma_bands"], {"low": [8, 12], "high": [88, 92]})
        self.assertEqual(data["errors"], [])
        for row in data["rows"]:
            self.assertEqual(row["current_price"], 110)
            self.assertEqual(row["previous_close"], 100)
            self.assertEqual(row["gap"], 10)
            self.assertEqual(row["gap_percent"], 10)
            self.assertEqual(len(row["history"]), 20)
        calls = self.kite.historical_data.call_args_list
        self.assertEqual(sum(call.args[3] == "5minute" for call in calls), len(values))
        self.assertEqual(sum(call.args[3] == "day" for call in calls), 4)
        for call in calls:
            self.assertEqual(call.args[2] - call.args[1], datetime.timedelta(days=60))

    def test_filter_uses_ma_even_when_current_rsi_is_not_extreme(self):
        data = self.run_scan([
            pd.Series([6.0] * 59 + [50.0]),
            pd.Series([94.0] * 59 + [50.0]),
        ])
        self.assertEqual([row["rsi"] for row in data["rows"]], [50, 50])
        self.assertEqual([row["rsi_based_ma"] for row in data["rows"]], [10, 90])
        self.assertEqual(data["totals"], {"low": 1, "high": 1})
        self.assertEqual(data["rows"][0]["history"][:2], [50, 6])

    def test_insufficient_ma_history_is_reported(self):
        data = self.run_scan([pd.Series([float("nan")] * 50 + [10.0] * 10)])
        self.assertEqual(data["rows"], [])
        self.assertEqual(data["totals"], {"low": 0, "high": 0})
        self.assertIn("not enough history to calculate RSI-based MA", data["errors"][0])

    def test_missing_previous_close_is_reported(self):
        self.daily = [self.daily[-1]]
        data = self.run_scan([pd.Series([10.0] * 60)])
        self.assertEqual(data["rows"], [])
        self.assertIn("no previous session close available", data["errors"][0])

    def test_missing_candles_are_reported(self):
        self.candles = []
        data = self.run_scan([pd.Series(dtype=float)])
        self.assertEqual(data["rows"], [])
        self.assertIn("no 5minute history returned", data["errors"][0])

    def test_zero_previous_close_has_no_gap_percent(self):
        self.daily[0]["close"] = 0
        data = self.run_scan([pd.Series([10.0] * 60)])
        self.assertIsNone(data["rows"][0]["gap_percent"])

    def test_page_has_two_tables_with_five_minute_labels(self):
        response = self.client.get("/rsi-scan")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertEqual(html.count('<table class="table'), 2)
        for band in ("low", "high"):
            self.assertIn(f'id="{band}ResultsBody"', html)
            self.assertIn(f'id="{band}Total"', html)
        self.assertIn("8 &lt; RSI-MA &lt; 12", html)
        self.assertIn("88 &lt; RSI-MA &lt; 92", html)
        self.assertIn("5-minute", html)
        self.assertNotIn("Past 20 Day", html)


if __name__ == "__main__":
    unittest.main()
