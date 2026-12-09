"""Five-minute SuperTrend (7,3) with a daily VWAP price filter and one-share reversals."""

import argparse
import datetime as dt
import math
from pathlib import Path
import pandas as pd
import requests
from vwap_ema_backtest import calculate_supertrend, download_candles


def build_signal_frame(candles, start_date, end_date, band_multiplier=2.0):
	"""Use completed NSE candles, HLC3 VWAP, and volume-weighted population bands."""
	if start_date > end_date:
		raise ValueError("from-date must be on or before to-date")
	if not math.isfinite(band_multiplier) or band_multiplier <= 0:
		raise ValueError("band-multiplier must be finite and greater than zero")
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
	if frame["date"].dt.tz is not None:
		frame["date"] = frame["date"].dt.tz_convert("Asia/Kolkata")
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
	frame = frame.sort_values("date").drop_duplicates("date")
	frame = frame[
		(frame["date"].dt.date <= end_date)
		& (frame["date"].dt.time >= dt.time(9, 15))
		& (frame["date"].dt.time < dt.time(15, 30))
	].copy()
	frame["bucket"] = frame["date"].dt.floor("5min")
	bars = frame.groupby("bucket", sort=True).agg(
		open=("open", "first"), high=("high", "max"), low=("low", "min"),
		close=("close", "last"), volume=("volume", "sum"),
		minute_count=("date", "size"), first_minute=("date", "first"),
		last_minute=("date", "last"),
	).reset_index().rename(columns={"bucket": "source_timestamp"})
	bars["complete"] = (
		(bars["minute_count"] == 5)
		& (bars["first_minute"] == bars["source_timestamp"])
		& (bars["last_minute"] == bars["source_timestamp"] + pd.Timedelta(minutes=4))
	)
	complete = bars[bars["complete"]].copy().reset_index(drop=True)
	complete["supertrend"], complete["supertrend_direction"] = calculate_supertrend(
		complete, 7, 3,
	)
	typical_price = (complete["high"] + complete["low"] + complete["close"]) / 3
	sessions = complete["source_timestamp"].dt.date
	volume = complete["volume"].groupby(sessions).cumsum().replace(0, float("nan"))
	complete["vwap"] = (typical_price * complete["volume"]).groupby(sessions).cumsum() / volume
	second_moment = (typical_price.pow(2) * complete["volume"]).groupby(sessions).cumsum() / volume
	deviation = (second_moment - complete["vwap"].pow(2)).clip(lower=0).pow(0.5)
	complete["vwap_upper_band"] = complete["vwap"] + band_multiplier * deviation
	complete["vwap_lower_band"] = complete["vwap"] - band_multiplier * deviation
	complete["supertrend_signal"] = complete["supertrend_direction"].map({0: None, 1: True, -1: False})
	complete["long_trigger"] = (
		(complete["supertrend_direction"] == 1)
		& ((complete["vwap"] + complete["vwap"] * 0.005) < complete["close"])
	)
	complete["short_trigger"] = (
		(complete["supertrend_direction"] == -1)
		& ((complete["vwap"] - complete["vwap"] * 0.005) > complete["close"])
	)
	complete["signal"] = "NONE"
	complete.loc[complete["long_trigger"], "signal"] = "LONG"
	complete.loc[complete["short_trigger"], "signal"] = "SHORT"
	indicator_columns = [
		"source_timestamp", "supertrend", "supertrend_direction", "supertrend_signal",
		"vwap", "vwap_upper_band", "vwap_lower_band", "long_trigger", "short_trigger", "signal",
	]
	bars = bars.merge(complete[indicator_columns], on="source_timestamp", how="left")
	bars["signal"] = bars["signal"].fillna("NONE")
	bars["timestamp"] = bars["source_timestamp"] + pd.Timedelta(minutes=5)
	bars = bars[bars["source_timestamp"].dt.date >= start_date].reset_index(drop=True)
	if bars.empty:
		raise ValueError("No session candles fell within the requested date range")
	return bars


def build_order_frame(signals, symbol=""):
	"""Exit on opposing SuperTrend, gate entries by VWAP, and flatten at 15:10 IST."""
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

	for session, day in bars.groupby(bars["source_timestamp"].dt.date, sort=True):
		previous = None
		for _, fill in day.iterrows():
			fill_time = fill["source_timestamp"].time()
			if fill_time == dt.time(15, 10) and position:
				if fill["first_minute"] != fill["source_timestamp"]:
					raise ValueError(f"Missing 15:10 exit open for {session}")
				place(fill, fill["source_timestamp"], "EXIT", 0, "daily exit")
			if (dt.time(9, 15) <= fill_time < dt.time(15, 10)
					and previous is not None
					and previous["timestamp"] == fill["source_timestamp"]
					and fill["first_minute"] == fill["source_timestamp"]):
				target = {"LONG": 1, "SHORT": -1}.get(previous["signal"], 0)
				if target and target != position:
					place(fill, previous["timestamp"], previous["signal"], target,
						"reversal" if position else "entry")
				elif position and previous["supertrend_direction"] == -position:
					place(fill, previous["timestamp"], "EXIT", 0, "supertrend exit")
			previous = fill
		if position:
			raise ValueError(f"Missing 15:10 exit candle for {session}; cannot flatten daily")
	return pd.DataFrame(orders, columns=columns)


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--symbol", help="NSE trading symbol, for example INFY")
	parser.add_argument("--from-date", type=dt.date.fromisoformat, required=True)
	parser.add_argument("--to-date", type=dt.date.fromisoformat, required=True)
	parser.add_argument("--candles-csv", type=Path, help="Offline one-minute OHLCV CSV; naive timestamps are IST")
	parser.add_argument("--band-multiplier", type=float, default=2.0,
		help="VWAP volume-weighted standard deviation multiplier (default: 2)")
	parser.add_argument("--output", type=Path, default=Path("supertrend_vwap.signals.csv"))
	parser.add_argument("--orders-output", type=Path, default=Path("supertrend_vwap.orders.csv"))
	parser.add_argument("--refresh-token", action="store_true")
	args = parser.parse_args()
	if args.from_date > args.to_date:
		parser.error("--from-date must be on or before --to-date")
	if not math.isfinite(args.band_multiplier) or args.band_multiplier <= 0:
		parser.error("--band-multiplier must be finite and greater than zero")
	if not args.candles_csv and not args.symbol:
		parser.error("provide --symbol or --candles-csv")
	try:
		candles = pd.read_csv(args.candles_csv) if args.candles_csv else download_candles(
			args.symbol, args.from_date, args.to_date, args.refresh_token,
		)
		signals = build_signal_frame(candles, args.from_date, args.to_date, args.band_multiplier)
		orders = build_order_frame(signals, args.symbol or "")
		signals.to_csv(args.output, index=False)
		orders.to_csv(args.orders_output, index=False)
	except requests.HTTPError as error:
		status = error.response.status_code if error.response is not None else "unknown"
		parser.error(f"Kite HTTP {status}; check session validity and historical-data access. "
			"Use --refresh-token or --candles-csv for offline data.")
	except (ValueError, OSError, requests.RequestException) as error:
		parser.error(str(error))
	print(f"Signal candles exported: {len(signals)}; CSV: {args.output}")
	print(f"Orders exported: {len(orders)}; CSV: {args.orders_output}")
	print(f"Realized P&L (excludes brokerage, taxes and slippage): {orders['net_p&l'].sum():.2f}")
	print("Final open position: 0")


if __name__ == "__main__":
	main()