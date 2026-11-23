"""RH real-time quote helper for BOT.
Replaces Yahoo yfinance calls. Uses existing WheelEngine RH credentials.

Usage:
    from rh_quote import get_price, get_prices
    px = get_price('CRDO')          # single ticker
    pxs = get_prices(['CRDO','COIN'])  # batch
"""
from __future__ import annotations
import tomllib
from pathlib import Path

_LOGGED_IN = False
_SECRETS_PATH = Path("/Users/jigarpatel/Documents/StreamLitApp/JPCapital&Trade/.streamlit/secrets.toml")


def _ensure_login():
    global _LOGGED_IN
    if _LOGGED_IN:
        return
    import robin_stocks.robinhood as rh
    with open(_SECRETS_PATH, "rb") as f:
        cfg = tomllib.load(f).get("robinhood", {})
    rh.login(cfg["username"], cfg["password"], store_session=True, expiresIn=86400)
    _LOGGED_IN = True


def get_price(ticker: str) -> float | None:
    """Real-time price from RH. Returns None on error."""
    import robin_stocks.robinhood as rh
    _ensure_login()
    try:
        px = rh.get_latest_price(ticker)
        return float(px[0]) if px else None
    except Exception:
        return None


def get_prices(tickers: list[str]) -> dict[str, float | None]:
    """Batch quote fetch. Returns {ticker: price}."""
    import robin_stocks.robinhood as rh
    _ensure_login()
    try:
        pxs = rh.get_latest_price(tickers)
        return {t: (float(p) if p else None) for t, p in zip(tickers, pxs)}
    except Exception:
        return {t: None for t in tickers}


def get_option_chain(ticker: str, expiry: str, strike: float, opt_type: str = "put") -> dict | None:
    """Real-time option chain data from RH.
    expiry: 'YYYY-MM-DD', opt_type: 'put' or 'call'
    Returns dict with bid/ask/mark/delta/iv/oi/volume, or None.
    """
    import robin_stocks.robinhood as rh
    _ensure_login()
    try:
        data = rh.find_options_by_expiration_and_strike(
            ticker, expiry, str(strike), optionType=opt_type
        )
        if not data:
            return None
        o = data[0]
        return {
            "bid": float(o.get("bid_price") or 0),
            "ask": float(o.get("ask_price") or 0),
            "mark": float(o.get("mark_price") or 0),
            "delta": float(o.get("delta") or 0),
            "iv": float(o.get("implied_volatility") or 0),
            "oi": int(o.get("open_interest") or 0),
            "volume": int(o.get("volume") or 0),
        }
    except Exception:
        return None


if __name__ == "__main__":
    # Quick sanity check
    tickers = ["CRDO", "COIN", "AMZN", "GLW", "CLS"]
    print("RH live quotes:")
    for t, p in get_prices(tickers).items():
        print(f"  {t:<6} ${p:.2f}" if p else f"  {t:<6} ERR")
