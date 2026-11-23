"""LEAP Traffic Light — Yahoo-style chart module.

Self-contained chart renderer for the Action Center. Independent of LMM's
chart in `leap_scanner/yahoo_chart.py` because:
  - LMM uses RSI(14), v2 cross logic, BUY/EXIT markers
  - Traffic Light uses RSI(9), GOLD/RED rule, color-coded markers

Public API:
  - build_chart_payload(ticker, ohlc) -> dict
  - render_chart_html(payload) -> str (pass to st.components.v1.html)
"""
from __future__ import annotations

import json

import pandas as pd

from services import hm_engine as tls


def _to_time(ts: pd.Timestamp) -> dict:
    return {"year": int(ts.year), "month": int(ts.month), "day": int(ts.day)}


def build_chart_payload(ticker: str, ohlc: pd.DataFrame, interval: str = "1d") -> dict:
    """Compute indicators + GOLD/RED markers and return JSON-ready payload."""
    df = ohlc.copy()
    df.columns = [c.lower() for c in df.columns]
    df.index = pd.to_datetime(df.index)
    sig = tls.analyze(df, interval=interval)

    # Candles
    candles = []
    for ts, row in df.iterrows():
        candles.append({
            "time": _to_time(ts),
            "open": float(row["open"]), "high": float(row["high"]),
            "low": float(row["low"]),   "close": float(row["close"]),
        })

    # Indicator lines (use whitespace markers for warmup bars so the time-domain
    # matches the candles series exactly — keeps cross-pane sync clean.)
    rsi_pts, ema_pts, wma_pts = [], [], []
    for ts in sig.index:
        t = _to_time(ts)
        r, e, w = sig.at[ts, "rsi9"], sig.at[ts, "ema3"], sig.at[ts, "wma21"]
        rsi_pts.append({"time": t, "value": float(r)} if not pd.isna(r) else {"time": t})
        ema_pts.append({"time": t, "value": float(e)} if not pd.isna(e) else {"time": t})
        wma_pts.append({"time": t, "value": float(w)} if not pd.isna(w) else {"time": t})

    # Markers — Day 1 gets BUY/SELL label; Day 2 (forced extension) gets the
    # same arrow but no text so labels stay readable on back-to-back fires.
    markers = []
    gold_series = sig["gold_trigger"]
    red_series = sig["red_trigger"]
    gold_prev = gold_series.shift(1, fill_value=False)
    red_prev = red_series.shift(1, fill_value=False)
    # Mark only the FIRST bar of each trigger run (one BUY / one SELL per
    # episode) — skip the continuation bars so the chart isn't a wall of arrows.
    strong_series = sig["strong_gold"] if "strong_gold" in sig.columns else None
    for ts, fired in gold_series.items():
        if not bool(fired) or bool(gold_prev.loc[ts]):
            continue
        markers.append({
            "time": _to_time(ts), "position": "belowBar",
            "color": "#eab308", "shape": "arrowUp", "size": 1, "text": "BUY",
        })
        # Strong GOLD — gold circle ABOVE the bar to flag deep-bottom pops
        if strong_series is not None and bool(strong_series.loc[ts]):
            markers.append({
                "time": _to_time(ts), "position": "aboveBar",
                "color": "#eab308", "shape": "circle", "size": 2,
                "text": "★",
            })
    for ts, fired in red_series.items():
        if not bool(fired) or bool(red_prev.loc[ts]):
            continue
        markers.append({
            "time": _to_time(ts), "position": "aboveBar",
            "color": "#ef4444", "shape": "arrowDown", "size": 1, "text": "SELL",
        })

    # Legacy RED triggers (for comparison) — only the first bar of each run that
    # DIDN'T already trigger via the new rule.
    if "red_trigger_legacy" in sig.columns:
        legacy_series = sig["red_trigger_legacy"]
        legacy_prev = legacy_series.shift(1, fill_value=False)
        for ts, fired in legacy_series.items():
            if not bool(fired) or bool(red_series.loc[ts]) or bool(legacy_prev.loc[ts]):
                continue
            markers.append({
                "time": _to_time(ts), "position": "aboveBar",
                "color": "#94a3b8", "shape": "arrowDown", "size": 1,
                "text": "SELL (legacy)",
            })
    markers.sort(key=lambda m: (m["time"]["year"], m["time"]["month"], m["time"]["day"]))

    last = sig.iloc[-1]
    last_close = float(df["close"].iloc[-1])
    prev_close = float(df["close"].iloc[-2]) if len(df) > 1 else last_close
    day_chg = last_close - prev_close
    day_pct = (day_chg / prev_close * 100.0) if prev_close else 0.0

    color = str(last["color"])

    # ─── Moving averages (latest values) ─────────────────────────────────────
    close_s = df["close"]
    def _ma(n: int) -> float | None:
        if len(close_s) < n:
            return None
        v = close_s.rolling(n).mean().iloc[-1]
        return float(v) if not pd.isna(v) else None

    ma50, ma100, ma200 = _ma(50), _ma(100), _ma(200)

    # 52-week high / low (252 trading days for daily, 52 for weekly)
    yr_bars = 52 if interval == "1wk" else 252
    last_year = df.tail(yr_bars)
    hi52 = float(last_year["high"].max()) if not last_year.empty else last_close
    lo52 = float(last_year["low"].min()) if not last_year.empty else last_close
    pct_from_hi = (last_close - hi52) / hi52 * 100.0 if hi52 else 0.0
    pct_from_lo = (last_close - lo52) / lo52 * 100.0 if lo52 else 0.0
    pos_in_52w = ((last_close - lo52) / (hi52 - lo52) * 100.0) if hi52 > lo52 else 50.0

    # 3-month high / low (~63 trading days for daily, 13 for weekly)
    qtr_bars = 13 if interval == "1wk" else 63
    last_qtr = df.tail(qtr_bars)
    hi3m = float(last_qtr["high"].max()) if not last_qtr.empty else last_close
    lo3m = float(last_qtr["low"].min()) if not last_qtr.empty else last_close
    pos_in_3m = ((last_close - lo3m) / (hi3m - lo3m) * 100.0) if hi3m > lo3m else 50.0

    # ─── Standard RSI(14) of close ───────────────────────────────────────────
    rsi14_series = tls.compute_rsi_wilder(close_s, period=14)
    rsi14 = float(rsi14_series.iloc[-1]) if not pd.isna(rsi14_series.iloc[-1]) else 0.0

    # ─── MACD (12/26/9) — direction = MACD line vs signal line ───────────────
    ema12 = close_s.ewm(span=12, adjust=False).mean()
    ema26 = close_s.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    macd_signal = macd_line.ewm(span=9, adjust=False).mean()
    macd_bullish = bool(macd_line.iloc[-1] > macd_signal.iloc[-1])
    macd_hist = float(macd_line.iloc[-1] - macd_signal.iloc[-1])

    # ─── Bollinger Bands (20, 2σ) — overlay on price chart ───────────────────
    bb_mid = close_s.rolling(20).mean()
    bb_std = close_s.rolling(20).std()
    bb_upper = bb_mid + 2 * bb_std
    bb_lower = bb_mid - 2 * bb_std
    bb_upper_pts, bb_mid_pts, bb_lower_pts = [], [], []
    for ts in df.index:
        t = _to_time(ts)
        u, m, l = bb_upper.at[ts], bb_mid.at[ts], bb_lower.at[ts]
        bb_upper_pts.append({"time": t, "value": float(u)} if not pd.isna(u) else {"time": t})
        bb_mid_pts.append({"time": t, "value": float(m)} if not pd.isna(m) else {"time": t})
        bb_lower_pts.append({"time": t, "value": float(l)} if not pd.isna(l) else {"time": t})

    # ─── Earnings date + after-hours price (yfinance) ────────────────────────
    earn_str = None
    earn_dte: int | None = None
    ah_price: float | None = None
    ah_chg: float | None = None
    ah_pct: float | None = None
    try:
        import yfinance as yf
        from datetime import date as _date
        tk = yf.Ticker(ticker)
        # Earnings calendar
        try:
            cal = tk.calendar
            if cal is not None:
                ed = None
                if isinstance(cal, dict) and "Earnings Date" in cal:
                    raw = cal["Earnings Date"]
                    ed = raw[0] if isinstance(raw, list) and raw else raw
                elif hasattr(cal, "iloc"):
                    ed = cal.iloc[0, 0] if not cal.empty else None
                if ed is not None:
                    edt = ed.date() if hasattr(ed, "date") else ed
                    delta = (edt - _date.today()).days
                    if 0 <= delta < 365:
                        earn_str = edt.strftime("%b %-d")
                        earn_dte = delta
        except Exception:
            pass
        # After-hours / pre-market
        try:
            info = tk.fast_info if hasattr(tk, "fast_info") else {}
            post_p = info.get("postMarketPrice") if hasattr(info, "get") else None
            pre_p = info.get("preMarketPrice") if hasattr(info, "get") else None
            ah_p = post_p or pre_p
            if ah_p and last_close:
                ah_price = float(ah_p)
                ah_chg = ah_price - last_close
                ah_pct = (ah_chg / last_close * 100.0) if last_close else 0.0
        except Exception:
            pass
    except Exception:
        pass

    return {
        "ticker": ticker,
        "lastPrice": last_close,
        "dayChg": day_chg, "dayPct": day_pct,
        "lastRsi": float(last["rsi9"]) if not pd.isna(last["rsi9"]) else 0.0,
        "lastEma": float(last["ema3"]) if not pd.isna(last["ema3"]) else 0.0,
        "lastWma": float(last["wma21"]) if not pd.isna(last["wma21"]) else 0.0,
        "rsi14": rsi14,
        "macdBullish": macd_bullish, "macdHist": macd_hist,
        "color": color,
        "ma50": ma50, "ma100": ma100, "ma200": ma200,
        "hi52": hi52, "lo52": lo52,
        "pctFromHi": pct_from_hi, "pctFromLo": pct_from_lo,
        "posIn52w": pos_in_52w,
        "hi3m": hi3m, "lo3m": lo3m, "posIn3m": pos_in_3m,
        "earnStr": earn_str, "earnDte": earn_dte,
        "ahPrice": ah_price, "ahChg": ah_chg, "ahPct": ah_pct,
        "candles": candles,
        "rsi": rsi_pts, "ema": ema_pts, "wma": wma_pts,
        "bbUpper": bb_upper_pts, "bbMid": bb_mid_pts, "bbLower": bb_lower_pts,
        "markers": markers,
    }


def render_chart_html(payload: dict, *,
                      height_price: int = 320, height_rsi: int = 160) -> str:
    """Return an HTML fragment for st.components.v1.html."""
    bg = "#0f1115"
    grid = "#1c2230"
    text = "#aab2bd"
    text_strong = "#e4e7eb"
    pane_border = "#1c2230"
    rsi_line = "#f8fafc"  # near-white RSI line on dark bg (very high contrast)

    return f"""
<div id="tl-card" style="background:{bg};color:{text_strong};
  font-family:-apple-system,BlinkMacSystemFont,'Inter','Segoe UI',Arial,sans-serif;
  border:1px solid {pane_border};border-radius:8px;overflow:hidden;
  display:flex;flex-direction:row;">

  <!-- LEFT sidebar: ticker / price / day / pill / readout -->
  <div id="tl-sidebar" style="flex:0 0 170px;display:flex;flex-direction:column;
       gap:6px;padding:10px 10px;border-right:1px solid {pane_border};
       background:{bg};">
    <!-- Row 1: Ticker + Pill (compact inline) -->
    <div style="display:flex; align-items:center; gap:8px;">
      <span id="tl-ticker" style="font-size:15px;font-weight:700;letter-spacing:0.02em;"></span>
      <span id="tl-pill"></span>
    </div>
    <!-- Row 2: Price + Day change (compact inline) -->
    <div style="display:flex; align-items:baseline; gap:8px; flex-wrap:wrap;">
      <span id="tl-price" style="font-size:15px;font-weight:600;"></span>
      <span id="tl-day"></span>
    </div>
    <span id="tl-ah" style="display:none;font-size:11px;line-height:1.4;"></span>
    <span id="tl-intraday-warn" style="display:none;font-size:10px;line-height:1.4;
          color:#d4a017;font-weight:700;letter-spacing:0.02em;">
      ⏳ TODAY IN PROGRESS · signal may flip by close
    </span>
    <span id="tl-earn" style="display:none;font-size:11px;color:{text};
          padding:3px 8px;background:rgba(96,165,250,0.10);border-radius:6px;
          width:fit-content;"></span>

    <!-- Indicator readout (compact: RSI/EMA share a line, WMA next, etc.) -->
    <div id="tl-readout" style="font-size:11px;color:{text};padding:6px 8px;
         border:1px solid {pane_border};border-radius:6px;font-variant-numeric:tabular-nums;
         line-height:1.6;"></div>

    <!-- 52W range bar (compact) -->
    <div style="border:1px solid {pane_border};border-radius:5px;padding:4px 6px;">
      <div style="font-size:9px;letter-spacing:0.05em;color:{text};
           text-transform:uppercase;margin-bottom:3px;opacity:0.75;">52W RANGE</div>
      <div style="position:relative;height:4px;background:rgba(148,163,184,0.18);
           border-radius:2px;">
        <div id="tl-52w-dot" style="position:absolute;top:-4px;width:12px;height:12px;
             border-radius:50%;background:#60a5fa;border:2px solid {bg};
             transform:translateX(-6px);"></div>
      </div>
      <div style="display:flex;justify-content:space-between;
           font-size:9px;color:{text};margin-top:3px;opacity:0.85;">
        <span id="tl-52w-lo"></span><span id="tl-52w-hi"></span>
      </div>
    </div>

    <!-- 3M range bar (compact) -->
    <div style="border:1px solid {pane_border};border-radius:5px;padding:4px 6px;">
      <div style="font-size:9px;letter-spacing:0.05em;color:{text};
           text-transform:uppercase;margin-bottom:3px;opacity:0.75;">3M RANGE</div>
      <div style="position:relative;height:4px;background:rgba(148,163,184,0.18);
           border-radius:2px;">
        <div id="tl-3m-dot" style="position:absolute;top:-4px;width:12px;height:12px;
             border-radius:50%;background:#a78bfa;border:2px solid {bg};
             transform:translateX(-6px);"></div>
      </div>
      <div style="display:flex;justify-content:space-between;
           font-size:9px;color:{text};margin-top:3px;opacity:0.85;">
        <span id="tl-3m-lo"></span><span id="tl-3m-hi"></span>
      </div>
    </div>

    <!-- MA 50/100/200 tile gauge (compact) -->
    <div>
      <div style="font-size:9px;letter-spacing:0.05em;color:{text};
           text-transform:uppercase;margin-bottom:3px;opacity:0.75;">MA 50/100/200</div>
      <div id="tl-ma-tiles" style="display:grid;grid-template-columns:1fr 1fr 1fr;
           gap:3px;"></div>
    </div>

    <div style="margin-top:auto;display:flex;flex-direction:column;gap:3px;
         font-size:10px;color:{text};line-height:1.6;">
      <span><span style="display:inline-block;width:14px;height:2px;
        background:{rsi_line};vertical-align:middle;margin-right:5px;"></span>RSI(9) · momentum</span>
      <span><span style="display:inline-block;width:14px;height:2px;
        background:#15803d;vertical-align:middle;margin-right:5px;"></span>EMA(3) · price</span>
      <span><span style="display:inline-block;width:14px;height:2px;
        background:#eab308;vertical-align:middle;margin-right:5px;"></span>WMA(21) · volume</span>
      <span><span style="display:inline-block;width:14px;height:2px;
        background:#94a3b8;vertical-align:middle;margin-right:5px;border-top:1px dashed #94a3b8;"></span>Bollinger 20/2σ</span>
      <span style="margin-top:6px;padding-top:4px;border-top:1px solid {pane_border};
            font-size:9px;letter-spacing:0.05em;text-transform:uppercase;opacity:0.7;">Markers</span>
      <span><span style="color:#eab308;font-size:14px;margin-right:5px;line-height:1;">●</span>STRONG GOLD (deep bottom)</span>
    </div>
  </div>

  <!-- RIGHT chart area -->
  <div style="flex:1;min-width:0;display:flex;flex-direction:column;position:relative;">
    <div id="tl-ohlc-legend" style="position:absolute;top:6px;left:8px;z-index:10;
         font-size:11px;font-family:-apple-system,BlinkMacSystemFont,'Inter',monospace;
         background:rgba(15,17,21,0.75);padding:4px 10px;border-radius:5px;
         color:{text};display:none;pointer-events:none;white-space:nowrap;
         border:1px solid {pane_border};"></div>
    <div id="tl-price-pane" style="height:{height_price}px;"></div>
    <div id="tl-rsi-pane" style="height:{height_rsi}px;border-top:1px solid {pane_border};"></div>
  </div>
</div>

<style>
  .tl-pill {{ font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;
              display:inline-block;text-align:center;width:fit-content; }}
  .tl-pill.GOLD   {{ background:rgba(234,179,8,0.18);color:#eab308; }}
  .tl-pill.RED    {{ background:rgba(239,68,68,0.18);color:#ef4444; }}
  .tl-pill.GREEN  {{ background:rgba(34,197,94,0.18);color:#22c55e; }}
  .tl-pill.BLUE   {{ background:rgba(96,165,250,0.18);color:#60a5fa; }}
  .tl-pill.ORANGE {{ background:rgba(249,115,22,0.18);color:#f97316; }}
  .tl-day {{ font-size:10px;font-weight:600;padding:2px 6px;border-radius:5px;
              display:inline-block;width:fit-content; }}
  .tl-day.up {{ background:rgba(52,211,153,0.15);color:#34d399; }}
  .tl-day.down {{ background:rgba(248,113,113,0.15);color:#f87171; }}
  #tl-readout b {{ color:{text_strong};margin-right:6px;display:inline-block;min-width:32px; }}
  #tl-stats b {{ color:{text_strong};margin-right:6px;display:inline-block;min-width:44px; }}
  .ma-up {{ color:#34d399; }}
  .ma-down {{ color:#f87171; }}
  /* Mobile: stack sidebar above chart */
  @media (max-width: 640px) {{
    #tl-card {{ flex-direction:column; }}
    #tl-sidebar {{ flex:0 0 auto;border-right:none;border-bottom:1px solid {pane_border};
                   flex-direction:row;flex-wrap:wrap;gap:8px;align-items:center; }}
  }}
</style>

<script src="https://unpkg.com/lightweight-charts@4.1.3/dist/lightweight-charts.standalone.production.js"></script>
<script>
(function(){{
  function init() {{
    if (!window.LightweightCharts) {{ setTimeout(init, 50); return; }}
    var D = {json.dumps(payload)};

    document.getElementById('tl-ticker').textContent = D.ticker;
    document.getElementById('tl-price').textContent = '$' + D.lastPrice.toFixed(2);
    var dayEl = document.getElementById('tl-day');
    dayEl.className = 'tl-day ' + (D.dayChg >= 0 ? 'up' : 'down');
    var arrow = D.dayChg >= 0 ? '▲' : '▼';
    var sign = D.dayChg >= 0 ? '+' : '';
    dayEl.textContent = arrow + ' ' + sign + D.dayChg.toFixed(2) +
      ' (' + sign + D.dayPct.toFixed(2) + '%)';

    // After-hours / pre-market
    if (D.ahPrice != null && !isNaN(D.ahPrice)) {{
      var ahEl = document.getElementById('tl-ah');
      ahEl.style.display = 'block';
      var ahArrow = D.ahChg >= 0 ? '▲' : '▼';
      var ahSign = D.ahChg >= 0 ? '+' : '';
      var ahColor = D.ahChg >= 0 ? '#34d399' : '#f87171';
      ahEl.innerHTML =
        '<span style="opacity:0.7;">Ext Hours</span> ' +
        '<b>$' + D.ahPrice.toFixed(2) + '</b> ' +
        '<span style="color:' + ahColor + ';">' + ahArrow + ' ' + ahSign +
        D.ahChg.toFixed(2) + ' (' + ahSign + D.ahPct.toFixed(2) + '%)</span>';
    }}

    if (D.intradayWarning) {{
      var iw = document.getElementById('tl-intraday-warn');
      if (iw) iw.style.display = 'block';
    }}

    // Earnings
    if (D.earnStr) {{
      var eEl = document.getElementById('tl-earn');
      eEl.style.display = 'inline-block';
      eEl.innerHTML = '📅 Earnings <b>' + D.earnStr + '</b>' +
        (D.earnDte != null ? ' (' + D.earnDte + 'd)' : '');
    }}

    var pill = document.getElementById('tl-pill');
    pill.className = 'tl-pill ' + D.color;
    pill.textContent = D.color;

    function setReadout(r, e, w) {{
      var macdArrow = D.macdBullish ? '▲' : '▼';
      var macdColor = D.macdBullish ? '#34d399' : '#f87171';
      document.getElementById('tl-readout').innerHTML =
        '<b>RSI(9)/EMA(3)</b> ' + r.toFixed(1) + ' / ' + e.toFixed(1) + '<br>' +
        '<b>WMA(21)</b> ' + w.toFixed(1) + '<br>' +
        '<b>RSI(14)</b> ' + (D.rsi14 != null ? D.rsi14.toFixed(1) : '—') +
        '  <b>MACD</b> <span style="color:' + macdColor + ';font-weight:700;">' +
        macdArrow + '</span>';
    }}
    setReadout(D.lastRsi, D.lastEma, D.lastWma);

    // 52W range bar — position the dot
    document.getElementById('tl-52w-lo').textContent = '$' + D.lo52.toFixed(2);
    document.getElementById('tl-52w-hi').textContent = '$' + D.hi52.toFixed(2);
    var pos = Math.max(0, Math.min(100, D.posIn52w || 50));
    document.getElementById('tl-52w-dot').style.left = pos + '%';

    // 3M range bar — position the dot
    document.getElementById('tl-3m-lo').textContent = '$' + D.lo3m.toFixed(2);
    document.getElementById('tl-3m-hi').textContent = '$' + D.hi3m.toFixed(2);
    var pos3 = Math.max(0, Math.min(100, D.posIn3m || 50));
    document.getElementById('tl-3m-dot').style.left = pos3 + '%';

    // MA tile gauge — highlight whichever MA the price is closest to
    // Light per-tile tint so 50 / 100 / 200 are visually distinct at a glance
    var MA_TINTS = {{
      '50':  'rgba(96,165,250,0.06)',   // pale blue
      '100': 'rgba(168,85,247,0.06)',   // pale purple
      '200': 'rgba(244,114,182,0.06)',  // pale pink
    }};
    function maTile(label, value, price) {{
      var tint = MA_TINTS[label] || 'transparent';
      if (value == null || isNaN(value)) {{
        return '<div style="padding:3px 2px;border:1px solid {pane_border};' +
               'border-radius:4px;text-align:center;font-size:9px;color:{text};' +
               'background:' + tint + ';">' +
               '<div style="opacity:0.6">' + label + '</div><div>—</div></div>';
      }}
      var delta = (price - value) / value * 100;
      var color = delta >= 0 ? '#34d399' : '#f87171';
      var diff = Math.abs(price - value);
      return '<div data-ma="' + label + '" data-diff="' + diff + '" ' +
             'style="padding:3px 2px;border:1px solid {pane_border};' +
             'border-radius:4px;text-align:center;font-size:9px;color:{text};' +
             'background:' + tint + ';">' +
             '<div style="opacity:0.7;font-weight:600;">' + label + '</div>' +
             '<div style="color:' + color + ';font-weight:700;font-size:10px;">$' +
             value.toFixed(0) + '</div></div>';
    }}
    var maTilesEl = document.getElementById('tl-ma-tiles');
    maTilesEl.innerHTML =
      maTile('50', D.ma50, D.lastPrice) +
      maTile('100', D.ma100, D.lastPrice) +
      maTile('200', D.ma200, D.lastPrice);
    // Find the MA closest to current price → mark active
    var tiles = maTilesEl.querySelectorAll('[data-ma]');
    var minIdx = -1, minDiff = Infinity;
    tiles.forEach(function(t, i) {{
      var d = parseFloat(t.dataset.diff);
      if (!isNaN(d) && d < minDiff) {{ minDiff = d; minIdx = i; }}
    }});
    if (minIdx >= 0) {{
      tiles[minIdx].style.background = 'rgba(96,165,250,0.15)';
      tiles[minIdx].style.borderColor = '#60a5fa';
    }}

    var priceOpts = {{
      layout: {{ background: {{ type:'solid', color:'{bg}' }}, textColor:'{text}' }},
      grid: {{ vertLines:{{color:'{grid}'}}, horzLines:{{color:'{grid}'}} }},
      rightPriceScale: {{ borderColor:'{grid}',
        scaleMargins:{{ top:0.05, bottom:0.05 }} }},
      timeScale: {{ borderColor:'{grid}', timeVisible:false, secondsVisible:false,
        rightOffset:2, fixLeftEdge:true,
        tickMarkFormatter: function(time, tickType) {{
          var d = (typeof time === 'object') ? new Date(time.year, time.month-1, time.day)
                                              : new Date(time * 1000);
          var months = ['Jan','Feb','Mar','Apr','May','Jun',
                        'Jul','Aug','Sep','Oct','Nov','Dec'];
          // Year tick: when we hit January's first bar
          if (d.getMonth() === 0 && d.getDate() <= 7) {{
            return d.getFullYear();
          }}
          // First bar of any month → month name (Apr, May, Jun…)
          if (d.getDate() <= 7) {{
            return months[d.getMonth()];
          }}
          // All other ticks → just the day number (8, 15, 22…)
          return d.getDate().toString();
        }},
      }},
      crosshair: {{ mode:1 }},
    }};
    var priceChart = LightweightCharts.createChart(
      document.getElementById('tl-price-pane'), priceOpts);
    var candles = priceChart.addCandlestickSeries({{
      upColor:'#16a34a', downColor:'#dc2626',
      borderUpColor:'#16a34a', borderDownColor:'#dc2626',
      wickUpColor:'#16a34a', wickDownColor:'#dc2626',
      priceLineVisible:true, priceLineColor:'{text}', priceLineStyle:2,
      lastValueVisible:true,
    }});
    candles.setData(D.candles);
    if (D.markers && D.markers.length) candles.setMarkers(D.markers);
    priceChart.priceScale('right').applyOptions({{ minimumWidth: 72 }});

    // ── Bollinger Bands overlay on price pane ──
    if (D.bbUpper && D.bbUpper.length) {{
      var bbU = priceChart.addLineSeries({{
        color:'rgba(148,163,184,0.65)', lineWidth:1, lineStyle:2,
        priceLineVisible:false, lastValueVisible:false, crosshairMarkerVisible:false,
      }});
      bbU.setData(D.bbUpper);
      var bbM = priceChart.addLineSeries({{
        color:'rgba(148,163,184,0.55)', lineWidth:1,
        priceLineVisible:false, lastValueVisible:false, crosshairMarkerVisible:false,
      }});
      bbM.setData(D.bbMid);
      var bbL = priceChart.addLineSeries({{
        color:'rgba(148,163,184,0.65)', lineWidth:1, lineStyle:2,
        priceLineVisible:false, lastValueVisible:false, crosshairMarkerVisible:false,
      }});
      bbL.setData(D.bbLower);
    }}

    var rsiOpts = {{
      layout: {{ background:{{type:'solid',color:'{bg}'}}, textColor:'{text}' }},
      grid: {{ vertLines:{{color:'{grid}'}}, horzLines:{{color:'{grid}'}} }},
      rightPriceScale: {{ borderColor:'{grid}', scaleMargins:{{top:0.05,bottom:0.05}} }},
      timeScale: {{ borderColor:'{grid}', timeVisible:false, secondsVisible:false,
        rightOffset:2, fixLeftEdge:true,
        tickMarkFormatter: function(time, tickType) {{
          var d = (typeof time === 'object') ? new Date(time.year, time.month-1, time.day)
                                              : new Date(time * 1000);
          var months = ['Jan','Feb','Mar','Apr','May','Jun',
                        'Jul','Aug','Sep','Oct','Nov','Dec'];
          // Year tick: when we hit January's first bar
          if (d.getMonth() === 0 && d.getDate() <= 7) {{
            return d.getFullYear();
          }}
          // First bar of any month → month name (Apr, May, Jun…)
          if (d.getDate() <= 7) {{
            return months[d.getMonth()];
          }}
          // All other ticks → just the day number (8, 15, 22…)
          return d.getDate().toString();
        }},
      }},
      crosshair: {{ mode:1 }},
    }};
    var rsiChart = LightweightCharts.createChart(
      document.getElementById('tl-rsi-pane'), rsiOpts);

    // Colored zones — intuitive scheme: GREEN above 50 (strength), RED below 50.
    // High-contrast fills so the zones don't disappear against the dark bg.
    var rsiArea = rsiChart.addBaselineSeries({{
      baseValue:{{type:'price',price:50}},
      topLineColor:'rgba(0,0,0,0)', bottomLineColor:'rgba(0,0,0,0)',
      topFillColor1:'rgba(34,197,94,0.55)',
      topFillColor2:'rgba(34,197,94,0.18)',
      bottomFillColor1:'rgba(239,68,68,0.18)',
      bottomFillColor2:'rgba(239,68,68,0.55)',
      lineWidth:0,
    }});
    rsiArea.setData(D.rsi);

    var rsiLine = rsiChart.addLineSeries({{
      color:'{rsi_line}', lineWidth:2,
      priceLineVisible:false, lastValueVisible:false,
    }});
    rsiLine.setData(D.rsi);
    var emaLine = rsiChart.addLineSeries({{
      color:'#15803d', lineWidth:2,
      priceLineVisible:false, lastValueVisible:false,
    }});
    emaLine.setData(D.ema);
    var wmaLine = rsiChart.addLineSeries({{
      color:'#eab308', lineWidth:2,
      priceLineVisible:false, lastValueVisible:false,
    }});
    wmaLine.setData(D.wma);
    rsiChart.priceScale('right').applyOptions({{ minimumWidth: 72 }});
    rsiLine.createPriceLine({{
      price:50, color:'#9ca3af', lineWidth:1, lineStyle:2,
      axisLabelVisible:true, title:'50',
    }});

    // Default zoom = last ~3 months (≈63 trading bars)
    priceChart.timeScale().fitContent();
    rsiChart.timeScale().fitContent();
    var initWindow = 63;
    var totalBars = D.candles.length;
    if (totalBars > initWindow) {{
      var initRange = {{ from: totalBars - initWindow, to: totalBars + 2 }};
      priceChart.timeScale().setVisibleLogicalRange(initRange);
      rsiChart.timeScale().setVisibleLogicalRange(initRange);
    }}

    priceChart.timeScale().subscribeVisibleLogicalRangeChange(function(r){{
      if (r) rsiChart.timeScale().setVisibleLogicalRange(r);
    }});
    rsiChart.timeScale().subscribeVisibleLogicalRangeChange(function(r){{
      if (r) priceChart.timeScale().setVisibleLogicalRange(r);
    }});
    var ohlcEl = document.getElementById('tl-ohlc-legend');
    function setOHLC(bar) {{
      if (!bar) {{ ohlcEl.style.display = 'none'; return; }}
      var o = bar.open, h = bar.high, l = bar.low, c = bar.close;
      var clr = c >= o ? '#34d399' : '#f87171';
      ohlcEl.style.display = 'block';
      ohlcEl.innerHTML =
        'O <b style="color:' + clr + ';">' + o.toFixed(2) + '</b>&ensp;' +
        'H <b style="color:' + clr + ';">' + h.toFixed(2) + '</b>&ensp;' +
        'L <b style="color:' + clr + ';">' + l.toFixed(2) + '</b>&ensp;' +
        'C <b style="color:' + clr + ';">' + c.toFixed(2) + '</b>';
    }}

    function syncReadout(p){{
      if (!p.time) {{ setReadout(D.lastRsi, D.lastEma, D.lastWma); return; }}
      var r = p.seriesData.get(rsiLine), e = p.seriesData.get(emaLine), w = p.seriesData.get(wmaLine);
      if (r && e && w) setReadout(r.value, e.value, w.value);
    }}
    priceChart.subscribeCrosshairMove(function(p){{
      if (p.time) rsiChart.setCrosshairPosition(NaN, p.time, rsiLine);
      syncReadout(p);
      setOHLC(p.seriesData ? p.seriesData.get(candles) : null);
    }});
    rsiChart.subscribeCrosshairMove(function(p){{
      if (p.time) priceChart.setCrosshairPosition(NaN, p.time, candles);
      syncReadout(p);
    }});

    function resize(){{
      priceChart.applyOptions({{ width:document.getElementById('tl-price-pane').clientWidth }});
      rsiChart.applyOptions({{ width:document.getElementById('tl-rsi-pane').clientWidth }});
    }}
    window.addEventListener('resize', resize);
    resize();
  }}
  init();
}})();
</script>
"""
