"""Dual Supertrend (7,3)/(10,3), two-bar confirmation and 10-unit reversals."""

import argparse
import datetime as dt
import math
from pathlib import Path

import pandas as pd
import requests

from backtest import load_token
from kite_trade import KiteApp


def download_candles(symbol, start_date, end_date, refresh_token=False):
	kite = KiteApp(enctoken=load_token(refresh=refresh_token))
	instruments = kite.instruments("NSE", symbol.upper())
	if not instruments:
		raise ValueError(f"No NSE instrument found for {symbol}")
	start = dt.datetime.combine(start_date - dt.timedelta(days=20), dt.time.min)
	stop = dt.datetime.combine(end_date + dt.timedelta(days=1), dt.time.min)
	candles = []
	while start < stop:
		chunk_end = min(start + dt.timedelta(days=30), stop)
		candles.extend(kite.historical_data(
			instruments[0]["instrument_token"], start, chunk_end,
			"minute", continuous=False, oi=False,
		))
		start = chunk_end
	if not candles:
		raise ValueError("Kite returned no one-minute candles")
	return pd.DataFrame(candles)


def calculate_supertrend(bars, period, multiplier):
	"""Return Supertrend and direction using SMA-seeded Wilder ATR."""
	previous_close = bars["close"].shift(1)
	true_range = pd.concat([
		bars["high"] - bars["low"],
		(bars["high"] - previous_close).abs(),
		(bars["low"] - previous_close).abs(),
	], axis=1).max(axis=1)
	trend = pd.Series(float("nan"), index=bars.index)
	direction = pd.Series(0, index=bars.index, dtype="int64")
	if len(bars) < period:
		return trend, direction
	atr = float(true_range.iloc[:period].mean())
	upper_band = lower_band = None
	current_direction = -1
	for index in range(period - 1, len(bars)):
		if index >= period:
			atr = (atr * (period - 1) + float(true_range.iloc[index])) / period
		midpoint = float((bars["high"].iloc[index] + bars["low"].iloc[index]) / 2)
		basic_upper = midpoint + multiplier * atr
		basic_lower = midpoint - multiplier * atr
		if upper_band is None:
			upper_band, lower_band = basic_upper, basic_lower
		else:
			prior_close = float(bars["close"].iloc[index - 1])
			if basic_upper < upper_band or prior_close > upper_band:
				upper_band = basic_upper
			if basic_lower > lower_band or prior_close < lower_band:
				lower_band = basic_lower
			close = float(bars["close"].iloc[index])
			if current_direction == -1 and close > upper_band:
				current_direction = 1
			elif current_direction == 1 and close < lower_band:
				current_direction = -1
		direction.iloc[index] = current_direction
		trend.iloc[index] = lower_band if current_direction == 1 else upper_band
	return trend, direction


def build_signal_frame(candles, start_date, end_date, timeframe=5):
	"""Confirm matching Supertrend directions on two consecutive completed bars."""
	if start_date > end_date:
		raise ValueError("from-date must be on or before to-date")
	if timeframe <= 0:
		raise ValueError("timeframe must be greater than zero")
	frame = candles.copy()
	frame.columns = [column.strip().lower() for column in frame.columns]
	if "date" not in frame.columns and "timestamp" in frame.columns:
		frame = frame.rename(columns={"timestamp": "date"})
	required = {"date", "open", "high", "low", "close", "volume"}
	missing = required.difference(frame.columns)
	if missing:
		raise ValueError(f"Candles are missing columns: {', '.join(sorted(missing))}")
	frame["date"] = pd.to_datetime(frame["date"], errors="raise")
	if frame["date"].isna().any():
		raise ValueError("Candle timestamps must not be empty")
	for column in ("open", "high", "low", "close", "volume"):
		frame[column] = pd.to_numeric(frame[column], errors="raise")
		if not frame[column].map(math.isfinite).all():
			raise ValueError(f"{column} must contain finite numbers")
	if (frame["volume"] < 0).any():
		raise ValueError("Volume must not be negative")
	if (frame[["open", "high", "low", "close"]] <= 0).any().any():
		raise ValueError("Prices must be greater than zero")
	if ((frame["high"] < frame[["open", "close", "low"]].max(axis=1)) |
			(frame["low"] > frame[["open", "close", "high"]].min(axis=1))).any():
		raise ValueError("Invalid candle OHLC bounds")
	frame = frame.sort_values("date").drop_duplicates("date").reset_index(drop=True)
	frame = frame[frame["date"].dt.date <= end_date].copy()
	if frame.empty:
		raise ValueError("No one-minute candles were provided within the date range")
	frame["bucket"] = (
		frame["date"].dt.normalize() + pd.Timedelta(hours=9, minutes=15)
		+ pd.to_timedelta(
			((frame["date"].dt.hour * 60 + frame["date"].dt.minute - 555)
			 // timeframe) * timeframe, unit="min",
		)
	)
	bars = frame.groupby("bucket", sort=True).agg(
		open=("open", "first"), high=("high", "max"), low=("low", "min"),
		close=("close", "last"), volume=("volume", "sum"),
		minute_count=("date", "size"), first_minute=("date", "first"),
		last_minute=("date", "last"),
	).reset_index().rename(columns={"bucket": "source_timestamp"})
	bars = bars[
		(bars["minute_count"] == timeframe)
		& (bars["first_minute"] == bars["source_timestamp"])
		& (bars["last_minute"] == bars["source_timestamp"]
			+ pd.Timedelta(minutes=timeframe - 1))
	].copy().reset_index(drop=True)
	bars["timestamp"] = bars["source_timestamp"] + pd.Timedelta(minutes=timeframe)
	bars["supertrend_7_3"], bars["supertrend_7_3_direction"] = calculate_supertrend(
		bars, 7, 3,
	)
	bars["supertrend_10_3"], bars["supertrend_10_3_direction"] = calculate_supertrend(
		bars, 10, 3,
	)
	bars["agreement"] = 0
	matching = bars["supertrend_7_3_direction"] == bars["supertrend_10_3_direction"]
	bars.loc[matching, "agreement"] = bars.loc[matching, "supertrend_7_3_direction"]
	confirmed = bars["agreement"] == bars["agreement"].shift(1)
	bars["long_trigger"] = confirmed & (bars["agreement"] == 1)
	bars["short_trigger"] = confirmed & (bars["agreement"] == -1)
	bars["signal"] = "NONE"
	bars.loc[bars["long_trigger"], "signal"] = "LONG"
	bars.loc[bars["short_trigger"], "signal"] = "SHORT"
	bars["timeframe_minutes"] = timeframe
	bars = bars[bars["source_timestamp"].dt.date >= start_date].reset_index(drop=True)
	if bars.empty:
		raise ValueError("No complete candles fell within the requested date range")
	return bars


def build_order_frame(signals, quantity=10, symbol="", entry_from=dt.time(10, 0),
		exit_at=dt.time(15, 15)):
	"""Fill signals at the next bar open within [entry_from, exit_at); flatten at exit_at daily."""
	if quantity != 10:
		raise ValueError("This strategy requires a fixed position quantity of 10")
	columns = [
		"order_no", "symbol", "timestamp", "signal_timestamp", "order_side",
		"quantity", "price", "entry_price", "exit_price", "net_p&l", "signal",
		"position_before", "position_after", "reason",
	]
	bars = signals.sort_values("source_timestamp").reset_index(drop=True)
	orders = []
	position = 0
	entry_price = None

	def place(fill, signal_timestamp, signal, target, reason):
		nonlocal position, entry_price
		price = float(fill["open"])
		orders.append({
			"order_no": len(orders) + 1, "symbol": symbol,
			"timestamp": fill["source_timestamp"], "signal_timestamp": signal_timestamp,
			"order_side": "BUY" if target > position else "SELL",
			"quantity": abs(target - position), "price": price,
			"entry_price": entry_price if position else price,
			"exit_price": price if position else None,
			"net_p&l": (price - entry_price) * position if position else None,
			"signal": signal, "position_before": position,
			"position_after": target, "reason": reason,
		})
		position = target
		entry_price = price if target else None

	for index in range(1, len(bars)):
		fill = bars.iloc[index]
		fill_time = fill["source_timestamp"].time()
		if fill_time >= exit_at:
			if position:
				place(fill, fill["source_timestamp"], "EXIT", 0, "daily exit")
			continue
		row = bars.iloc[index - 1]
		if (fill_time < entry_from
				or row["signal"] not in {"LONG", "SHORT"}
				or row["source_timestamp"].date() != fill["source_timestamp"].date()):
			continue
		target = quantity if row["signal"] == "LONG" else -quantity
		if target != position:
			place(fill, row["timestamp"], row["signal"], target,
				"reversal" if position else "entry")
	return pd.DataFrame(orders, columns=columns)


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--symbol", help="NSE trading symbol, for example LLOYDSME")
	parser.add_argument("--from-date", type=dt.date.fromisoformat, required=True)
	parser.add_argument("--to-date", type=dt.date.fromisoformat, required=True)
	parser.add_argument("--candles-csv", type=Path, help="Offline one-minute OHLCV CSV")
	parser.add_argument("--timeframe", type=int, default=5, help="Candle size in minutes (default: 5)")
	parser.add_argument("--quantity", type=int, default=10, choices=[10],
		help="Fixed position size: 10 (reversal order size: 20)")
	parser.add_argument("--entry-from", type=dt.time.fromisoformat, default=dt.time(10, 0),
		help="Earliest HH:MM for entry/reversal fills (default: 10:00)")
	parser.add_argument("--exit-at", type=dt.time.fromisoformat, default=dt.time(15, 15),
		help="HH:MM to flatten the position every day (default: 15:15)")
	parser.add_argument("--output", type=Path, default=Path("vwap_ema.signals.csv"))
	parser.add_argument("--orders-output", type=Path, default=Path("vwap_ema.orders.csv"))
	parser.add_argument("--refresh-token", action="store_true")
	args = parser.parse_args()
	if args.from_date > args.to_date:
		parser.error("--from-date must be on or before --to-date")
	if args.quantity <= 0 or args.timeframe <= 0:
		parser.error("quantity and timeframe must be greater than zero")
	if args.entry_from >= args.exit_at:
		parser.error("--entry-from must be earlier than --exit-at")
	if not args.candles_csv and not args.symbol:
		parser.error("provide --symbol or --candles-csv")
	try:
		candles = pd.read_csv(args.candles_csv) if args.candles_csv else download_candles(
			args.symbol, args.from_date, args.to_date, args.refresh_token,
		)
		signals = build_signal_frame(
			candles, args.from_date, args.to_date, args.timeframe,
		)
		orders = build_order_frame(
			signals, args.quantity, args.symbol or "", args.entry_from, args.exit_at,
		)
		signals.to_csv(args.output, index=False)
		orders.to_csv(args.orders_output, index=False)
	except requests.HTTPError as error:
		status = error.response.status_code if error.response is not None else "unknown"
		parser.error(f"Kite HTTP {status}; check session validity and historical-data access. "
			"Use --refresh-token to replace an expired token, or --candles-csv for offline data.")
	except (ValueError, OSError, requests.RequestException) as error:
		parser.error(str(error))
	print(f"Signal candles exported: {len(signals)}; CSV: {args.output}")
	print(f"Orders exported: {len(orders)}; CSV: {args.orders_output}")
	print(f"Realized P&L (excludes open position, brokerage and taxes): {orders['net_p&l'].sum():.2f}")
	print(f"Final open position: {int(orders.iloc[-1]['position_after']) if not orders.empty else 0}")


if __name__ == "__main__":
	main()