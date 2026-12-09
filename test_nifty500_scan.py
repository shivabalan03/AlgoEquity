import datetime as dt
import unittest
from unittest.mock import Mock, patch

import Index
import Nifty500 as live
import Nifty500Scan as scan


class Nifty500LiveTests(unittest.TestCase):
    @staticmethod
    def quote(symbol, change, price="100"):
        return {
            "symbol": symbol, "pChange": str(change), "lastPrice": price,
            "lastUpdatedTime": "08-Dec-2026 10:00:00",
        }

    def test_numeric_ranking_positive_only_ties_and_ten_limit(self):
        quotes = [self.quote(f"STOCK{i:02}", i) for i in range(-2, 13)]
        quotes.append(self.quote("AAA", 12))
        rows = live.top_gainers(quotes)
        self.assertEqual(len(rows), 10)
        self.assertEqual([row["symbol"] for row in rows[:4]],
                         ["AAA", "STOCK12", "STOCK11", "STOCK10"])
        self.assertEqual(rows[0]["change_percent"], 12.0)
        self.assertEqual(rows[0]["last_price"], 100.0)
        self.assertTrue(all(row["change_percent"] > 0 for row in rows))
        self.assertEqual(live.top_gainers([self.quote("LOSS", -1)]), [])
        self.assertEqual(live.top_gainers([]), [])

    def test_rejects_malformed_or_nonfinite_quotes(self):
        for payload in [
            {}, [None], [self.quote("", 1)], [self.quote("BAD", "NaN")],
            [self.quote("BAD", "inf")], [self.quote("BAD", 1, "0")],
            [self.quote("BAD", 1, "invalid")], [{"symbol": "MISSING"}],
            [self.quote("DUP", 1), self.quote("DUP", 2)],
        ]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                live.top_gainers(payload)

    def test_losers_rank_most_negative_first_with_ties_and_ten_limit(self):
        quotes = [self.quote(f"STOCK{i:02}", -i) for i in range(13)]
        quotes.extend([self.quote("AAA", -12), self.quote("GAIN", 3)])
        gainers, losers = live.rank_stocks(quotes)
        self.assertEqual([row["symbol"] for row in gainers], ["GAIN"])
        self.assertEqual(len(losers), 10)
        self.assertEqual([row["symbol"] for row in losers[:4]],
                         ["AAA", "STOCK12", "STOCK11", "STOCK10"])
        self.assertTrue(all(row["change_percent"] < 0 for row in losers))
        self.assertEqual(live.rank_stocks([self.quote("FLAT", 0)])[1], [])

    def test_live_menu_page_and_api_contract(self):
        client = Index.app.test_client()
        self.assertIn('href="/nifty500">Nifty 500</a>', client.get("/").get_data(as_text=True))
        page = client.get("/nifty500")
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="bumpChart"', page.get_data(as_text=True))
        self.assertIn('id="loserBumpChart"', page.get_data(as_text=True))
        self.assertNotIn("Latest top 10</h2>", page.get_data(as_text=True))
        with client.get("/static/nifty500.js") as script:
            self.assertEqual(script.status_code, 200)
        with patch.object(live.requests, "Session") as factory:
            session = factory.return_value.__enter__.return_value
            session.get.return_value.json.return_value = [
                self.quote("GAIN", 10), self.quote("LOSS", -5),
            ]
            response = client.get("/api/nifty500")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        data = response.get_json()
        self.assertEqual(data["rows"], [{
            "symbol": "GAIN", "change_percent": 10.0, "last_price": 100.0,
            "updated_at": "08-Dec-2026 10:00:00",
        }])
        self.assertEqual(data["losers"], [{
            "symbol": "LOSS", "change_percent": -5.0, "last_price": 100.0,
            "updated_at": "08-Dec-2026 10:00:00",
        }])
        self.assertEqual(dt.datetime.fromisoformat(data["fetched_at"]).utcoffset(),
                         dt.timedelta(hours=5, minutes=30))
        session.get.assert_called_once_with(
            live.NSE_URL,
            params={"type": "Broad Market Indices", "indices": "NIFTY 500"},
            timeout=20,
        )
        session.get.return_value.raise_for_status.assert_called_once()

    def test_upstream_errors_are_explicit_and_never_success_shaped(self):
        for failure in [
            live.requests.Timeout(), live.requests.HTTPError(),
            ValueError("Invalid JSON"),
        ]:
            with self.subTest(failure=failure), patch.object(live.requests, "Session") as factory:
                session = factory.return_value.__enter__.return_value
                session.get.side_effect = failure
                response = Index.app.test_client().get("/api/nifty500")
            self.assertEqual(response.status_code, 502)
            self.assertIn("error", response.get_json())
            self.assertNotIn("rows", response.get_json())
        with patch.object(live.requests, "Session") as factory:
            factory.return_value.__enter__.return_value.get.return_value.json.return_value = {}
            self.assertEqual(Index.app.test_client().get("/api/nifty500").status_code, 502)


class Nifty500ScanTests(unittest.TestCase):
    def test_ranks_ten_each_using_previous_session_and_sorted_intraday_candles(self):
        now = dt.datetime(2026, 11, 23, 10, tzinfo=scan.IST)  # Monday
        prices = {f"STOCK{i}": 100 + i for i in range(-12, 13)}
        prices["NO_DAILY_OPEN"] = 150
        symbols = [*prices, "STALE", "UNKNOWN"]
        kite = Mock()
        kite.instruments.side_effect = lambda _, symbol: (
            [] if symbol == "UNKNOWN" else [{"instrument_token": symbols.index(symbol)}]
        )

        def historical_data(token, start, end, interval):
            self.assertEqual(end, now.replace(tzinfo=None))
            if interval == "day":
                previous = [
                    {"date": "2026-11-20 00:00:00", "close": 100},
                    {"date": "2026-11-19 00:00:00", "close": 50},
                ]
                if symbols[token] == "NO_DAILY_OPEN":
                    return previous
                return [{"date": "2026-11-23 00:00:00", "open": 92, "close": 200}, *previous]
            self.assertEqual(interval, "5minute")
            self.assertEqual(start, dt.datetime(2026, 11, 23))
            if symbols[token] == "STALE":
                return [{"date": "2026-11-20 15:25:00", "open": 200, "close": 200}]
            return [
                {"date": "2026-11-23T03:50:00+00:00", "open": 96, "close": prices[symbols[token]]},
                {"date": "2026-11-23T09:15:00+05:30", "open": 95, "close": 96},
            ]

        kite.historical_data.side_effect = historical_data
        with patch.object(scan.time, "sleep"):
            gainers, losers, skipped = scan.scan_stocks(symbols, kite, now)

        self.assertEqual([row["symbol"] for row in gainers],
                         [f"STOCK{i}" for i in range(12, 2, -1)])
        self.assertEqual([row["symbol"] for row in losers],
                         [f"STOCK{i}" for i in range(-12, -2)])
        self.assertEqual(gainers[0], {
            "symbol": "STOCK12", "previous_close": 100, "open_price": 92,
            "gap": -8, "gap_percent": -8, "ltp": 112, "change_percent": 12,
        })
        self.assertEqual([reason.split(":")[0] for reason in skipped],
                         ["NO_DAILY_OPEN", "STALE", "UNKNOWN"])
        kite.quote.assert_not_called()

    def test_scan_button_and_completed_result(self):
        client = scan.app.test_client()
        self.assertIn("Scan Nifty 500", client.get("/").get_data(as_text=True))
        fallback_token = Mock(read_text=Mock(return_value="test-token"))
        with (
            patch.object(scan, "read_symbols", return_value=["INFY", "INFY"]),
            patch.object(scan, "TOKEN_FILE", Mock(exists=Mock(return_value=False))),
            patch.object(scan, "VWAP_TOKEN_FILE", fallback_token),
            patch.object(scan, "KiteApp") as kite,
            patch.object(scan, "scan_stocks", return_value=([], [], ["INFY: missing candles"])) as run,
        ):
            response = client.post("/")

        self.assertEqual(response.status_code, 200)
        kite.assert_called_once_with(enctoken="test-token")
        self.assertEqual(run.call_args.args[0], ["INFY"])
        html = response.get_data(as_text=True)
        self.assertRegex(html, r"Scan completed at <strong>[^<]+ IST</strong>")
        self.assertIn("0 of 1 stocks had usable candle data.", html)
        self.assertIn("INFY: missing candles", html)

    def test_dashboard_links_to_scanner_and_can_run_it(self):
        client = Index.app.test_client()
        dashboard = client.get("/").get_data(as_text=True)
        self.assertIn('href="/nifty500-scan">Nifty 500 Scan</a>', dashboard)
        page = client.get("/nifty500-scan").get_data(as_text=True)
        self.assertIn('href="/">Back to Equity Signals</a>', page)
        self.assertIn("Scan Nifty 500", page)
        self.assertNotIn("Total execution time:", page)

        with (
            patch.object(scan, "read_symbols", return_value=["INFY"]),
            patch.object(scan, "TOKEN_FILE", Mock(read_text=Mock(return_value="test-token"))),
            patch.object(scan, "KiteApp"),
            patch.object(scan, "scan_stocks", return_value=([], [], [])) as run,
            patch.object(scan.time, "perf_counter", side_effect=[100, 172.34]),
        ):
            response = client.post("/nifty500-scan")

        self.assertEqual(response.status_code, 200)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["INFY"])
        self.assertRegex(response.get_data(as_text=True),
                         r"Scan completed at <strong>[^<]+ IST</strong>")
        self.assertIn("Total execution time: <strong>1m 12.34s</strong>",
                      response.get_data(as_text=True))

    def test_failed_scan_also_shows_execution_time(self):
        with (
            patch.object(scan, "read_symbols", side_effect=FileNotFoundError),
            patch.object(scan.time, "perf_counter", side_effect=[100, 100.25]),
        ):
            response = Index.app.test_client().post("/nifty500-scan")

        self.assertEqual(response.status_code, 400)
        self.assertIn("Total execution time: <strong>0m 00.25s</strong>",
                      response.get_data(as_text=True))
