"""Option-chain loader — the single door for full chains (Price Wall Map).

Robinhood first (the broker's real data), yfinance fallback so the tool degrades
gracefully. Returns one DataFrame:
  ticker · expiry · dte · type · strike · oi · volume · iv · last · spot · source

RH is dormant until login is configured (services.rh) — yfinance serves until then.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date as _date

import pandas as pd
import requests

from services import rh as rh_svc
from services.cache import TTL, cached

# Only price strikes within ±this fraction of spot (RH is one round-trip per
# contract; the walls live near the money so far-OTM strikes add cost, not signal).
_RH_STRIKE_BAND = 0.20


def _safe_int(v, default: int = 0) -> int:
    try:
        if v is None or v != v:      # NaN != NaN
            return default
        return int(v)
    except (TypeError, ValueError):
        return default


def _safe_float(v, default: float = 0.0) -> float:
    try:
        if v is None or v == "":
            return default
        f = float(v)
        return default if f != f else f
    except (TypeError, ValueError):
        return default


@cached(TTL["chain"])
def load_chain(ticker: str, max_dte: int = 90,
               lo_band: float = _RH_STRIKE_BAND, hi_band: float = _RH_STRIKE_BAND,
               cboe_first: bool = False) -> pd.DataFrame:
    """Option chain for `ticker`, expiries within `max_dte` days. A 'source' column
    marks which feed served. Empty only if all fail.

    Feeds, fastest-accurate tradeoff:
      • CBOE  — ONE bulk request returns the whole chain (every strike + expiry)
                with REAL delta/IV/OI, ~15-min delayed. Fast.
      • RH    — live broker data, but one HTTP call PER CONTRACT (slow across a
                wide band / many expiries); needs login.
      • yfinance — fallback.

    `cboe_first=True` tries the bulk CBOE feed before RH — used by the Recovery tool
    so it loads in one round-trip with true delta instead of dozens of per-contract
    RH calls. `lo_band`/`hi_band` size the RH strike window (CBOE returns all strikes,
    so the band doesn't apply there)."""
    if cboe_first:
        df = _load_chain_cboe(ticker, max_dte)
        if df is not None and not df.empty:
            df["source"] = "CBOE"
            return df
    df = _load_chain_rh(ticker, max_dte, lo_band, hi_band)
    if df is not None and not df.empty:
        df["source"] = "RH"
        return df
    df = _load_chain_cboe(ticker, max_dte)       # bulk + real delta, before the yfinance guess
    if df is not None and not df.empty:
        df["source"] = "CBOE"
        return df
    df = _load_chain_yfinance(ticker, max_dte)
    if not df.empty:
        df["source"] = "yfinance"
    return df


# ─── CBOE delayed bulk (one request = the whole chain, with real delta) ───────
def _load_chain_cboe(ticker: str, max_dte: int) -> pd.DataFrame | None:
    """Whole option chain in a single public request (~15-min delayed). Includes
    delta/IV/OI/bid/ask, so no Black-Scholes estimate is needed. Mirrors the iPhone
    app's CBOE fallback (cdn.cboe.com delayed_quotes)."""
    sym = ticker.strip().upper()
    # cdn.cboe.com now 403s (Nov 2026 migration); cdn-api.cboe.com + Referer is the live host.
    url = f"https://cdn-api.cboe.com/api/global/delayed_quotes/options/{sym}.json"
    try:
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0",
                                          "Referer": "https://www.cboe.com/"}, timeout=20)
        if resp.status_code != 200:
            return None
        obj = resp.json()
    except Exception:
        return None
    d = (obj or {}).get("data") or {}
    spot = _safe_float(d.get("current_price")) or _safe_float(d.get("close"))
    opts = d.get("options") or []
    if not spot or not opts:
        return None
    prev_close = _safe_float(d.get("prev_day_close"))                 # yesterday's close
    chg_pct = _safe_float(d.get("price_change_percent"))              # today's % move
    if prev_close and not chg_pct and spot:
        chg_pct = (spot - prev_close) / prev_close * 100
    today = _date.today()
    rows: list[dict] = []
    for o in opts:
        occ = o.get("option") or ""          # e.g. AAPL261219C00150000
        if len(occ) < 15:
            continue
        n = len(occ)
        kind = {"C": "call", "P": "put"}.get(occ[n - 9])
        if kind is None:
            continue
        try:
            strike = int(occ[-8:]) / 1000.0
            exp = f"20{occ[n-15:n-13]}-{occ[n-13:n-11]}-{occ[n-11:n-9]}"   # YYMMDD → ISO
            dte = (_date.fromisoformat(exp) - today).days
        except Exception:
            continue
        if dte < 0 or dte > max_dte:
            continue
        bid = _safe_float(o.get("bid")); ask = _safe_float(o.get("ask"))
        last = _safe_float(o.get("last_trade_price"))
        mark = round((bid + ask) / 2, 2) if (bid > 0 and ask > 0) else last
        rows.append({
            "ticker": sym, "expiry": exp, "dte": dte, "type": kind, "strike": strike,
            "oi": _safe_int(o.get("open_interest")), "volume": _safe_int(o.get("volume")),
            "iv": _safe_float(o.get("iv")), "last": last, "mark": mark,
            "bid": bid, "ask": ask,                    # bid = what a seller actually collects
            "delta": _safe_float(o.get("delta")),      # signed: calls +, puts −
            "spot": spot, "prev_close": prev_close, "chg_pct": chg_pct,
        })
    return pd.DataFrame(rows) if rows else None


# ─── Robinhood (primary) ─────────────────────────────────────────────────────
def _load_chain_rh(ticker: str, max_dte: int,
                   lo_band: float = _RH_STRIKE_BAND, hi_band: float = _RH_STRIKE_BAND) -> pd.DataFrame | None:
    if not rh_svc._ensure_login():     # dormant until RH login is configured
        return None
    try:
        import robin_stocks.robinhood as rh

        price_list = rh.get_latest_price(ticker)
        spot = _safe_float(price_list[0]) if price_list else 0.0
        if not spot:
            return None
        lo, hi = spot * (1 - lo_band), spot * (1 + hi_band)

        # prev close + today's % move, so the RH chain carries the same header
        # fields the CBOE path does (prev_close / chg_pct).
        prev_close = 0.0
        try:
            q = rh.get_quotes(ticker) or []
            if q and q[0]:
                prev_close = (_safe_float(q[0].get("adjusted_previous_close"))
                              or _safe_float(q[0].get("previous_close")))
        except Exception:
            prev_close = 0.0
        chg_pct = ((spot - prev_close) / prev_close * 100) if prev_close else 0.0

        chain_info = rh.get_chains(ticker)
        exp_dates = (chain_info or {}).get("expiration_dates") or []
        today = _date.today()

        targets = []
        for exp in exp_dates:
            try:
                exp_d = _date.fromisoformat(exp)
            except Exception:
                continue
            dte = (exp_d - today).days
            if dte < 0 or dte > max_dte:
                continue
            try:
                instruments = rh.find_tradable_options(ticker, expirationDate=exp) or []
            except Exception:
                continue
            for inst in instruments:
                strike = _safe_float(inst.get("strike_price"))
                if strike > 0 and lo <= strike <= hi and inst.get("id"):
                    targets.append((exp, dte, inst))

        def _fetch(t):
            exp, dte, inst = t
            try:
                md_list = rh.get_option_market_data_by_id(inst["id"]) or []
            except Exception:
                md_list = []
            return exp, dte, inst, (md_list[0] if md_list else {})

        rows: list[dict] = []
        with ThreadPoolExecutor(max_workers=8) as ex:
            for exp, dte, inst, md in ex.map(_fetch, targets):
                rows.append({
                    "ticker": ticker.upper(), "expiry": exp, "dte": dte,
                    "type": "call" if str(inst.get("type", "")).lower() == "call" else "put",
                    "strike": _safe_float(inst.get("strike_price")),
                    "oi": _safe_int(md.get("open_interest")),
                    "volume": _safe_int(md.get("volume")),
                    "iv": _safe_float(md.get("implied_volatility")),
                    "last": _safe_float(md.get("last_trade_price")),
                    # mark = live mid; last-trade can be 0 on a far-OTM strike that
                    # hasn't traded today, so suggestions fall back to mark.
                    "mark": (_safe_float(md.get("adjusted_mark_price"))
                             or _safe_float(md.get("mark_price"))
                             or _safe_float(md.get("last_trade_price"))),
                    "bid": _safe_float(md.get("bid_price")),     # what a seller actually collects
                    "ask": _safe_float(md.get("ask_price")),
                    "delta": _safe_float(md.get("delta")),       # signed: calls +, puts − (RH greek)
                    "spot": spot, "prev_close": prev_close, "chg_pct": chg_pct,
                })
        return pd.DataFrame(rows) if rows else None
    except Exception:
        return None


# ─── yfinance (fallback) ─────────────────────────────────────────────────────
def _load_chain_yfinance(ticker: str, max_dte: int) -> pd.DataFrame:
    try:
        import yfinance as yf
        tk = yf.Ticker(ticker)
        spot = _spot_price(tk)
        if not spot:
            return pd.DataFrame()
        today = _date.today()
        rows: list[dict] = []
        for exp in (tk.options or []):
            try:
                exp_d = _date.fromisoformat(exp)
            except Exception:
                continue
            dte = (exp_d - today).days
            if dte < 0 or dte > max_dte:
                continue
            try:
                chain = tk.option_chain(exp)
            except Exception:
                continue
            for kind, cdf in (("call", chain.calls), ("put", chain.puts)):
                if cdf is None or cdf.empty:
                    continue
                for _, r in cdf.iterrows():
                    strike = float(r.get("strike", 0) or 0)
                    if strike <= 0:
                        continue
                    bid = _safe_float(r.get("bid")); ask = _safe_float(r.get("ask"))
                    last = float(r.get("lastPrice", 0) or 0)
                    rows.append({
                        "ticker": ticker.upper(), "expiry": exp, "dte": dte,
                        "type": kind, "strike": strike,
                        "oi": _safe_int(r.get("openInterest")),
                        "volume": _safe_int(r.get("volume")),
                        "iv": float(r.get("impliedVolatility", 0) or 0),
                        "last": last,
                        # mark = mid; last-trade is often 0 on far-OTM strikes.
                        "mark": (round((bid + ask) / 2, 2) if (bid or ask) else last),
                        "bid": bid, "ask": ask,                 # bid = what a seller actually collects
                        "spot": spot,
                    })
        return pd.DataFrame(rows)
    except Exception:
        return pd.DataFrame()


@cached(TTL["chain"])
def expiry_status(ticker: str, target_iso: str, tol_days: int = 3) -> str:
    """Light tradability check for Stage 1 — fetches only the expiry LIST (tk.options),
    never the full chain. Returns 'weekly' (an expiry within tol_days of the target),
    'monthly' (optionable but nearest expiry too far = no weekly), or 'none' (not
    optionable / no data). Much cheaper than load_puts_at, which pulls every strike."""
    try:
        import yfinance as yf
        exps = list(yf.Ticker(ticker).options or [])
        if not exps:
            return "none"
        tgt = _date.fromisoformat(target_iso)
        nearest = min(abs((_date.fromisoformat(e) - tgt).days) for e in exps
                      if _safe_iso(e)) if any(_safe_iso(e) for e in exps) else 10 ** 6
        return "weekly" if nearest <= tol_days else "monthly"
    except Exception:
        return "none"


def _safe_iso(e: str) -> bool:
    try:
        _date.fromisoformat(e)
        return True
    except Exception:
        return False


def load_puts_at(ticker: str, target_iso: str, tol_days: int | None = None) -> dict:
    """Lean single-expiry PUT chain for the CSP Scanner (yfinance).

    Snaps to the available expiry nearest `target_iso` (YYYY-MM-DD), since not
    every name has a weekly on the exact target Friday. Returns
    {puts: [{strike, premium, last, bid, ask, iv}], expiry, spot, dte} with a mid
    (bid+ask)/2 premium and IV as a DECIMAL. Empty puts if unavailable.

    `tol_days` guards against monthly-only names: when the nearest expiry sits
    more than tol_days from the target (no weekly in the window), the chain is
    NOT priced — it returns {no_weekly: True} with the offending expiry, so the
    scanner can exclude the name instead of pricing a different Friday as if it
    were the target. None = snap at any distance (the original behaviour)."""
    empty = {"puts": [], "expiry": None, "spot": None, "dte": None}
    try:
        import yfinance as yf
        tk = yf.Ticker(ticker)
        exps = list(tk.options or [])
        if not exps:
            return {**empty, "no_options": True}        # not optionable at all
        tgt = _date.fromisoformat(target_iso)

        def _dist(e: str) -> int:
            try:
                return abs((_date.fromisoformat(e) - tgt).days)
            except Exception:
                return 10 ** 6

        exp = min(exps, key=_dist)
        if tol_days is not None and _dist(exp) > tol_days:
            dte = (_date.fromisoformat(exp) - _date.today()).days
            return {**empty, "expiry": exp, "dte": dte, "no_weekly": True}
        spot = _spot_price(tk)
        try:
            chain = tk.option_chain(exp)
        except Exception:
            return {**empty, "expiry": exp, "spot": spot}

        puts = []
        cdf = chain.puts
        if cdf is not None and not cdf.empty:
            for _, r in cdf.iterrows():
                strike = _safe_float(r.get("strike"))
                if strike <= 0:
                    continue
                bid = _safe_float(r.get("bid"))
                ask = _safe_float(r.get("ask"))
                last = _safe_float(r.get("lastPrice"))
                mid = round((bid + ask) / 2, 2) if (bid or ask) else last
                puts.append({
                    "strike": strike, "premium": mid, "last": last,
                    "bid": bid, "ask": ask,
                    "oi": _safe_float(r.get("openInterest")),
                    "iv": _safe_float(r.get("impliedVolatility")),
                })
        dte = (_date.fromisoformat(exp) - _date.today()).days
        return {"puts": puts, "expiry": exp, "spot": spot, "dte": dte}
    except Exception:
        return empty


def _spot_price(tk) -> float | None:
    try:
        info = tk.fast_info if hasattr(tk, "fast_info") else {}
        if hasattr(info, "get"):
            v = info.get("lastPrice")
            if v:
                return float(v)
    except Exception:
        pass
    try:
        h = tk.history(period="1d", interval="1d")
        if not h.empty:
            return float(h["Close"].iloc[-1])
    except Exception:
        pass
    return None
