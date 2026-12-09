import datetime as dt
import unittest
from unittest.mock import Mock, patch

import pandas as pd

import Index
import VWAP_Scan as scan


def candle(date, high=101, low=99, close=100, volume=100):
    return {"date": date, "high": high, "low": low, "close": close, "volume": volume}


class VwapIndicatorTests(unittest.TestCase):
    def test_volume_weighted_hlc3_resets_each_ist_session_and_sorts(self):
        frame = pd.DataFrame([
            candle("2026-11-13T09:20:00+05:30", 120, 90, 120, 300),
            candle("2026-11-16T03:45:00+00:00", 210, 180, 210, 200),
            candle("2026-11-13T09:15:00+05:30"),
        ])
        result = scan.calculate_vwap(frame)
        self.assertEqual(result["vwap"].tolist(), [100, 107.5, 200])
        self.assertEqual(result["date"].iloc[-1].hour, 9)

    def test_zero_volume_is_undefined_until_volume_arrives(self):
        result = scan.calculate_vwap(pd.DataFrame([
            candle("2026-11-16T09:15:00+05:30", volume=0),
            candle("2026-11-16T09:20:00+05:30", volume=200),
        ]))
        self.assertTrue(pd.isna(result["vwap"].iloc[0]))
        self.assertEqual(result["vwap"].iloc[-1], 100)

    def test_invalid_data_is_rejected(self):
        for field, value in [
            ("volume", -1), ("volume", None), ("high", float("inf")),
            ("close", 0), ("close", 102), ("date", None),
        ]:
            with self.subTest(field=field, value=value):
                row = candle("2026-11-16T09:15:00+05:30")
                row[field] = value
                with self.assertRaises((ValueError, TypeError)):
                    scan.calculate_vwap(pd.DataFrame([row]))
        with self.assertRaisesRegex(ValueError, "missing columns"):
            scan.calculate_vwap(pd.DataFrame([{"close": 100}]))


class VwapScanTests(unittest.TestCase):
    def setUp(self):
        self.client = Index.app.test_client()
        self.kite = Mock()
        self.kite.instruments.return_value = [{"instrument_token": 123}]
        self.token_file = Mock()
        self.token_file.read_text.return_value = "test-token"
        self.symbols = ["NEAR"]
        self.candles = [candle("2026-11-13T09:15:00+05:30")]
        self.kite.historical_data.side_effect = lambda *args: self.candles

    def run_scan(self):
        with (
            patch.object(scan, "TOKEN_FILE", self.token_file),
            patch.object(scan, "STOCKS_FILE", Mock()),
            patch.object(scan, "read_symbols", return_value=self.symbols),
            patch.object(scan, "KiteApp", return_value=self.kite),
        ):
            return self.client.post("/api/vwap-scan")

    def test_all_stocks_inclusive_threshold_both_sides_and_nearest_first(self):
        prices = [100.5, 99.5, 100.501, 99.499, 100, 100.1]
        self.symbols = [f"STOCK{i}" for i in range(len(prices))]
        self.kite.historical_data.side_effect = [
            [candle("2026-11-13T09:15:00+05:30", 102, 198 - price, price)]
            for price in prices
        ]
        response = self.run_scan()
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual([row["symbol"] for row in data["rows"]],
                         ["STOCK4", "STOCK5", "STOCK0", "STOCK1"])
        self.assertEqual(data["total_scanned"], 6)
        self.assertEqual(data["total_matches"], 4)
        self.assertEqual(data["errors"], [])
        self.assertEqual(data["settings"]["candle_interval"], "5minute")
        self.assertEqual([row["distance_percent"] for row in data["rows"]][-2:], [0.5, -0.5])
        self.assertEqual(self.kite.historical_data.call_count, 6)
        self.assertEqual(self.kite.instruments.call_count, 6)
        for call in self.kite.historical_data.call_args_list:
            self.assertEqual(call.args[3], "5minute")
            self.assertEqual(call.args[1].time(), dt.time.min)

    def test_previous_session_is_used_and_timestamp_is_exposed(self):
        data = self.run_scan().get_json()
        self.assertEqual(data["rows"][0]["session_date"], "2026-11-13")
        self.assertIn("2026-11-13 09:15 AM IST", data["rows"][0]["candle_time"])
        self.assertEqual(data["rows"][0]["vwap"], 100)

    def test_latest_session_with_zero_volume_does_not_use_previous_vwap(self):
        self.candles.append(candle("2026-11-16T09:15:00+05:30", volume=0))
        data = self.run_scan().get_json()
        self.assertEqual(data["rows"], [])
        self.assertIn("no positive session volume", data["errors"][0])

    def test_failures_are_reported_and_do_not_stop_remaining_stocks(self):
        self.symbols = ["MISSING", "EMPTY", "FAILED", "OK"]
        self.kite.instruments.side_effect = [[], [{"instrument_token": 123}],
                                             [{"instrument_token": 123}],
                                             [{"instrument_token": 123}]]
        self.kite.historical_data.side_effect = [[], RuntimeError("API unavailable"), self.candles]
        data = self.run_scan().get_json()
        self.assertEqual([row["symbol"] for row in data["rows"]], ["OK"])
        self.assertEqual(len(data["errors"]), 3)
        self.assertIn("NSE instrument not found", data["errors"][0])
        self.assertIn("no 5minute history", data["errors"][1])
        self.assertIn("API unavailable", data["errors"][2])

    def test_missing_or_empty_inputs_return_errors_without_api_calls(self):
        self.token_file.exists.return_value = False
        response = self.run_scan()
        self.assertEqual(response.status_code, 400)
        self.token_file.exists.return_value = True
        self.token_file.read_text.return_value = ""
        self.assertEqual(self.run_scan().status_code, 400)
        self.token_file.read_text.return_value = "test-token"
        self.symbols = []
        self.assertEqual(self.run_scan().status_code, 400)
        self.kite.historical_data.assert_not_called()

    def test_dashboard_link_and_scan_page(self):
        self.assertIn('href="/vwap-scan"', self.client.get("/").get_data(as_text=True))
        response = self.client.get("/vwap-scan")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        for text in ["0.5%", "5-minute", "previous sessions", "Candle time (IST)",
                     "fetch('/api/vwap-scan'", "runScan();"]:
            self.assertIn(text, html)


if __name__ == "__main__":
    unittest.main()
