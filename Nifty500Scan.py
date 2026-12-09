"""Nifty 500 scanner for Index.py; also runnable standalone on port 5003."""

import datetime as dt
import math
import time
from pathlib import Path
from typing import Any, TypedDict

import requests
from flask import Blueprint, Flask, current_app, render_template, request

from EMA_RSI_Script import read_symbols
from VWAP_Scan import CANDLE_INTERVAL, IST, LOOKBACK_DAYS, TOKEN_FILE as VWAP_TOKEN_FILE
from kite_trade import KiteApp


STOCKS_FILE = Path(__file__).with_name("Nifty500Stocks.txt")
TOKEN_FILE = Path(__file__).with_name("zerodha.enctoken.txt")
RESULT_LIMIT = 10
app = Flask(__name__)
nifty500_scan = Blueprint("nifty500_scan", __name__)


class ScanRow(TypedDict):
    symbol: str
    previous_close: float
    open_price: float
    gap: float
    gap_percent: float
    ltp: float
    change_percent: float


def candle_time(candle: dict[str, Any]) -> dt.datetime:
    timestamp = dt.datetime.fromisoformat(candle["date"])
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=IST)
    return timestamp.astimezone(IST)


def scan_stocks(
    symbols: list[str], kite: KiteApp, now: dt.datetime
) -> tuple[list[ScanRow], list[ScanRow], list[str]]:
    session_day = now.date()
    session_start = now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    end = now.replace(tzinfo=None)
    lookback_start = session_start - dt.timedelta(days=LOOKBACK_DAYS)
    rows: list[ScanRow] = []
    skipped: list[str] = []

    def history(instrument_token: int, start: dt.datetime, interval: str):
        time.sleep(0.35)  # Keep historical requests under Kite's three-per-second limit.
        return kite.historical_data(instrument_token, start, end, interval)

    for symbol in symbols:
        instruments = kite.instruments("NSE", symbol)
        if not instruments:
            skipped.append(f"{symbol}: NSE instrument not found")
            continue

        instrument_token = instruments[0]["instrument_token"]
        daily = history(instrument_token, lookback_start, "day")
        intraday = history(instrument_token, session_start, CANDLE_INTERVAL)
        try:
            daily_by_date = {candle_time(candle).date(): candle for candle in daily}
            today_daily = daily_by_date.get(session_day)
            previous = max(
                (day for day in daily_by_date if day < session_day),
                default=None,
            )
            if previous is None or today_daily is None:
                skipped.append(f"{symbol}: missing previous or current daily candle")
                continue
            today = sorted(
                ((timestamp, candle) for candle in intraday
                 if (timestamp := candle_time(candle)).date() == session_day and timestamp <= now),
                key=lambda item: item[0],
            )
            if not today:
                skipped.append(f"{symbol}: missing today's intraday candles")
                continue
            previous_close = float(daily_by_date[previous]["close"])
            open_price = float(today_daily["open"])
            ltp = float(today[-1][1]["close"])
            if not all(math.isfinite(price) and price > 0
                       for price in (previous_close, open_price, ltp)):
                raise ValueError("Invalid price")
        except (KeyError, TypeError, ValueError, OverflowError):
            skipped.append(f"{symbol}: invalid candle data")
            continue

        gap = open_price - previous_close
        rows.append({
            "symbol": symbol,
            "previous_close": previous_close,
            "open_price": open_price,
            "gap": gap,
            "gap_percent": gap / previous_close * 100,
            "ltp": ltp,
            "change_percent": (ltp - previous_close) / previous_close * 100,
        })

    gainers = sorted(
        (row for row in rows if row["change_percent"] > 0),
        key=lambda row: (-row["change_percent"], row["symbol"]),
    )[:RESULT_LIMIT]
    losers = sorted(
        (row for row in rows if row["change_percent"] < 0),
        key=lambda row: (row["change_percent"], row["symbol"]),
    )[:RESULT_LIMIT]
    return gainers, losers, skipped


@app.route("/", methods=["GET", "POST"])
@nifty500_scan.route("/nifty500-scan", methods=["GET", "POST"])
def scan_page():
    if request.method == "GET":
        return render_template("Nifty500_Scan.html")

    started_at = time.perf_counter()

    def completed_page(status=200, **details):
        minutes, seconds = divmod(round(time.perf_counter() - started_at, 2), 60)
        return render_template(
            "Nifty500_Scan.html",
            completed_at=dt.datetime.now(IST).strftime("%d %b %Y, %H:%M:%S IST"),
            execution_time=f"{int(minutes)}m {seconds:05.2f}s",
            **details,
        ), status

    try:
        symbols = list(dict.fromkeys(read_symbols(STOCKS_FILE)))
    except (OSError, UnicodeError):
        return completed_page(400, error=f"Could not read {STOCKS_FILE.name}.")
    if not symbols:
        return completed_page(400, error=f"No symbols found in {STOCKS_FILE.name}.")

    token_file = TOKEN_FILE if TOKEN_FILE.exists() else VWAP_TOKEN_FILE
    try:
        token = token_file.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError):
        return completed_page(400, error=f"Could not read {token_file.name}.")
    if not token:
        return completed_page(400, error=f"{token_file.name} is empty.")

    try:
        kite = KiteApp(enctoken=token)
        with kite.session:
            gainers, losers, skipped = scan_stocks(symbols, kite, dt.datetime.now(IST))
    except requests.HTTPError as error:
        code = error.response.status_code if error.response is not None else None
        status = f" (HTTP {code})" if code else ""
        current_app.logger.warning("Nifty 500 historical data request failed%s", status)
        if code == 429:
            advice = "Wait a few seconds before trying again."
        else:
            advice = f"Check your Kite session and {token_file.name}."
        return completed_page(502, error=f"Kite historical data request failed{status}. {advice}")
    except (requests.RequestException, RuntimeError) as error:
        current_app.logger.warning("Nifty 500 historical scan failed (%s)", type(error).__name__)
        return completed_page(502, error="Could not retrieve historical data from Kite.")

    return completed_page(gainers=gainers, losers=losers, total=len(symbols), skipped=skipped)


if __name__ == "__main__":
    app.run(port=5003, threaded=False)
