"""Daily breakaway-gap backtest: RSI of the 21 EMA at an extreme, then a gap, stop at gap fill."""

import argparse
import csv
import datetime as dt
import math
import time
from pathlib import Path

import pandas as pd
import requests

from backtest import load_token
from kite_trade import KiteApp

WARMUP_DAYS = 400


def load_symbols(path):
	"""Read symbols from a text/CSV file: a Symbol/TradingSymbol column, else the first column."""
	rows = [[cell.strip() for cell in row] for row in csv.reader(
		path.read_text(encoding="utf-8-sig").splitlines())
		if row and row[0].strip() and not row[0].strip().startswith("#")]
	if not rows:
		raise ValueError(f"No symbols found in {path}")
	header = [cell.lower() for cell in rows[0]]
	column = next((header.index(name) for name in ("symbol", "tradingsymbol")
		if name in header), None)
	if column is None:
		column = 0
	else:
		rows = rows[1:]
	symbols = list(dict.fromkeys(
		row[column].upper() for row in rows if len(row) > column and row[column]))
	if not symbols:
		raise ValueError(f"No symbols found in {path}")
	return symbols


def fetch_chunk(kite, token, start, stop):
	for attempt in range(4):
		try:
			time.sleep(0.35)  # Kite allows about 3 historical requests per second
			return kite.historical_data(token, start, stop, "day", continuous=False, oi=False)
		except requests.HTTPError as error:
			status = error.response.status_code if error.response is not None else None
			if status != 429 or attempt == 3:
				raise
			time.sleep(2 * (attempt + 1))


def download_daily_candles(kite, symbol, start_date, end_date):
	instruments = kite.instruments("NSE", symbol.upper())
	if not instruments:
		raise ValueError(f"No NSE instrument found for {symbol}")
	start = dt.datetime.combine(start_date - dt.timedelta(days=WARMUP_DAYS), dt.time.min)
	stop = dt.datetime.combine(end_date + dt.timedelta(days=1), dt.time.min)
	candles = []
	while start < stop:
		chunk_end = min(start + dt.timedelta(days=1000), stop)
		candles.extend(fetch_chunk(
			kite, instruments[0]["instrument_token"], start, chunk_end,
		))
		start = chunk_end
	if not candles:
		raise ValueError(f"Kite returned no daily candles for {symbol}")
	return pd.DataFrame(candles)


def clean_daily_candles(candles, end_date):
	frame = candles.copy()
	frame.columns = [column.strip().lower() for column in frame.columns]
	if "date" not in frame.columns and "timestamp" in frame.columns:
		frame = frame.rename(columns={"timestamp": "date"})
	missing = {"date", "open", "high", "low", "close"}.difference(frame.columns)
	if missing:
		raise ValueError(f"Candles are missing columns: {', '.join(sorted(missing))}")
	frame["date"] = pd.to_datetime(frame["date"], errors="raise").dt.date
	for column in ("open", "high", "low", "close"):
		frame[column] = pd.to_numeric(frame[column], errors="raise")
		if not frame[column].map(math.isfinite).all():
			raise ValueError(f"{column} must contain finite numbers")
	if (frame[["open", "high", "low", "close"]] <= 0).any().any():
		raise ValueError("Prices must be greater than zero")
	if ((frame["high"] < frame[["open", "close", "low"]].max(axis=1)) |
			(frame["low"] > frame[["open", "close", "high"]].min(axis=1))).any():
		raise ValueError("Invalid candle OHLC bounds")
	frame = frame.sort_values("date").drop_duplicates("date").reset_index(drop=True)
	frame = frame[frame["date"] <= end_date].reset_index(drop=True)
	if frame.empty:
		raise ValueError("No daily candles were provided within the date range")
	return frame[["date", "open", "high", "low", "close"]]


def add_indicators(days, ema_length=21, rsi_length=10, rsi_ma_length=10, rsi_ma_type="ema"):
	"""EMA of close; Wilder RSI computed on the EMA (not price); rsi_ma is the EMA/SMA of that RSI."""
	days = days.copy()
	days["ema"] = days["close"].ewm(span=ema_length, adjust=False).mean()
	change = days["ema"].diff()
	gain = change.clip(lower=0).ewm(
		alpha=1 / rsi_length, adjust=False, min_periods=rsi_length).mean()
	loss = (-change).clip(lower=0).ewm(
		alpha=1 / rsi_length, adjust=False, min_periods=rsi_length).mean()
	total = gain + loss
	days["rsi"] = (100 * gain / total.where(total > 0)).mask(total == 0, 50.0)
	days["rsi_ma"] = days["rsi"].rolling(rsi_ma_length).mean() if rsi_ma_type == "sma" else (
		days["rsi"].ewm(span=rsi_ma_length, adjust=False, min_periods=rsi_ma_length).mean())
	return days


def find_signals(days, oversold=10, overbought=90, gap_basis="range", rsi_signal="rsi"):
	"""Signal on day D uses the RSI at D-1 close and the D open, so nothing looks ahead."""
	days = days.copy()
	previous = days.shift(1)
	rsi_before = days["rsi" if rsi_signal == "rsi" else "rsi_ma"].shift(1)
	if gap_basis == "range":
		up_edge, down_edge = previous["high"], previous["low"]
	else:
		up_edge = down_edge = previous["close"]
	long_gap = (rsi_before <= oversold) & (days["open"] > up_edge)
	short_gap = (rsi_before >= overbought) & (days["open"] < down_edge)
	days["prev_rsi"] = rsi_before
	days["signal"] = "NONE"
	days.loc[long_gap, "signal"] = "LONG"
	days.loc[short_gap, "signal"] = "SHORT"
	days["gap_fill"] = up_edge.where(long_gap, down_edge.where(short_gap))
	return days


def simulate_trades(days, symbol="", start_date=None, quantity=10, exit_mode="cross-back"):
	"""One trade at a time: enter at the gap-day open, stop at gap fill, exit on 21 EMA close."""
	columns = [
		"symbol", "side", "signal_date", "entry_date", "entry_price", "stop_price",
		"risk", "prev_rsi", "exit_date", "exit_price", "exit_reason", "days_held",
		"pnl_per_share", "r_multiple", "quantity", "net_p&l",
	]
	days = days.reset_index(drop=True)
	trades = []
	trade = None

	def close_trade(index, price, reason):
		nonlocal trade
		side = trade["side"]
		pnl = (price - trade["entry_price"]) * side
		trades.append({
			"symbol": symbol, "side": "LONG" if side == 1 else "SHORT",
			"signal_date": trade["signal_date"], "entry_date": trade["entry_date"],
			"entry_price": trade["entry_price"], "stop_price": trade["stop_price"],
			"risk": trade["risk"], "prev_rsi": trade["prev_rsi"],
			"exit_date": days.at[index, "date"], "exit_price": price,
			"exit_reason": reason, "days_held": index - trade["entry_index"],
			"pnl_per_share": pnl, "r_multiple": pnl / trade["risk"],
			"quantity": quantity, "net_p&l": pnl * quantity,
		})
		trade = None

	last_index = None
	for index in range(1, len(days)):
		row = days.iloc[index]
		if start_date is not None and row["date"] < start_date:
			continue
		last_index = index
		if trade is None and row["signal"] in {"LONG", "SHORT"}:
			side = 1 if row["signal"] == "LONG" else -1
			stop = float(row["gap_fill"])
			trade = {
				"side": side, "entry_index": index, "entry_date": row["date"],
				"signal_date": days.at[index - 1, "date"],
				"entry_price": float(row["open"]), "stop_price": stop,
				"risk": abs(float(row["open"]) - stop), "prev_rsi": row["prev_rsi"],
				"armed": False,
			}
		if trade is None:
			continue
		side, stop = trade["side"], trade["stop_price"]
		# Stop is checked before the close-based exit because intraday order is unknown.
		if index > trade["entry_index"] and (row["open"] - stop) * side <= 0:
			close_trade(index, float(row["open"]), "stop (gap through)")
		elif (row["low"] <= stop) if side == 1 else (row["high"] >= stop):
			close_trade(index, stop, "stop")
		else:
			beyond = (row["close"] - row["ema"]) * side
			if exit_mode == "reversion":
				if beyond > 0:
					close_trade(index, float(row["close"]), "ema target")
			elif trade["armed"] and beyond < 0:
				close_trade(index, float(row["close"]), "ema cross")
			elif beyond > 0:
				trade["armed"] = True
	if trade is not None:
		close_trade(last_index, float(days.at[last_index, "close"]), "end of data")
	return pd.DataFrame(trades, columns=columns)


def summarize_by_symbol(trades, symbols):
	rows = []
	for symbol in symbols:
		mine = trades[trades["symbol"] == symbol]
		r = mine["r_multiple"]
		rows.append({
			"symbol": symbol, "trades": len(mine),
			"win_rate_pct": (r > 0).mean() * 100 if len(mine) else 0.0,
			"avg_r": r.mean() if len(mine) else 0.0, "net_p&l": mine["net_p&l"].sum(),
		})
	return pd.DataFrame(rows, columns=["symbol", "trades", "win_rate_pct", "avg_r", "net_p&l"]
		).sort_values("avg_r", ascending=False).reset_index(drop=True)


def print_summary(trades):
	if trades.empty:
		print("Trades: 0")
		return
	r = trades["r_multiple"]
	wins = r > 0
	print(f"Trades: {len(trades)} (longs {int((trades['side'] == 'LONG').sum())}, "
		f"shorts {int((trades['side'] == 'SHORT').sum())}); "
		f"still open at end of data: {int((trades['exit_reason'] == 'end of data').sum())}")
	print(f"Win rate: {wins.mean() * 100:.1f}%; average win {r[wins].mean() if wins.any() else 0:.2f}R; "
		f"average loss {r[~wins].mean() if (~wins).any() else 0:.2f}R")
	print(f"Expectancy: {r.mean():.2f}R per trade; best {r.max():.2f}R; worst {r.min():.2f}R")
	print(f"Total P&L (excludes brokerage and taxes): {trades['net_p&l'].sum():.2f}")


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--symbol", nargs="+", help="NSE trading symbols, for example INFY TCS")
	parser.add_argument("--symbols-file", type=Path,
		help="Text/CSV file of symbols (one per line, or a Symbol column), e.g. a Nifty 100 list")
	parser.add_argument("--from-date", type=dt.date.fromisoformat, required=True)
	parser.add_argument("--to-date", type=dt.date.fromisoformat, required=True)
	parser.add_argument("--candles-csv", type=Path, help="Offline daily OHLC CSV (single symbol)")
	parser.add_argument("--quantity", type=int, default=10)
	parser.add_argument("--ema-length", type=int, default=21)
	parser.add_argument("--rsi-length", type=int, default=10)
	parser.add_argument("--rsi-ma-length", type=int, default=10,
		help="Length of the RSI smoothing line, as TradingView's RSI Smoothing (default: 10)")
	parser.add_argument("--rsi-ma-type", choices=["ema", "sma"], default="ema",
		help="Type of the RSI smoothing line (default: ema)")
	parser.add_argument("--rsi-signal", choices=["rsi", "ma"], default="rsi",
		help="Which line must reach the oversold/overbought level: the RSI or its SMA")
	parser.add_argument("--oversold", type=float, default=10)
	parser.add_argument("--overbought", type=float, default=90)
	parser.add_argument("--gap-basis", choices=["range", "close"], default="range",
		help="range: open beyond previous high/low; close: open beyond previous close")
	parser.add_argument("--exit-mode", choices=["cross-back", "reversion"], default="cross-back",
		help="cross-back: after price closes beyond the EMA, exit when it closes back across; "
			"reversion: exit on the first close beyond the EMA")
	parser.add_argument("--trades-output", type=Path, default=Path("breakaway_gap.trades.csv"))
	parser.add_argument("--signals-output", type=Path, default=Path("breakaway_gap.signals.csv"))
	parser.add_argument("--summary-output", type=Path, default=Path("breakaway_gap.summary.csv"),
		help="Per-symbol results, best average R first")
	parser.add_argument("--refresh-token", action="store_true")
	args = parser.parse_args()
	if args.from_date > args.to_date:
		parser.error("--from-date must be on or before --to-date")
	if min(args.quantity, args.ema_length, args.rsi_length, args.rsi_ma_length) <= 0:
		parser.error("quantity, ema-length, rsi-length and rsi-ma-length must be greater than zero")
	if args.oversold >= args.overbought:
		parser.error("--oversold must be below --overbought")
	if args.candles_csv and args.symbol and len(args.symbol) > 1:
		parser.error("--candles-csv supports a single symbol")
	if not args.candles_csv and not args.symbol and not args.symbols_file:
		parser.error("provide --symbol, --symbols-file or --candles-csv")
	try:
		symbols = [symbol.upper() for symbol in args.symbol or []]
		if args.symbols_file:
			symbols += load_symbols(args.symbols_file)
		symbols = list(dict.fromkeys(symbols)) or [args.candles_csv.stem.upper()]
		if args.candles_csv and len(symbols) > 1:
			parser.error("--candles-csv supports a single symbol")
		kite = None if args.candles_csv else KiteApp(
			enctoken=load_token(refresh=args.refresh_token))
		trade_frames, signal_frames, tested, skipped = [], [], [], []
		for number, symbol in enumerate(symbols, 1):
			try:
				candles = pd.read_csv(args.candles_csv) if args.candles_csv else (
					download_daily_candles(kite, symbol, args.from_date, args.to_date))
				days = clean_daily_candles(candles, args.to_date)
			except (ValueError, requests.RequestException) as error:
				response = getattr(error, "response", None)
				status = response.status_code if response is not None else None
				if len(symbols) == 1 or status in {401, 403}:
					raise
				print(f"[{number}/{len(symbols)}] Skipping {symbol}: {error}")
				skipped.append(symbol)
				continue
			days = add_indicators(
				days, args.ema_length, args.rsi_length, args.rsi_ma_length, args.rsi_ma_type)
			days = find_signals(
				days, args.oversold, args.overbought, args.gap_basis, args.rsi_signal)
			symbol_trades = simulate_trades(
				days, symbol, args.from_date, args.quantity, args.exit_mode)
			print(f"[{number}/{len(symbols)}] {symbol}: {len(symbol_trades)} trades")
			trade_frames.append(symbol_trades)
			tested.append(symbol)
			in_range = days[days["date"] >= args.from_date].copy()
			in_range.insert(0, "symbol", symbol)
			signal_frames.append(in_range)
		if not trade_frames:
			raise ValueError("No symbol produced usable candles")
		trades = pd.concat(trade_frames, ignore_index=True)
		signals = pd.concat(signal_frames, ignore_index=True)
		summary = summarize_by_symbol(trades, tested)
		trades.to_csv(args.trades_output, index=False)
		signals.to_csv(args.signals_output, index=False)
		summary.to_csv(args.summary_output, index=False)
	except requests.HTTPError as error:
		status = error.response.status_code if error.response is not None else "unknown"
		parser.error(f"Kite HTTP {status}; check session validity and historical-data access. "
			"Use --refresh-token to replace an expired token, or --candles-csv for offline data.")
	except (ValueError, OSError, requests.RequestException) as error:
		parser.error(str(error))
	print(f"Symbols tested: {len(tested)}; skipped: {len(skipped)}"
		+ (f" ({', '.join(skipped)})" if skipped else ""))
	print(f"Daily candles exported: {len(signals)}; CSV: {args.signals_output}")
	print(f"Trades exported: {len(trades)}; CSV: {args.trades_output}")
	print(f"Per-symbol summary: {args.summary_output}")
	print_summary(trades)


if __name__ == "__main__":
	main()
