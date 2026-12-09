"""Live Nifty 500 gainers and losers from the NSE heatmap feed."""

import datetime as dt
import math
from typing import TypedDict

import requests
from flask import Blueprint, current_app, jsonify, render_template


NSE_URL = "https://www.nseindia.in/api/heatmap-symbols"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
nifty500 = Blueprint("nifty500", __name__)


class Quote(TypedDict):
    symbol: str
    change_percent: float
    last_price: float
    updated_at: str


def rank_stocks(payload: object) -> tuple[list[Quote], list[Quote]]:
    if not isinstance(payload, list):
        raise ValueError("Expected an NSE heatmap array")
    rows: list[Quote] = []
    seen: set[str] = set()
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError("Invalid NSE stock record")
        symbol = item.get("symbol")
        updated_at = item.get("lastUpdatedTime")
        if not isinstance(symbol, str) or not symbol.strip() or symbol in seen:
            raise ValueError("Missing or duplicate NSE symbol")
        if not isinstance(updated_at, str) or not updated_at.strip():
            raise ValueError("Missing NSE quote timestamp")
        try:
            change = float(item["pChange"])
            price = float(item["lastPrice"])
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise ValueError("Invalid NSE price or percentage change") from error
        if not math.isfinite(change) or not math.isfinite(price) or price <= 0:
            raise ValueError("Invalid NSE price or percentage change")
        seen.add(symbol)
        rows.append({
            "symbol": symbol,
            "change_percent": change,
            "last_price": price,
            "updated_at": updated_at,
        })
    gainers = sorted(
        (row for row in rows if row["change_percent"] > 0),
        key=lambda row: (-row["change_percent"], row["symbol"]),
    )[:10]
    losers = sorted(
        (row for row in rows if row["change_percent"] < 0),
        key=lambda row: (row["change_percent"], row["symbol"]),
    )[:10]
    return gainers, losers


def top_gainers(payload: object) -> list[Quote]:
    return rank_stocks(payload)[0]


@nifty500.get("/nifty500")
def page():
    return render_template("Nifty500.html")


@nifty500.get("/api/nifty500")
def data():
    try:
        with requests.Session() as session:
            session.headers.update({
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/json",
                "Referer": "https://www.nseindia.in/",
            })
            response = session.get(
                NSE_URL,
                params={"type": "Broad Market Indices", "indices": "NIFTY 500"},
                timeout=20,
            )
            response.raise_for_status()
            rows, losers = rank_stocks(response.json())
    except requests.RequestException as error:
        current_app.logger.warning("NSE heatmap request failed (%s)", type(error).__name__)
        return jsonify(error="Could not retrieve the NSE feed. Retrying in one minute."), 502
    except ValueError:
        current_app.logger.warning("NSE heatmap returned an invalid response")
        return jsonify(error="NSE returned invalid quote data. Retrying in one minute."), 502
    result = jsonify(
        rows=rows,
        losers=losers,
        fetched_at=dt.datetime.now(IST).isoformat(),
    )
    result.headers["Cache-Control"] = "no-store"
    return result
