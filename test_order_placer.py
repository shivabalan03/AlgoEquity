import unittest
from unittest.mock import Mock, patch

import requests

from order_placer import place_order_market


class MarketOrderErrorTests(unittest.TestCase):
    def test_http_error_prints_response_body(self):
        response = requests.Response()
        response.status_code = 400
        response._content = b'{"message":"Invalid quantity"}'
        kite = Mock()
        kite.place_order.side_effect = requests.HTTPError("Bad Request", response=response)
        data = {
            "common": {"availableQuantity": 0, "plannedQuantity": 1},
            "stock": {"stockName": "TEST"},
        }
        positions_callback = Mock()

        with patch("builtins.print") as print_mock:
            result = place_order_market(kite, data, positions_callback, "BUY")

        self.assertIsNone(result)
        print_mock.assert_any_call("Zerodha response:", '{"message":"Invalid quantity"}')
        self.assertEqual(data["common"]["message"], "Market order placement failed")
        positions_callback.assert_not_called()

    def test_error_without_response_keeps_existing_failure_handling(self):
        kite = Mock()
        kite.place_order.side_effect = ValueError("Invalid input")
        data = {
            "common": {"availableQuantity": 0, "plannedQuantity": 1},
            "stock": {"stockName": "TEST"},
        }
        positions_callback = Mock()

        with patch("builtins.print") as print_mock:
            result = place_order_market(kite, data, positions_callback, "BUY")

        self.assertIsNone(result)
        print_mock.assert_any_call("Market order placement error: Invalid input")
        self.assertEqual(data["common"]["message"], "Market order placement failed")
        positions_callback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
