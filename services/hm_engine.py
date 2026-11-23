"""LEAP Traffic Light signal engine.

Computes the 3-line indicator panel (RSI9 + EMA3 + WMA21) and emits the
5-color Traffic Light state per bar.

Indicator setup (matches Yahoo Finance config in the Rules tab):
  - Black:  RSI(9) of close (Wilder's smoothing)
  - Green:  EMA(3) of RSI
  - Yellow: WMA(21) of RSI ("volume line")
  - Midline: 50

5-color taxonomy:
  GOLD   — entry trigger fired
  RED    — exit trigger fired
  ORANGE — fast lines broken below 50 but volume still holding (hedge/bearish entry)
  GREEN  — volume sustained above 50 (hold)
  BLUE   — setup forming, no trigger yet

Trigger/state rules: see the Rules tab in Action Center for the locked spec.
Source video: https://www.youtube.com/watch?v=IKmNFIGVg8w
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# ─── Tunable thresholds ──────────────────────────────────────────────────────
GOLD_COOLDOWN_BARS = 5   # Day 1 + Day 2 fire, then blocked Days 3-5, re-arm Day 6+
RED_COOLDOWN_BARS  = 1   # Asset-protection — re-arm fast after each RED fire
FLIP_LOOKBACK_BARS = 5   # how far back to check for structural flip (WMA was on opposite side)
CROSS_WINDOW_BARS  = 3   # cross can have happened within last N bars (not strict same-bar)
RSI_MOVE_THRESHOLD = 5.0    # min single-day RSI move (drop for RED, rise for GOLD)
GAP_THRESHOLD      = 8.0    # min gap for GOLD (strict — bottom pop requires clear separation)
RED_GAP_THRESHOLD  = 5.0    # min gap for RED (softer — exit easier, don't miss tops)


# ─── Trigger de-clustering ───────────────────────────────────────────────────
def _apply_cooldown(triggers: pd.Series, cooldown: int) -> pd.Series:
    """Suppress consecutive triggers within `cooldown` bars of the prior fire."""
    out = pd.Series(False, index=triggers.index)
    last_idx = -10**9
    for i, fired in enumerate(triggers.values):
        if bool(fired) and (i - last_idx) > cooldown:
            out.iloc[i] = True
            last_idx = i
    return out


def _apply_window_cooldown(
    triggers: pd.Series, cooldown: int, fire_days: int = 2
) -> pd.Series:
    """Once raw triggers Day 1 (initial), force-fire for `fire_days` consecutive
    bars regardless of whether raw conditions still hold on Day 2/3. Then block
    until `cooldown` bars have passed from Day 1.

    Example fire_days=3, cooldown=5:
      Day 1 (raw qualifies): fires (initial)
      Day 2: fires automatically (extension)
      Day 3: fires automatically (extension)
      Day 4-5: blocked
      Day 6+: can re-fire if raw qualifies again.
    """
    out = pd.Series(False, index=triggers.index)
    last_initial_idx = -10**9
    n = len(triggers)
    for i, fired in enumerate(triggers.values):
        gap = i - last_initial_idx
        # New initial fire (raw qualifies + outside cooldown)
        if bool(fired) and gap > cooldown:
            out.iloc[i] = True
            last_initial_idx = i
            # Force-fire next (fire_days - 1) bars regardless of conditions
            for d in range(1, fire_days):
                if i + d < n:
                    out.iloc[i + d] = True
    return out


# ─── Indicator math ──────────────────────────────────────────────────────────
def compute_rsi_wilder(close: pd.Series, period: int = 9) -> pd.Series:
    """Standard Wilder's RSI — matches Yahoo Finance."""
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    # Wilder's smoothing = EMA with alpha = 1/period (com = period - 1)
    avg_gain = gain.ewm(com=period - 1, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def compute_wma(series: pd.Series, period: int = 21) -> pd.Series:
    """Linear-weighted moving average — most recent bar gets highest weight."""
    weights = np.arange(1, period + 1, dtype=float)
    weight_sum = weights.sum()
    return series.rolling(period).apply(
        lambda x: np.dot(x, weights) / weight_sum, raw=True
    )


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Add rsi9, ema3, wma21 columns to a daily OHLC dataframe.

    Expects df with a 'close' column. Returns a copy with the new columns.
    """
    out = df.copy()
    out["rsi9"] = compute_rsi_wilder(out["close"], period=9)
    out["ema3"] = out["rsi9"].ewm(span=3, adjust=False).mean()
    out["wma21"] = compute_wma(out["rsi9"], period=21)
    return out


# ─── Signal detection ────────────────────────────────────────────────────────
def find_gold_triggers(df: pd.DataFrame, interval: str = "1d") -> pd.Series:
    """🟡 GOLD — entry trigger (locked spec, 2026-05-28 rewrite).

    Unified rule with WMA-tiered distance threshold. ALL must hold:
      1. WMA below fast cluster:  wma < rsi AND wma < ema
      2. WMA-tiered gap (where gap = min(rsi, ema) - wma):
           wma < 45             → gap ≥ 8  (deep spring-loading)
           45 ≤ wma < 65        → gap ≥ 5  (momentum continuation)
           wma ≥ 65             → NO fire (too stretched, mature move)
      3. Both fast lines rising:  rsi > prior rsi AND ema > prior ema

    Dropped from prior spec (Path A leftovers — rejected per user's locked
    notes): "tight cluster OR 3 seq up", "price up 2 bars", "wma < 56".

    De-dup via state alternation lives in `analyze()`, not here — this returns
    the raw per-bar fires so the chart / scanner can inspect them too.

    Weekly uses slightly looser gap thresholds (indicator scale differs).
    """
    if interval == "1wk":
        deep_gap_min = 6.0
        mid_gap_min  = 4.0
    else:
        deep_gap_min = 8.0
        mid_gap_min  = 5.0

    rsi = df["rsi9"].astype(float)
    ema = df["ema3"].astype(float)
    wma = df["wma21"].astype(float)

    wma_below_fast = (wma < rsi) & (wma < ema)
    gap            = np.minimum(rsi, ema) - wma

    deep_tier = (wma < 45.0) & (gap >= deep_gap_min)
    mid_tier  = (wma >= 45.0) & (wma < 65.0) & (gap >= mid_gap_min)
    tier_ok   = deep_tier | mid_tier
    rising    = (rsi > rsi.shift(1)) & (ema > ema.shift(1))

    return (wma_below_fast & tier_ok & rising).fillna(False)


def find_red_triggers(df: pd.DataFrame, interval: str = "1d") -> pd.Series:
    """🔴 RED — exit trigger (locked spec, 2026-05-28 rewrite).

    Canonical top formation — structural mirror of GOLD. ALL must hold:
      1. WMA above fast cluster:  wma > rsi AND wma > ema (volume crosses
         above the fast lines — the "all 3 crossing" moment from the source
         video walkthrough)
      2. EMA rolling down:        ema < prior ema

    Dropped from prior spec (extras that fired in non-top contexts):
      - Rule 2 (midline breakdown — RSI < 50 + recent cross-down)
      - Rule 3 (cluster break — RSI ≤ EMA + recent above)
      - Trend-strength override (no longer needed; tier filter prevents
        false fires)

    De-dup via state alternation lives in `analyze()`. `interval` is kept in
    the signature for forward-compatibility — daily/weekly behave identically
    under the simpler rule. Returns raw per-bar fires.
    """
    rsi = df["rsi9"].astype(float)
    ema = df["ema3"].astype(float)
    wma = df["wma21"].astype(float)

    wma_highest = (wma > rsi) & (wma > ema)
    ema_falling = ema < ema.shift(1)

    return (wma_highest & ema_falling).fillna(False)


def find_red_triggers_legacy(df: pd.DataFrame) -> pd.Series:
    """RED — legacy v21 structural flip only (kept for chart comparison)."""
    rsi = df["rsi9"].astype(float)
    ema = df["ema3"].astype(float)
    wma = df["wma21"].astype(float)

    c1 = (wma > rsi) & (wma > ema)
    rsi_above_ema = rsi > ema
    cross_event = rsi_above_ema != rsi_above_ema.shift(1)
    crossed_recently = cross_event.rolling(CROSS_WINDOW_BARS, min_periods=1).max().astype(bool)
    c2 = crossed_recently & (rsi < rsi.shift(1)) & (ema < ema.shift(1))
    wma_was_below = (wma.shift(1) < rsi.shift(1)) & (wma.shift(1) < ema.shift(1))
    for k in range(2, FLIP_LOOKBACK_BARS + 1):
        wma_was_below = wma_was_below | (
            (wma.shift(k) < rsi.shift(k)) & (wma.shift(k) < ema.shift(k))
        )
    raw = (c1 & c2 & wma_was_below).fillna(False)
    return _apply_window_cooldown(raw, cooldown=RED_COOLDOWN_BARS, fire_days=2)


def find_orange_states(df: pd.DataFrame) -> pd.Series:
    """🟠 ORANGE — Bottom formation (heads-up while in BLUE).

    All conditions must hold today:
      1. All 3 lines in the deep blue zone (max < 35)
      2. All 3 lines tightly clustered (spread <= 5)

    Captures the "all 3 lines compress at the bottom" pattern from the source
    video — a heads-up that a bottom is forming, GOLD likely soon. Overlays on
    top of BLUE; not an entry by itself.

    NOTE: The old "top hedge" interpretation of ORANGE (fast lines below 50,
    volume above 50) is dropped — that scenario fires RED instead (exit LEAP,
    don't hedge).
    """
    rsi = df["rsi9"].astype(float)
    ema = df["ema3"].astype(float)
    wma = df["wma21"].astype(float)
    triple_max = pd.concat([rsi, ema, wma], axis=1).max(axis=1)
    triple_min = pd.concat([rsi, ema, wma], axis=1).min(axis=1)
    deep_blue = triple_max < 35.0
    tight_cluster = (triple_max - triple_min) <= 5.0
    return (deep_blue & tight_cluster).fillna(False)


def _find_orange_states_OLD_TOP_HEDGE(df: pd.DataFrame) -> pd.Series:
    """OLD ORANGE (top hedge) — kept here only for reference, not called.

    Previously fired when:
      1. Both RSI9 and EMA3 below 50
      2. WMA21 still above 50
      3. WMA21 above BOTH fast lines (volume above the fast lines)
      4. Close < previous close (price weakening)
    """
    rsi = df["rsi9"]
    ema = df["ema3"]
    wma = df["wma21"]
    close = df["close"]
    fast_below_50 = (rsi < 50) & (ema < 50)
    volume_above_50 = wma > 50
    volume_above_fast = (wma > rsi) & (wma > ema)
    price_weak = close < close.shift(1)
    return (fast_below_50 & volume_above_50 & volume_above_fast & price_weak).fillna(False)


# ─── Bar-by-bar color classification ─────────────────────────────────────────
def classify_bars(df: pd.DataFrame, interval: str = "1d") -> pd.Series:
    """Return a Series of color labels per bar (GOLD/RED/ORANGE/GREEN/BLUE).

    GREEN rule:
      - Bar is GREEN when ALL hold:
          * WMA < RSI AND WMA < EMA (volume still below fast lines)
          * WMA > 50 (above the midline — held position territory)
      - GREEN ends naturally when any of:
          * WMA crosses ABOVE both fast lines (structure flip to RED setup)
          * WMA drops BELOW 50 (back to bottom zone)
          * RED fires

    GOLD / RED overlay on top if their trigger fires that bar.
    ORANGE overlays on top if its condition holds.
    Otherwise BLUE.
    """
    work = df if "wma21" in df.columns else compute_indicators(df)
    rsi = work["rsi9"].astype(float)
    ema = work["ema3"].astype(float)
    wma = work["wma21"].astype(float)

    gold = find_gold_triggers(work, interval=interval)
    red = find_red_triggers(work, interval=interval)
    orange = find_orange_states(work)

    # GREEN state — holding period covering both sub-phases:
    #   Sideways Floor:   RSI+EMA > 50, WMA still < 50 (just after GOLD)
    #   Confirmed run:    RSI+EMA > 50, WMA > 50 but still below fast lines
    in_green = (rsi > 50.0) & (ema > 50.0) & (wma < rsi) & (wma < ema)

    out = pd.Series("BLUE", index=df.index, dtype=object)
    out[in_green] = "GREEN"
    out[orange] = "ORANGE"   # overlay
    out[gold] = "GOLD"
    out[red] = "RED"
    return out


# ─── State-alternation dedupe ────────────────────────────────────────────────
def _alternate_state(raw_gold: pd.Series, raw_red: pd.Series
                     ) -> tuple[pd.Series, pd.Series]:
    """Enforce single-position alternation across the whole timeline.

    Once GOLD fires → suppress further GOLDs until next RED fires.
    Once RED fires  → suppress further REDs  until next GOLD fires.

    Same-bar collision: RED takes precedence (exit-before-entry).

    Net effect: one BUY per bottom leg, one SELL per top leg. Chart, scanner,
    and backtest all see the same clean alternation.
    """
    n = len(raw_gold)
    gold_out = np.zeros(n, dtype=bool)
    red_out  = np.zeros(n, dtype=bool)
    state    = "NONE"   # NONE → GOLD → RED → GOLD ...

    g_arr = raw_gold.values
    r_arr = raw_red.values
    for i in range(n):
        # RED takes precedence on same-bar collision
        if r_arr[i] and state != "RED":
            red_out[i] = True
            state = "RED"
        elif g_arr[i] and state != "GOLD":
            gold_out[i] = True
            state = "GOLD"

    return (pd.Series(gold_out, index=raw_gold.index),
            pd.Series(red_out,  index=raw_red.index))


# ─── Strong GOLD — deep-bottom-pop pattern ───────────────────────────────────
STRONG_GOLD_WMA_MAX = 45.0   # WMA still deep (below 50 by a real margin)

def find_strong_gold_triggers(gold_triggers: pd.Series,
                              wma_series: pd.Series,
                              wma_max: float = STRONG_GOLD_WMA_MAX
                              ) -> pd.Series:
    """🥇 STRONG GOLD — premium GOLD where the volume line (WMA21) is STILL
    well below 50 when the signal fires. Fires when:
      1. A GOLD trigger fires today, AND
      2. WMA21 < `wma_max` (default 45) on that bar.

    Pattern semantics: the user's "April 10 IREN" insight — the WMA stayed
    in the red zone (below 50) while RSI/EMA crossed up, giving the move
    plenty of room to run. Mirrors the engine's existing "deep-tier" GOLD
    threshold so STRONG GOLDs are a clean subset of regular GOLDs.
    """
    deep_at_fire = (wma_series < float(wma_max)).fillna(False)
    return (gold_triggers & deep_at_fire).fillna(False)


# ─── Convenience: full pipeline ──────────────────────────────────────────────
def analyze(df: pd.DataFrame, interval: str = "1d") -> pd.DataFrame:
    """One-call: take OHLC dataframe, return it with indicator + color columns.

    Single source of truth: `gold_trigger` and `red_trigger` are the FINAL
    actionable signals after state-alternation dedupe. Adds `strong_gold` — a
    SUBSET of `gold_trigger` that came out of a deep-bottom compression
    (see `find_strong_gold_triggers`). All downstream callers (chart,
    scanner, backtest) read these columns directly.
    """
    out = compute_indicators(df)
    raw_gold = find_gold_triggers(out, interval=interval)
    raw_red  = find_red_triggers(out, interval=interval)

    gold, red = _alternate_state(raw_gold, raw_red)
    out["gold_trigger"] = gold
    out["red_trigger"]  = red
    out["red_trigger_legacy"] = find_red_triggers_legacy(out)
    out["color"] = classify_bars(out, interval=interval)
    # Strong GOLD = post-deduped GOLD fired while WMA21 is still deep (<45).
    # Same "deep tier" threshold as the engine's GOLD distance rule.
    out["orange_state"] = find_orange_states(out)
    out["strong_gold"]  = find_strong_gold_triggers(gold, out["wma21"])
    return out
