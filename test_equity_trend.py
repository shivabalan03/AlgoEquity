import copy
import unittest
from unittest.mock import Mock, patch

import equity
import equity_state
from kite_trade import ZerodhaKiteTrade


class EquityTrendTests(unittest.TestCase):
    def test_selected_trend_settings_reach_supertrend(self):
        history = [
            {"open": 100, "high": 105, "low": 95, "close": 100},
            {"open": 100, "high": 104, "low": 98, "close": 102},
        ]
        for selected, period, multiplier in [("103", 10, 3), ("73", 7, 3), ("12", 1, 2)]:
            with self.subTest(selected=selected):
                state = copy.deepcopy(equity_state.data1)
                state["stock"]["superTrend"] = selected
                kite = Mock()
                kite.instruments.return_value = [{"instrument_token": 123}]
                kite.historical_data.return_value = history
                indicator = Mock(wraps=ZerodhaKiteTrade())
                with patch.object(equity_state, "data1", state), \
                     patch.object(equity_state, "kite", kite), \
                     patch.object(equity_state, "kiteNew", indicator):
                    trader = equity.Equity()
                    trader.setInstrumentToken()

                self.assertEqual(indicator.SuperTrend.call_args.args[1:], (period, multiplier))
                self.assertIn(f"ATR_{period}", trader.last_trend_df.columns)

    def test_one_two_uses_one_period_atr_for_fallback_stop(self):
        state = copy.deepcopy(equity_state.data1)
        state["stock"]["superTrend"] = "12"
        state["trendInfo"].update(recentT=[True, True, True], previousT="", c=100, sl=0)
        trader = equity.Equity()
        trader.last_trend_df = equity.pd.DataFrame({"ATR_1": [4.0]})
        with patch.object(equity_state, "data1", state):
            decision = trader.decide_action()
        self.assertEqual(decision["stop"], 94.0)


if __name__ == "__main__":
    unittest.main()
