"""Robinhood — THE single door for all RH data.

Delta, expiry, premium, bid/ask, chains, and (after login is implemented)
positions all come through here. One place to change RH behavior.

Login is DEFERRED: _ensure_login() reads creds from config.settings and logs
in lazily on first call. Until creds are set, every function returns None/[]
and never crashes the page.
"""

from __future__ import annotations

import streamlit as st

from config import settings
from services.cache import TTL, cached

_LOGGED_IN = False
_SESSION_SEEDED = False


def _creds_configured() -> bool:
    creds = settings.rh_credentials()
    return bool(creds.get("username") and creds.get("password"))


def is_configured() -> bool:
    """True when we can reach RH: a token in the RHSecret tab, or username/password."""
    if _creds_configured():
        return True
    try:
        from services import gsheet
        return bool(gsheet.rh_token().get("RH_ACCESS"))
    except Exception:
        return False


# robin_stocks' public client id — same one the iPhone app uses for token refresh.
_RH_CLIENT_ID = "c82SH0WZOsabOXGP2sxqcj34FxkvfnWRZBKlBjFS"
# In-process cache of the LIVE token after an auto-refresh. The web has NO write-back
# path to the RHSecret tab (that tab lives in the MAIN workbook; the sync web app only
# reaches JPDataRepository), so a refreshed token is kept here for the life of the
# Streamlit process — on restart we re-seed from the sheet. RH rotates the refresh
# token on every refresh, so the rotated one is cached here to chain later refreshes
# within the process instead of burning the sheet seed each time.
_LIVE: dict = {}          # {access, refresh, device, exp_ms}


def _now_ms() -> float:
    import time
    return time.time() * 1000.0


def _refresh_access(refresh: str, device: str) -> dict | None:
    """Renew the RH access token via grant_type=refresh_token (mirrors the iPhone's
    RHClient.refreshAccess). Returns {access, refresh, device, exp_ms} on success, else
    None. RH ROTATES the refresh token, so the returned refresh REPLACES the old one."""
    if not (refresh and device):
        return None
    try:
        import certifi
        import requests
        form = {
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": _RH_CLIENT_ID,
            "device_token": device,
            "scope": "internal",
            "expires_in": "86400",
        }
        resp = requests.post("https://api.robinhood.com/oauth2/token/", data=form,
                             headers={"Accept": "application/json"},
                             verify=certifi.where(), timeout=20)
        if resp.status_code != 200:
            return None
        j = resp.json()
        access = str(j.get("access_token") or "").strip()
        if not access:
            return None
        new_refresh = str(j.get("refresh_token") or "").strip() or refresh   # rotated
        try:
            ein = float(j.get("expires_in") or 0)
        except (TypeError, ValueError):
            ein = 0.0
        return {"access": access, "refresh": new_refresh, "device": device,
                "exp_ms": _now_ms() + ein * 1000.0}
    except Exception:
        return None


def _seed_from_sheet() -> bool:
    """Seed the robin_stocks session with a LIVE access token (no MFA — same approach as
    the iPhone). Prefers the in-process cache (set by a prior auto-refresh), else the
    RHSecret-tab token. If that access token is expired or missing and we hold a refresh
    + device token, AUTO-RENEW it first — otherwise the web silently falls back to the
    stale CBOE feed (the '⚠ stale feed' problem)."""
    global _SESSION_SEEDED
    try:
        from services import gsheet
        sheet = gsheet.rh_token()
    except Exception:
        sheet = {}

    # Best creds: the cached (post-refresh) token first, else the sheet's.
    access  = str(_LIVE.get("access")  or sheet.get("RH_ACCESS")  or "").strip()
    refresh = str(_LIVE.get("refresh") or sheet.get("RH_REFRESH") or "").strip()
    device  = str(_LIVE.get("device")  or sheet.get("RH_DEVICE")  or "").strip()
    exp_ms  = _LIVE.get("exp_ms")
    if exp_ms is None:
        try:
            exp_ms = float(str(sheet.get("RH_ACCESS_EXP") or "").strip() or 0)
        except (TypeError, ValueError):
            exp_ms = 0.0

    # Renew when the access token is missing, or within 60s of its expiry.
    expired = (not access) or bool(exp_ms and _now_ms() > exp_ms - 60_000)
    if expired and refresh and device:
        fresh = _refresh_access(refresh, device)
        if fresh:
            _LIVE.update(fresh)
            access = fresh["access"]

    if not access:
        return False
    try:
        import robin_stocks.robinhood  # noqa: F401  (ensure package/session loaded)
        from robin_stocks.robinhood import helper
        helper.update_session("Authorization", f"Bearer {access}")
        helper.set_login_state(True)
        _SESSION_SEEDED = True
        return True
    except Exception:
        return False


def _ensure_login() -> bool:
    """Lazy session. Prefers the RHSecret-tab token (no MFA); falls back to a
    username/password login if creds are set.

    MFA (fallback path) is handled from the `robinhood.mfa` secret:
      • a base32 authenticator seed  → a fresh TOTP code each login (headless-safe)
      • a short all-digit string     → a one-time code (manual run)
    """
    global _LOGGED_IN
    # Re-apply the current sheet token on every call FIRST, before the latch, so a
    # token refresh in RHSecret is picked up live (within the 30s rh_token cache)
    # instead of pinning a stale/expired Bearer header for the life of the process.
    if _seed_from_sheet():                               # token from RHSecret tab
        _LOGGED_IN = True
        return True
    if _LOGGED_IN:
        return True
    if not _creds_configured():
        return False
    try:
        import robin_stocks.robinhood as r
        creds = settings.rh_credentials()
        kwargs = {"store_session": True}
        mfa = str(creds.get("mfa") or "").strip()
        if mfa:
            if mfa.isdigit() and len(mfa) <= 8:
                kwargs["mfa_code"] = mfa                 # one-time code (manual)
            else:
                import pyotp                             # authenticator seed → live code
                kwargs["mfa_code"] = pyotp.TOTP(mfa.replace(" ", "")).now()
        r.login(creds["username"], creds["password"], **kwargs)
        _LOGGED_IN = True
        return True
    except Exception:
        _LOGGED_IN = False
        return False


# ── Market data ──────────────────────────────────────────────────────────────
@cached(TTL["price"])
def get_price(ticker: str) -> float | None:
    if not _ensure_login():
        return None
    try:
        import robin_stocks.robinhood as r
        val = r.stocks.get_latest_price(ticker)
        return float(val[0]) if val and val[0] else None
    except Exception:
        return None


@cached(TTL["price"])
def extended_quotes(symbols: tuple[str, ...]) -> dict:
    """{SYM: {price, prev, move, ext}} using the extended-hours price vs previous
    close — the pre-market / after-hours move each ticker is showing. `symbols` is
    a tuple so the result caches. Used by the Day Predictor."""
    syms = tuple(sorted({s.upper().strip() for s in symbols if s and str(s).strip()}))
    if not syms or not _ensure_login():
        return {}
    try:
        import robin_stocks.robinhood as r
        data = r.stocks.get_quotes(list(syms))
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for q in (data or []):
        if not q:
            continue
        sym = str(q.get("symbol") or "").upper()
        try:
            prev_close = float(q.get("previous_close") or q.get("adjusted_previous_close") or 0)
            last = float(q.get("last_trade_price") or 0)             # yesterday's close (pre-mkt) / live (open)
            ext_raw = q.get("last_extended_hours_trade_price")
            ext = float(ext_raw) if ext_raw else None
        except (TypeError, ValueError):
            continue
        # Early trend = current price vs YESTERDAY's close, not the 2-sessions-ago previous_close.
        # Pre/after-market: current = ext, base = last regular close. Market hours: current = last, base = prev close.
        if ext:
            price, base = ext, last
        else:
            price, base = last, prev_close
        if price > 0 and base > 0:
            out[sym] = {"price": price, "prev": base,
                        "move": (price - base) / base, "ext": bool(ext)}
    return out


@cached(TTL["option"])
def get_option(ticker: str, expiry: str, strike: float, opt_type: str = "put") -> dict | None:
    """One option's live data: delta, premium (mark), bid, ask, IV.
    expiry = 'YYYY-MM-DD'. Returns {} keys or None if unavailable."""
    if not _ensure_login():
        return None
    try:
        import robin_stocks.robinhood as r
        data = r.options.find_options_by_expiration_and_strike(
            ticker, expiry, str(strike), optionType=opt_type
        )
        if not data:
            return None
        o = data[0]
        bid = float(o.get("bid_price") or 0)
        ask = float(o.get("ask_price") or 0)
        return {
            "delta":   float(o["delta"]) if o.get("delta") else None,
            "premium": round((bid + ask) / 2, 2) if (bid or ask) else None,
            "bid":     bid,
            "ask":     ask,
            "iv":      float(o["implied_volatility"]) if o.get("implied_volatility") else None,
            "expiry":  expiry,
            "strike":  float(strike),
            "type":    opt_type,
        }
    except Exception:
        return None


@cached(TTL["chain"])
def get_chain(ticker: str, expiry: str, opt_type: str = "put") -> list[dict]:
    """Full option chain for one expiry. [] if unavailable."""
    if not _ensure_login():
        return []
    try:
        import robin_stocks.robinhood as r
        data = r.options.find_options_by_expiration(
            ticker, expirationDate=expiry, optionType=opt_type
        )
        return data or []
    except Exception:
        return []


@cached(TTL["history"])
def get_daily_bars(ticker: str, span: str = "year") -> list[dict]:
    """Daily bars [{date, close, low}] from RH (the broker's own tape). Empty
    until login is configured — callers fall back to services.yahoo."""
    if not _ensure_login():
        return []
    try:
        import datetime as _dt

        import robin_stocks.robinhood as r
        bars = r.stocks.get_stock_historicals(
            ticker, interval="day", span=span, bounds="regular")
        out = []
        for b in bars or []:
            if not b or b.get("close_price") is None:
                continue
            try:
                d = _dt.datetime.fromisoformat(
                    str(b["begins_at"]).replace("Z", "+00:00")).date()
                close = float(b["close_price"])
                low = float(b.get("low_price") or close)
                out.append({"date": d, "close": close, "low": low})
            except (ValueError, TypeError, KeyError):
                continue
        return out
    except Exception:
        return []


# ── Account (post-login feature) ─────────────────────────────────────────────
def get_positions() -> list[dict]:
    """Open positions. Empty until login is implemented.
    TODO: implement after MFA login flow lands."""
    if not _ensure_login():
        return []
    try:
        import robin_stocks.robinhood as r
        return r.options.get_open_option_positions() or []
    except Exception:
        return []
