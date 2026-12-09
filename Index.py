import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import datetime
import json
from pathlib import Path
import pandas as pd
from flask import *
from equity import Equity
from equity_state import data1
import equity_state as _state
from kite_trade import KiteApp
from Nifty500Scan import nifty500_scan
from Nifty500 import nifty500
from VWAP_Scan import vwap_scan
from EMA_RSI_Script import (
    CANDLE_INTERVAL,
    EMA_PERIOD,
    RSI_MA_PERIOD,
    RSI_PERIOD,
    calculate_ema_rsi,
    read_symbols,
)

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30), name="IST")
STOCKS_FILE = Path(__file__).with_name("stocks.txt")
TOKEN_FILE = Path(__file__).with_name("zerodha.enctoken")
RSI_MA_BANDS = {"low": (8, 12), "high": (88, 92)}

app = Flask(__name__)
app.register_blueprint(vwap_scan)
app.register_blueprint(nifty500_scan)
app.register_blueprint(nifty500)

@app.route('/')
def index():
    return render_template('Index.html')

@app.route('/rsi-scan')
def rsi_scan_page():
    return render_template('RSI_Scan.html', bands=RSI_MA_BANDS)

@app.route('/api/rsi-scan', methods=['POST'])
def rsi_scan_data():
    if not TOKEN_FILE.exists():
        return jsonify({"error": f"Enctoken file not found: {TOKEN_FILE.name}"}), 400
    if not STOCKS_FILE.exists():
        return jsonify({"error": f"Stock list not found: {STOCKS_FILE.name}"}), 400

    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    symbols = read_symbols(STOCKS_FILE)
    if not token:
        return jsonify({"error": "Enctoken file is empty"}), 400
    if not symbols:
        return jsonify({"error": "No stock symbols found in stocks.txt"}), 400

    kite = KiteApp(enctoken=token)
    now = datetime.datetime.now(IST)
    end = now.replace(tzinfo=None)
    start = end - datetime.timedelta(days=60)
    rows = []
    errors = []

    for symbol in symbols:
        try:
            instruments = kite.instruments("NSE", symbol)
            if not instruments:
                errors.append(f"{symbol}: NSE instrument not found")
                continue

            instrument_token = instruments[0]["instrument_token"]
            candles = kite.historical_data(instrument_token, start, end, CANDLE_INTERVAL)
            if not candles:
                errors.append(f"{symbol}: no {CANDLE_INTERVAL} history returned")
                continue

            frame = pd.DataFrame(candles)
            frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
            frame = frame.dropna(subset=["close"]).reset_index(drop=True)
            rsi = calculate_ema_rsi(frame["close"])
            rsi_ma = rsi.ewm(
                span=RSI_MA_PERIOD, adjust=False, min_periods=RSI_MA_PERIOD
            ).mean()
            valid_rsi = rsi.dropna()
            if valid_rsi.empty:
                errors.append(f"{symbol}: not enough history to calculate RSI")
                continue

            latest_rsi = float(valid_rsi.iloc[-1])
            if pd.isna(rsi_ma.iloc[-1]):
                errors.append(f"{symbol}: not enough history to calculate RSI-based MA")
                continue
            latest_rsi_ma = float(rsi_ma.iloc[-1])
            band = next(
                (name for name, (lower, upper) in RSI_MA_BANDS.items()
                 if lower < latest_rsi_ma < upper),
                None,
            )
            if band is None:
                continue

            daily = kite.historical_data(instrument_token, start, end, "day")
            if not daily:
                errors.append(f"{symbol}: no daily history returned for previous close")
                continue

            daily_frame = pd.DataFrame(daily)
            daily_frame["close"] = pd.to_numeric(daily_frame["close"], errors="coerce")
            daily_frame = daily_frame.dropna(subset=["close"])
            dates = pd.to_datetime(daily_frame["date"], errors="coerce", utc=True)
            local_dates = dates.dt.tz_convert("Asia/Kolkata").dt.date
            previous_sessions = daily_frame.loc[local_dates < now.date()]
            if previous_sessions.empty:
                errors.append(f"{symbol}: no previous session close available")
                continue
            previous_close = float(previous_sessions["close"].iloc[-1])

            current_price = float(frame["close"].iloc[-1])
            gap = current_price - previous_close
            gap_percent = gap / previous_close * 100 if previous_close else None
            history = [round(float(value), 2) for value in valid_rsi.tail(20).iloc[::-1]]
            rows.append({
                "symbol": symbol,
                "band": band,
                "history": history,
                "rsi": latest_rsi,
                "rsi_based_ma": latest_rsi_ma,
                "current_price": current_price,
                "previous_close": previous_close,
                "gap": gap,
                "gap_percent": gap_percent,
            })
        except Exception as error:
            errors.append(f"{symbol}: scan failed ({error})")

    return jsonify({
        "scan_time": now.strftime("%Y-%m-%d %I:%M:%S %p IST"),
        "settings": {
            "candle_interval": CANDLE_INTERVAL,
            "ema_period": EMA_PERIOD,
            "rsi_period": RSI_PERIOD,
            "rsi_ma_period": RSI_MA_PERIOD,
            "rsi_ma_bands": RSI_MA_BANDS,
        },
        "totals": {
            name: sum(row["band"] == name for row in rows)
            for name in RSI_MA_BANDS
        },
        "rows": rows,
        "errors": errors,
    })

@app.route('/getDataEQ2', methods=['POST'])
def mainMethod():
    global payload
    payload = request.get_json(force=False, silent=True)
    print('Received data:', json.dumps(payload))

    if payload is None:
        return json.dumps({"error": "invalid or missing JSON payload"})

    data1["stock"]["stockName"] = payload.get('stock')
    data1["common"]["plannedQuantity"] = int(payload.get('quantity'))
    data1["stock"]["superTrend"] = payload.get('sprTrend')
    data1["stock"]["stoploss"] = -abs(int(payload.get('stoploss')))

    equity = Equity()
    if _state.enctoken == "" and payload.get('encToken'):
        equity.setEnctoken(payload.get('encToken'))
        print('SET ENCTOKEN ONE TIME')

    try:                        
        equity.setAllData() 
        now_ist = datetime.datetime.now(IST)
        data1["common"]["dateTime"] = now_ist.strftime("%Y-%m-%d %I:%M:%S %p")
        data1["common"]["message"] = ""
        data1["common"]["transactionType"] = ""

        # Trading flag is TRUE only during market hours and when stop-loss is not hit.
        current_time = now_ist.time()
        exit_time = datetime.time(15, 10)  # 3:10 PM
        enter_time = datetime.time(9, 15)  # 9:15 AM

        stop_loss_triggered = data1["common"]["currentPnl"] < data1["stock"]["stoploss"]
        is_market_hours = enter_time <= current_time < exit_time
        trade_flag = is_market_hours and not stop_loss_triggered

        # Keep existing behavior: StopAlgo=True means do not trade.
        data1["StopAlgo"] = not trade_flag
        time_exit_triggered = current_time >= exit_time
        time_entry_triggered = current_time < enter_time

        print("trend Info:", data1["trendInfo"])
        print(f"Flags - Trade: {trade_flag}, Stop Loss: {stop_loss_triggered}, Time Exit: {time_exit_triggered}, Time Entry: {time_entry_triggered}")
        if data1["StopAlgo"]:
            if stop_loss_triggered:
                exit_reason = "Stop Loss Reached"
            elif time_exit_triggered:
                exit_reason = "3:10 PM - Market Exit Time"
            elif time_entry_triggered:
                exit_reason = "Before 9:15 AM - Market Not Open"
            else:
                exit_reason = "Position Active / Still Trading"  
            data1["exit_reason"] = exit_reason       
            if data1["common"]["availableQuantity"] != 0:
                if data1["common"]["availableQuantity"] > 0:
                    equity.placeOrder("SELL")
                    data1["common"]["transactionType"] = "SELL"
                    data1["common"]["message"] = f"{exit_reason} - Closing Long Position"
                else:
                    equity.placeOrder("BUY")
                    data1["common"]["transactionType"] = "BUY"
                    data1["common"]["message"] = f"{exit_reason} - Closing Short Position"

        # use decide_action to centralize decision logic
        if not data1["StopAlgo"]:
            decision = equity.decide_action()
        else:
            decision = None
        print('Decision:', decision)
        if decision:
            # place order according to decision
            if decision.get("reverse"):
                # additionalQty will add plannedQuantity (keeps existing placeOrder signature)  
                equity.placeOrder(decision["action"], additionalQty=data1["common"]["plannedQuantity"])                
            else:
                equity.placeOrder(decision["action"])                

            data1["trendInfo"]["previousT"] = data1["trendInfo"]["currentT"]
            data1["common"]["message"] = f"{decision['action']} Order Placed ({decision.get('reason')})"
            data1["common"]["transactionType"] = decision["action"]
        else:
            data1["common"]["message"] = "No action (no confirmed signal or insufficient state)"
            print("No Trend Change or insufficient confirmation")
    except Exception as inst:
        print(type(inst))    # the exception type
        print(inst.args)     # arguments stored in .args
        print(inst)          # __str__ allows args to be printed directly,
    finally:        
        print("------------------------------------------------------------")
        report = {"dateTime": data1["common"]["dateTime"],
                      "stock": data1["stock"]["stockName"],
                      "trend": data1["trendInfo"]["currentT"],
                      "open": data1["trendInfo"]["o"],
                      "high": data1["trendInfo"]["h"],
                      "low": data1["trendInfo"]["l"],
                      "close": data1["trendInfo"]["c"],
                      "average": data1["trendInfo"]["a"],
                      "stopLoss": data1["trendInfo"]["sl"],
                      "transactionType": data1["common"]["transactionType"],
                      "message": data1["common"]["message"],
                      "availableQty": data1["common"]["availableQuantity"],
                      "currentPnl": data1["common"]["currentPnl"],
                      "stopAlgo": data1["StopAlgo"],
                      "exitReason": data1["exit_reason"]
                      }
        equity.writeExcel(report)
        return json.dumps(data1, default=str)

if __name__ == '__main__':    
    app.run(debug=True, port=5002)