"""Alpaca historical option-chain reconstructor — the engine for backtesting.

The live `services.option_chain` feeds (RH / CBOE / yfinance) only know TODAY.
A backtest needs the chain as it stood on a PAST date, which none of them give.
Alpaca's market-data API does, but not in one shot: `get_option_chain` is a
*current* snapshot too. So we reconstruct a historical chain in two steps:

  1. LIST the contracts that existed for the underlying, filtered to an expiry
     window (TradingClient.get_option_contracts). The OCC symbol encodes
     strike / type / expiry, so the universe is exact.
  2. PULL daily bars (get_option_bars) covering the as-of date and take each
     contract's close on (or just before) that date — that's the option's price
     on the backtest day, plus volume / vwap.

We also pull the UNDERLYING's close on the as-of date (stock bars) so strikes
have moneyness context and we can centre the chain on the money.

Historical bars are immutable, so we cache hard. Data history starts ~Feb 2024.
Greeks/IV/OI are NOT in daily bars — this returns price + volume; greeks can be
modelled later (Black-Scholes) if a backtest needs them.

Returns one DataFrame:
  ticker · as_of · expiry · dte · type · strike · close · open · high · low ·
  volume · trade_count · vwap · underlying · moneyness · source
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from services.cache import cached

# Historical data never changes → cache for a day.
_TTL = 86_400


# ── credentials ──────────────────────────────────────────────────────────────
def _keys() -> tuple[str, str]:
    a = st.secrets["alpaca"]["mt"]
    return a["api_key"], a["secret_key"]


def available() -> bool:
    try:
        k, s = _keys()
        return bool(k and s)
    except Exception:
        return False


# ── clients (lazy — alpaca-py is a heavy import) ─────────────────────────────
def _trading_client():
    from alpaca.trading.client import TradingClient
    k, s = _keys()
    return TradingClient(api_key=k, secret_key=s, paper=True)


def _option_client():
    from alpaca.data.historical.option import OptionHistoricalDataClient
    k, s = _keys()
    return OptionHistoricalDataClient(api_key=k, secret_key=s)


def _stock_client():
    from alpaca.data.historical.stock import StockHistoricalDataClient
    k, s = _keys()
    return StockHistoricalDataClient(api_key=k, secret_key=s)


# ── underlying close on/just-before the as-of date ───────────────────────────
@cached(_TTL)
def underlying_close(ticker: str, as_of: date) -> float:
    """The stock's close on the as-of trading day (latest bar ≤ as_of)."""
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame
    try:
        req = StockBarsRequest(symbol_or_symbols=ticker.upper(),
                               start=as_of - timedelta(days=6),
                               end=as_of + timedelta(days=1),
                               timeframe=TimeFrame.Day)
        df = _stock_client().get_stock_bars(req).df
        if df is None or not len(df):
            return 0.0
        df = df.reset_index()
        df["d"] = pd.to_datetime(df["timestamp"]).dt.date
        df = df[df["d"] <= as_of]
        return float(df.iloc[-1]["close"]) if len(df) else 0.0
    except Exception:
        return 0.0


# ── the historical chain ─────────────────────────────────────────────────────
@cached(_TTL)
def historical_chain(ticker: str, as_of: date, max_dte: int = 45,
                     band: float = 0.30, opt_type: str = "all") -> pd.DataFrame:
    """Reconstruct `ticker`'s option chain as it stood on `as_of`.

    • Expiries from as_of out to `as_of + max_dte` days.
    • Strikes within ±`band` of the underlying's close (keeps it near the money
      and the bar request small). band ≤ 0 means no strike filter.
    • `opt_type` ∈ {"all","call","put"}.
    """
    ticker = ticker.upper().strip()
    cols = ["ticker", "as_of", "expiry", "dte", "type", "strike", "close",
            "open", "high", "low", "volume", "trade_count", "vwap",
            "underlying", "moneyness", "source"]
    empty = pd.DataFrame(columns=cols)

    from alpaca.trading.requests import GetOptionContractsRequest
    from alpaca.data.requests import OptionBarsRequest
    from alpaca.data.timeframe import TimeFrame

    spot = underlying_close(ticker, as_of)

    # 1 ── contract universe for the expiry window ----------------------------
    try:
        tc = _trading_client()
        contracts, token = [], None
        for _ in range(6):                       # paginate (1000/pg); cap at 6k
            req = GetOptionContractsRequest(
                underlying_symbols=[ticker],
                expiration_date_gte=as_of,
                expiration_date_lte=as_of + timedelta(days=max_dte),
                limit=1000, page_token=token)
            res = tc.get_option_contracts(req)
            batch = res.option_contracts or []
            contracts.extend(batch)
            token = getattr(res, "next_page_token", None)
            if not token or not batch:
                break
    except Exception as e:
        st.session_state["_alpaca_err"] = f"contracts: {type(e).__name__}: {e}"
        return empty

    if not contracts:
        return empty

    # parse + strike/type filter
    meta: dict[str, dict] = {}
    for ct in contracts:
        try:
            k = float(ct.strike_price)
            t = (getattr(ct.type, "value", None) or str(ct.type)).lower()
            t = "call" if "call" in t or t == "c" else "put"
            if opt_type != "all" and t != opt_type:
                continue
            if band and band > 0 and spot > 0 and abs(k - spot) / spot > band:
                continue
            meta[ct.symbol] = {"strike": k, "type": t,
                               "expiry": ct.expiration_date}
        except Exception:
            continue
    if not meta:
        return empty

    # 2 ── daily bars covering the as-of date ---------------------------------
    syms = list(meta.keys())
    frames = []
    try:
        od = _option_client()
        for i in range(0, len(syms), 200):        # chunk to keep requests sane
            chunk = syms[i:i + 200]
            req = OptionBarsRequest(symbol_or_symbols=chunk,
                                    start=as_of - timedelta(days=5),
                                    end=as_of + timedelta(days=1),
                                    timeframe=TimeFrame.Day)
            df = od.get_option_bars(req).df
            if df is not None and len(df):
                frames.append(df.reset_index())
    except Exception as e:
        st.session_state["_alpaca_err"] = f"bars: {type(e).__name__}: {e}"
        return empty

    if not frames:
        return empty

    bars = pd.concat(frames, ignore_index=True)
    bars["d"] = pd.to_datetime(bars["timestamp"]).dt.date
    bars = bars[bars["d"] <= as_of]
    if not len(bars):
        return empty
    # latest bar ≤ as_of per contract (so a thin name still shows its last print)
    bars = bars.sort_values("d").groupby("symbol", as_index=False).last()

    rows = []
    for _, b in bars.iterrows():
        m = meta.get(b["symbol"])
        if not m:
            continue
        exp = m["expiry"]
        rows.append({
            "ticker": ticker, "as_of": as_of, "expiry": exp,
            "dte": (exp - as_of).days, "type": m["type"], "strike": m["strike"],
            "close": float(b.get("close", 0) or 0), "open": float(b.get("open", 0) or 0),
            "high": float(b.get("high", 0) or 0), "low": float(b.get("low", 0) or 0),
            "volume": float(b.get("volume", 0) or 0),
            "trade_count": float(b.get("trade_count", 0) or 0),
            "vwap": float(b.get("vwap", 0) or 0),
            "underlying": spot,
            "moneyness": (m["strike"] - spot) / spot if spot else 0.0,
            "source": "alpaca",
        })
    out = pd.DataFrame(rows, columns=cols)
    return out.sort_values(["expiry", "type", "strike"]).reset_index(drop=True)
