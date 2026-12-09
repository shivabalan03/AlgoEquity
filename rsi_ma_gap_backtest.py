"""Backtest RSI-based MA threshold crosses confirmed by next-session opening gaps."""

import argparse
import math
from pathlib import Path

import pandas as pd


DEFAULT_INPUT = Path(__file__).parent / "Backtest" / "NSE_DMART, 1D.csv"
DEFAULT_ORDERS_OUTPUT = Path(__file__).parent / "Backtest" / "rsi_ma_gap.orders.csv"
QUANTITY = 1


def load_history(path):
	"""Load and validate daily history from CSV or Excel."""
	path = Path(path)
	if path.suffix.lower() in {".xlsx", ".xls"}:
		frame = pd.read_excel(path)
	else:
		frame = pd.read_csv(path)
	frame.columns = [str(column).strip().lower() for column in frame.columns]
	frame = frame.rename(columns={"time": "date", "rsi-based ma": "rsi_ma"})
	required = {"date", "open", "close", "rsi_ma"}
	missing = required.difference(frame.columns)
	if missing:
		raise ValueError(f"History is missing columns: {', '.join(sorted(missing))}")
	frame["date"] = pd.to_datetime(frame["date"], errors="raise")
	for column in ("open", "close", "rsi_ma"):
		frame[column] = pd.to_numeric(frame[column], errors="raise")
		if not frame[column].map(math.isfinite).all():
			raise ValueError(f"{column} must contain finite numbers")
	if (frame[["open", "close"]] <= 0).any().any():
		raise ValueError("Open and close prices must be greater than zero")
	frame = frame.sort_values("date").reset_index(drop=True)
	if frame["date"].duplicated().any():
		raise ValueError("History must not contain duplicate dates")
	if frame.empty:
		raise ValueError("History contains no rows")
	return frame


def build_orders(history):
	"""Enter on an up-cross above 10 plus next-session gap-up; exit similarly at 90."""
	orders = []
	position = None
	for signal_index in range(1, len(history) - 1):
		previous = history.iloc[signal_index - 1]
		signal = history.iloc[signal_index]
		fill = history.iloc[signal_index + 1]
		previous_ma = float(previous["rsi_ma"])
		signal_ma = float(signal["rsi_ma"])
		signal_close = float(signal["close"])
		fill_open = float(fill["open"])

		if position is None and previous_ma <= 10 < signal_ma and fill_open > signal_close:
			position = {"date": fill["date"], "price": fill_open}
			orders.append({
				"order_no": len(orders) + 1, "date": fill["date"], "side": "BUY",
				"quantity": QUANTITY, "price": fill_open,
				"signal_date": signal["date"], "signal_ma": signal_ma,
				"reference_close": signal_close, "gap": fill_open - signal_close,
				"realized_pnl": None,
			})
		elif (position is not None and previous_ma < 90 <= signal_ma
				and fill_open < signal_close):
			realized_pnl = (fill_open - position["price"]) * QUANTITY
			orders.append({
				"order_no": len(orders) + 1, "date": fill["date"], "side": "SELL",
				"quantity": QUANTITY, "price": fill_open,
				"signal_date": signal["date"], "signal_ma": signal_ma,
				"reference_close": signal_close, "gap": fill_open - signal_close,
				"realized_pnl": realized_pnl,
			})
			position = None
	return pd.DataFrame(orders, columns=[
		"order_no", "date", "side", "quantity", "price", "signal_date",
		"signal_ma", "reference_close", "gap", "realized_pnl",
	]), position


def print_summary(orders, position, history):
	"""Print order counts and realized plus marked-to-market P&L."""
	realized_pnl = orders["realized_pnl"].sum() if not orders.empty else 0.0
	unrealized_pnl = 0.0
	if position is not None:
		last_close = float(history.iloc[-1]["close"])
		unrealized_pnl = (last_close - position["price"]) * QUANTITY
	print(f"Total Orders: {len(orders)}")
	print(f"Buy Orders: {int((orders['side'] == 'BUY').sum()) if not orders.empty else 0}")
	print(f"Sell Orders: {int((orders['side'] == 'SELL').sum()) if not orders.empty else 0}")
	print(f"Completed Trades: {int((orders['side'] == 'SELL').sum()) if not orders.empty else 0}")
	print(f"Realized P&L: {realized_pnl:.2f}")
	if position is not None:
		print(f"Open Position: BUY {QUANTITY} @ {position['price']:.2f} on "
			f"{position['date'].date()}; last close {float(history.iloc[-1]['close']):.2f}")
		print(f"Unrealized P&L: {unrealized_pnl:.2f}")
	print(f"Overall P&L (including open position): {realized_pnl + unrealized_pnl:.2f}")


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--input", type=Path, default=DEFAULT_INPUT,
		help="CSV or Excel history (default: Backtest/NSE_DMART, 1D.csv)")
	parser.add_argument("--orders-output", type=Path, default=DEFAULT_ORDERS_OUTPUT,
		help="Path for the generated order ledger")
	args = parser.parse_args()
	try:
		history = load_history(args.input)
		orders, position = build_orders(history)
		args.orders_output.parent.mkdir(parents=True, exist_ok=True)
		orders.to_csv(args.orders_output, index=False, date_format="%Y-%m-%d")
	except (OSError, ValueError) as error:
		parser.error(str(error))
	print(f"History: {args.input} ({len(history)} rows)")
	print(f"Orders exported: {args.orders_output}")
	print_summary(orders, position, history)


if __name__ == "__main__":
	main()