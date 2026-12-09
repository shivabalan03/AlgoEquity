"""Scan stocks.txt within 0.5% of session HLC3 VWAP using 5-minute candles."""

import datetime as dt
import math
from pathlib import Path

import pandas as pd
from flask import Blueprint, current_app, jsonify, render_template

from EMA_RSI_Script import read_symbols
from kite_trade import KiteApp


IST = dt.timezone(dt.timedelta(hours=5, minutes=30), name="IST")
STOCKS_FILE = Path(__file__).with_name("stocks.txt")
TOKEN_FILE = Path(__file__).with_name("zerodha.enctoken")
CANDLE_INTERVAL = "5minute"
NEAR_VWAP_PERCENT = 0.5
LOOKBACK_DAYS = 7
vwap_scan = Blueprint("vwap_scan", __name__)


def calculate_vwap(candles: pd.DataFrame) -> pd.DataFrame:
    """Return sorted candles with volume-weighted HLC3, reset each IST session."""
    required = {"date", "high", "low", "close", "volume"}
    missing = required.difference(candles.columns)
    if missing:
        raise ValueError(f"Candles are missing columns: {', '.join(sorted(missing))}")
    frame = candles.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="raise", utc=True).dt.tz_convert(
        "Asia/Kolkata"
    )
    if frame["date"].isna().any():
        raise ValueError("Candle timestamps must not be empty")
    frame = frame.sort_values("date").drop_duplicates("date").reset_index(drop=True)
    for column in ("high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="raise")
        if not frame[column].map(math.isfinite).all():
            raise ValueError(f"{column} must contain finite numbers")
    if (frame["volume"] < 0).any():
        raise ValueError("Volume must not be negative")
    if (frame[["high", "low", "close"]] <= 0).any().any():
        raise ValueError("Prices must be greater than zero")
    if ((frame["high"] < frame["close"]) |
            (frame["low"] > frame["close"]) |
            (frame["high"] < frame["low"])).any():
        raise ValueError("Invalid candle price bounds")

    typical_price = (frame["high"] + frame["low"] + frame["close"]) / 3
    sessions = frame["date"].dt.date
    volume = frame["volume"].groupby(sessions).cumsum().replace(0, float("nan"))
    frame["vwap"] = (typical_price * frame["volume"]).groupby(sessions).cumsum() / volume
    return frame


@vwap_scan.route("/vwap-scan")
def page():
    return render_template(
        "VWAP_Scan.html", distance_percent=NEAR_VWAP_PERCENT, lookback_days=LOOKBACK_DAYS
    )


@vwap_scan.route("/api/vwap-scan", methods=["POST"])
def scan_data():
    if not TOKEN_FILE.exists():
        return jsonify({"error": f"Enctoken file not found: {TOKEN_FILE.name}"}), 400
    if not STOCKS_FILE.exists():
        return jsonify({"error": f"Stock list not found: {STOCKS_FILE.name}"}), 400
    try:
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
        symbols = read_symbols(STOCKS_FILE)
    except (OSError, UnicodeError):
        current_app.logger.exception("Unable to read VWAP scan input files")
        return jsonify({"error": "Unable to read token or stock list file"}), 400
    if not token:
        return jsonify({"error": "Enctoken file is empty"}), 400
    if not symbols:
        return jsonify({"error": "No stock symbols found in stocks.txt"}), 400

    kite = KiteApp(enctoken=token)
    now = dt.datetime.now(IST)
    end = now.replace(tzinfo=None)
    start = (end - dt.timedelta(days=LOOKBACK_DAYS)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    rows = []
    errors = []
    for symbol in symbols:
        try:
            instruments = kite.instruments("NSE", symbol)
            if not instruments:
                errors.append(f"{symbol}: NSE instrument not found")
                continue
            candles = kite.historical_data(
                instruments[0]["instrument_token"], start, end, CANDLE_INTERVAL
            )
            if not candles:
                errors.append(f"{symbol}: no {CANDLE_INTERVAL} history returned")
                continue
            frame = calculate_vwap(pd.DataFrame(candles))
            latest = frame.iloc[-1]
            vwap = float(latest["vwap"])
            if not math.isfinite(vwap) or vwap <= 0:
                errors.append(f"{symbol}: no positive session volume to calculate VWAP")
                continue
            price = float(latest["close"])
            distance = price - vwap
            if abs(distance) > vwap * NEAR_VWAP_PERCENT / 100:
                continue
            rows.append({
                "symbol": symbol,
                "current_price": price,
                "vwap": vwap,
                "distance": distance,
                "distance_percent": distance / vwap * 100,
                "candle_time": latest["date"].strftime("%Y-%m-%d %I:%M %p IST"),
                "session_date": latest["date"].date().isoformat(),
            })
        except Exception as error:
            errors.append(f"{symbol}: scan failed ({error})")

    rows.sort(key=lambda row: abs(row["distance_percent"]))
    return jsonify({
        "scan_time": now.strftime("%Y-%m-%d %I:%M:%S %p IST"),
        "settings": {
            "candle_interval": CANDLE_INTERVAL,
            "distance_percent": NEAR_VWAP_PERCENT,
            "lookback_days": LOOKBACK_DAYS,
        },
        "total_scanned": len(symbols),
        "total_matches": len(rows),
        "rows": rows,
        "errors": errors,
    })
