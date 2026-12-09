import datetime as dt
from pathlib import Path
import pandas as pd
from kite_trade import KiteApp


STOCKS_FILE = Path(__file__).with_name("stocks.txt")
TOKEN_FILE = Path(__file__).with_name("zerodha.enctoken")
CANDLES_FILE = Path(__file__).with_name("EMA_RSI_candles.xlsx")
EMA_PERIOD = 21
RSI_PERIOD = 10
RSI_MA_PERIOD = 21
OVERBOUGHT = 90
OVERSOLD = 10
CANDLE_INTERVAL = "5minute"


def calculate_ema_rsi(
    close: pd.Series,
    ema_period: int = EMA_PERIOD,
    rsi_period: int = RSI_PERIOD,
) -> pd.Series:
    """Calculate Wilder RSI of the close-price EMA."""
    ema = close.ewm(span=ema_period, adjust=False).mean()
    change = ema.diff()
    gains = change.clip(lower=0)
    losses = -change.clip(upper=0)

    average_gain = gains.ewm(
        alpha=1 / rsi_period, min_periods=rsi_period, adjust=False
    ).mean()
    average_loss = losses.ewm(
        alpha=1 / rsi_period, min_periods=rsi_period, adjust=False
    ).mean()

    relative_strength = average_gain / average_loss
    rsi = 100 - (100 / (1 + relative_strength))
    rsi = rsi.mask((average_loss == 0) & (average_gain > 0), 100)
    rsi = rsi.mask((average_loss == 0) & (average_gain == 0), 50)
    return rsi


def read_symbols(path: Path) -> list[str]:
    return [
        line.strip().upper()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def scan_stocks(symbols: list[str], kite: KiteApp) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    overbought = []
    oversold = []
    candle_frames = []
    end = dt.datetime.now()
    start = end - dt.timedelta(days=60)
    print(f"Scanning stocks from {start} to {end}")

    for symbol in symbols:
        try:
            instruments = kite.instruments("NSE", symbol)
            print(f"Scanning {symbol}...")
            if not instruments:
                print(f"{symbol}: NSE instrument not found")
                continue

            candles = kite.historical_data(
                instruments[0]["instrument_token"], start, end, CANDLE_INTERVAL
            )
            if not candles:
                print(f"{symbol}: no 5-minute history returned")
                continue

            candle_frame = pd.DataFrame(candles)
            candle_frame.insert(0, "symbol", symbol)
            candle_frames.append(candle_frame)

            close = pd.to_numeric(candle_frame["close"], errors="coerce").dropna()
            rsi = calculate_ema_rsi(close)
            rsi_based_ma = rsi.ewm(
                span=RSI_MA_PERIOD, adjust=False, min_periods=RSI_MA_PERIOD
            ).mean()
            candle_frame["rsi"] = rsi
            candle_frame["rsi_based_ma"] = rsi_based_ma
            valid_rsi = rsi.dropna()
            if valid_rsi.empty:
                print(f"{symbol}: not enough history to calculate RSI")
                continue

            latest_rsi = float(valid_rsi.iloc[-1])
            if latest_rsi >= OVERBOUGHT:
                overbought.append((symbol, latest_rsi))
            elif latest_rsi <= OVERSOLD:
                oversold.append((symbol, latest_rsi))

            print(f"{symbol}: latest RSI = {latest_rsi:.2f}.. RSI-based MA = {rsi_based_ma.iloc[-1]:.2f}")
        except Exception as error:
            print(f"{symbol}: scan failed ({error})")

    if candle_frames:
        pd.concat(candle_frames, ignore_index=True).to_excel(
            CANDLES_FILE, index=False, sheet_name="Candles"
        )
        print(f"Saved 5-minute candles to {CANDLES_FILE}")
    else:
        print("No candles to save")

    return overbought, oversold


def main() -> None:
    if not STOCKS_FILE.exists():
        raise SystemExit(
            f"Stock list not found: {STOCKS_FILE}. Add one NSE trading symbol per line."
        )
    if not TOKEN_FILE.exists():
        raise SystemExit(f"Zerodha enctoken file not found: {TOKEN_FILE}")

    symbols = read_symbols(STOCKS_FILE)
    if not symbols:
        raise SystemExit(f"No stock symbols found in {STOCKS_FILE}")

    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        raise SystemExit(f"Zerodha enctoken file is empty: {TOKEN_FILE}")

    overbought, oversold = scan_stocks(symbols, KiteApp(enctoken=token))

    print(f"\nOverbought (RSI >= {OVERBOUGHT}):")
    for symbol, value in overbought:
        print(f"{symbol}: {value:.2f}")
    if not overbought:
        print("None")

    print(f"\nOversold (RSI <= {OVERSOLD}):")
    for symbol, value in oversold:
        print(f"{symbol}: {value:.2f}")
    if not oversold:
        print("None")


if __name__ == "__main__":
    main()