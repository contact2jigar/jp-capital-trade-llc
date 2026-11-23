"""💰 Income Planner — the web port of Income.gs.

Two steps, exactly like the sheet tool:
  • ↻ Refresh  → POPULATE: pull every OPEN position from TradeLog, combine by
                 Stock + Account + Opt Typ, and lay out the table (fast, no chains).
  • ▶ Go       → PRICE: pull the option chain and fill Strike / Prem / P-L / Return
                 for every row at the Call Δ / Put Δ / DTE you picked, then roll up
                 the LLC / IRA / Total summary and the projected portfolio.

The question it answers: pick a delta — if every leg plays out this cycle (calls
called away, puts kept), what does the account become?

Chain feed: bulk CBOE (real delta/IV/OI, ~15-min delayed) → RH live → yfinance, via
option_chain.load_chain. PREM is the BID — what you actually collect selling to open.

ITM handling (same as Income.gs):
  • ITM call (strike < spot)  → shares called away: real strike, premium 0.
  • ITM put  (strike > spot)  → heading for assignment → flips to a COVERED CALL
                                floored at the put strike (never below basis).
Opt Typ pills and Strike cells are COLOR-CODED so the book's state reads at a glance."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import streamlit as st

from services import gsheet, option_chain, yahoo
from logic import csp_pricing
from ui.rules_card import rules_card


# ── parsers / formatters ─────────────────────────────────────────────────────
def _parse_date(x) -> date | None:
    s = str(x).strip()
    if not s or s in ("—", "-", "nan"):
        return None
    for fmt in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d", "%m-%d-%y", "%m-%d-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _num(x) -> float:
    try:
        s = str(x).replace("$", "").replace(",", "").replace("%", "").strip()
        return float(s) if s not in ("", "—", "-", "nan", "#REF!", "#N/A") else 0.0
    except Exception:
        return 0.0


def _fridays(n: int = 10) -> list[date]:
    """The next `n` option-expiry Fridays, starting with this week's (or today if Friday)."""
    today = date.today()
    d = today + timedelta(days=(4 - today.weekday()) % 7)        # Mon=0 … Fri=4
    return [d + timedelta(days=7 * i) for i in range(n)]


def _nearest_idx(dates: list[date], dte_target: int) -> int:
    today = date.today()
    return min(range(len(dates)), key=lambda i: abs((dates[i] - today).days - dte_target))


def _fri_label(d: date) -> str:
    return f"{d:%a %-m/%-d} · {(d - date.today()).days}d"


def _money(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _m2(v: float) -> str:
    return f"${v:,.2f}"


def _sell_px(r, use_last: bool) -> float:
    """Expected sell premium = the BID — what you actually collect when you sell to open
    (Jigar Nov 5: bid, not the old (bid+mid)/2 blend). Falls back to last/mark only in the
    quote-less pass (illiquid strikes with no bid)."""
    bid = _num(r.get("bid"))
    if bid <= 0:
        return (_num(r.get("last")) or _num(r.get("mark"))) if use_last else 0.0
    return bid


def _liquid(r, max_ratio: float = 2.5) -> bool:
    """Reject junk-spread / dead strikes (ask > max_ratio × bid). A one-sided quote
    (bid, no ask) is kept — you can still sell at the bid."""
    bid = _num(r.get("bid"))
    if bid <= 0:
        return False
    ask = _num(r.get("ask"))
    return True if ask <= 0 else ask <= bid * max_ratio


@st.cache_data(ttl=120, show_spinner=False)
def _pick(stock: str, spot: float, kind: str, target_delta: float, dte_target: int,
          floor: float = 0.0, max_aor: float = 0.0) -> dict | None:
    """The `kind` ('call'/'put') strike nearest `target_delta` at the expiry nearest
    `dte_target`. prem = (bid+mid)/2 blend; liquidity-guarded. `floor` (for a flipped
    ITM put → covered call) keeps strike ≥ floor.

    `max_aor` (a %, 0 = off) CAPS the annualized return: if the Δ-pick's AOR exceeds it,
    the strike is pushed further OTM (richest strike still ≤ cap) — lower premium but
    MORE upside room (higher call strike / lower put collateral). Returns the pick or None."""
    if spot <= 0:
        return None
    # CBOE FIRST: one bulk request per stock returns the whole chain with real delta/IV,
    # ~15-min delayed. Far faster than RH (one HTTP call PER CONTRACT) across the whole book —
    # and a planning/projection tool doesn't need live-to-the-second marks.
    df = option_chain.load_chain(stock, max_dte=dte_target + 14,
                                 lo_band=0.05, hi_band=0.45, cboe_first=True)
    if df.empty or "type" not in df.columns:
        return None
    side = df[df["type"] == kind]
    if side.empty:
        return None
    prev_close = _num(side["prev_close"].iloc[0]) if "prev_close" in side.columns else 0.0
    chg = _num(side["chg_pct"].iloc[0]) if "chg_pct" in side.columns else 0.0
    dtes = sorted(side["dte"].unique(), key=lambda d: abs(int(d) - dte_target))
    for use_last in (False, True):              # pass 1 = bid-only; pass 2 = last/mark fallback
        for d in dtes:
            best, bd, cheapest, cands = None, 9e9, None, []
            for _, r in side[side["dte"] == d].iterrows():
                k = _num(r.get("strike")); dte = int(r.get("dte") or 0)
                if not use_last and not _liquid(r):
                    continue
                prem = _sell_px(r, use_last)
                if k <= 0 or prem <= 0 or dte <= 0:
                    continue
                if floor and k < floor:          # covered call must clear the assignment basis
                    continue
                dl = _num(r.get("delta"))
                if dl == 0:                      # feed has no greeks → estimate from the row's IV
                    ivv = _num(r.get("iv"))
                    if ivv > 0:
                        pdd = csp_pricing.bs_put_delta(spot, k, dte, ivv)
                        if pdd is not None:
                            dl = (pdd + 1.0) if kind == "call" else pdd
                adl = dl if kind == "call" else abs(dl)
                if adl <= 0:
                    continue
                row = {"strike": k, "delta": adl, "prem": prem, "dte": dte,
                       "exp": str(r.get("expiry")), "approx": use_last,
                       "aor": csp_pricing.aor(prem, k, dte),
                       "prev_close": prev_close, "chg_pct": chg}
                cands.append(row)
                if cheapest is None or k < cheapest["strike"]:
                    cheapest = row
                diff = abs(adl - target_delta)
                if diff < bd:
                    bd, best = diff, row
            if best is not None:
                # AOR cap: if the Δ-pick is richer than max_aor, step further OTM for more upside —
                # take the richest strike still within the cap; if none qualify, the furthest OTM.
                if max_aor and best.get("aor") and best["aor"] > max_aor:
                    capped = [r for r in cands if r.get("aor") and r["aor"] <= max_aor]
                    best = (max(capped, key=lambda r: r["aor"]) if capped
                            else min(cands, key=lambda r: r.get("aor") or 9e9))
                return best
            if floor and cheapest is not None:   # nothing near Δ above the floor → lowest above it
                return cheapest
    return None


# ── Step 1: POPULATE — build the row skeleton from TradeLog (fast, no chains) ──
def _populate() -> dict:
    df = gsheet.tradelog()
    if df.empty:
        return {"empty": "TradeLog is empty.", "rows": []}
    cols = {col.strip(): col for col in df.columns}

    def cell(row, name):
        col = cols.get(name)
        return row[col] if col is not None else ""

    groups: dict[tuple, dict] = {}
    put_strikes: dict[tuple, list] = {}       # (stock,acct) → OPEN put strikes  (ITM-put detect / floor)
    call_strikes: dict[tuple, list] = {}      # (stock,acct) → OPEN call strikes (ITM-call detect)
    leap_cash: dict[str, float] = {}          # acct → Σ LEAP Cash Reserve
    leap_ct: dict[str, int] = {}              # acct → LEAP leg count
    cash_by_acct: dict[str, float] = {}       # acct → Σ CASH Cash Reserve
    cur_by_stock: dict[str, float] = {}
    for _, row in df.iterrows():
        stock = str(cell(row, "Stock")).strip().upper()
        acct = str(cell(row, "Account")).strip().upper()
        status = str(cell(row, "Status")).upper()
        opt = str(cell(row, "Opt Typ")).strip().upper()
        cur = _num(cell(row, "Current Price"))
        if cur > 0 and stock not in cur_by_stock:
            cur_by_stock[stock] = cur
        if not status.startswith("OPEN"):
            continue
        qty = _num(cell(row, "Qty"))
        if stock == "CASH":                                   # cash → summary only
            cash_by_acct[acct] = cash_by_acct.get(acct, 0.0) + _num(cell(row, "Cash Reserve"))
            continue
        if opt == "LEAP":                                     # LEAP → summary only (count + cash reserve)
            leap_cash[acct] = leap_cash.get(acct, 0.0) + _num(cell(row, "Cash Reserve"))
            leap_ct[acct] = leap_ct.get(acct, 0) + 1
            continue
        if opt not in ("CALL", "PUT") or not stock:
            continue
        k = _num(cell(row, "Strike Price"))
        exp0 = _parse_date(cell(row, "Exp Date"))          # the leg's EXISTING expiry (roll-off batch)
        g = groups.setdefault((stock, acct, opt, exp0), {"qty": 0.0, "strikes": []})
        g["qty"] += qty
        if k > 0:
            g["strikes"].append(k)                        # this position's own (original) strike(s)
        if opt == "PUT" and k > 0:
            put_strikes.setdefault((stock, acct), []).append(k)
        elif opt == "CALL" and k > 0:
            call_strikes.setdefault((stock, acct), []).append(k)

    rows = [{"stock": s, "acct": a, "typ": t, "exp": e, "qty": g["qty"], "cur": cur_by_stock.get(s, 0.0),
             "ostrike": (min(g["strikes"]) if g.get("strikes") else None),
             "omulti": len(set(g.get("strikes", []))) > 1}
            for (s, a, t, e), g in groups.items()]
    # Stock → Account → Opt Typ (Call before Put), matching Income.gs populate order.
    rows.sort(key=lambda r: (r["stock"], r["acct"], r["typ"]))
    return {"empty": None, "rows": rows, "put_strikes": put_strikes, "call_strikes": call_strikes,
            "leap_cash": leap_cash, "leap_ct": leap_ct, "cash_by_acct": cash_by_acct,
            "cur_by_stock": cur_by_stock}


# ── Step 2: PRICE — fill each row off the live chain (slow) ───────────────────
def _build_legs(pop: dict, call_delta, put_delta, call_dte, put_dte, progress=None,
                max_aor: float = 0.0) -> list[dict]:
    price = call_delta is not None
    put_strikes = pop["put_strikes"]; call_strikes = pop["call_strikes"]
    legs: list[dict] = []
    total = len(pop["rows"])
    for i, r in enumerate(pop["rows"], 1):
        stock, acct, typ, qty = r["stock"], r["acct"], r["typ"], r["qty"]
        if price and progress:
            progress(i, total, stock)
        spot = r["cur"] or 0.0
        sh = int(round(qty)) * 100
        leg = {"stock": stock, "acct": acct, "typ": typ, "qty": qty, "shares": sh, "cur": spot,
               "flip": False, "itm": False, "strike": None, "prem": None, "delta": None,
               "dte": None, "exp": None, "aor": None, "approx": False, "chg_pct": None,
               "pl": 0.0, "cash": 0.0, "exp0": r.get("exp"),
               "ostrike": r.get("ostrike"), "omulti": r.get("omulti", False)}
        if not price:
            legs.append(leg)
            continue
        if spot <= 0:                             # sheet Current Price blank → live Yahoo quote
            spot = yahoo.get_price(stock) or 0.0
            leg["cur"] = spot

        def fill(s):
            leg.update(strike=s["strike"], prem=s["prem"], delta=s["delta"], dte=s["dte"],
                       exp=s["exp"], aor=s["aor"], approx=s["approx"], chg_pct=s["chg_pct"])

        if typ == "CALL":
            itm_ks = [k for k in call_strikes.get((stock, acct), []) if spot and spot > k]
            if itm_ks:                            # ITM call → called away, no next cycle
                leg.update(itm=True, strike=min(itm_ks), prem=0.0, dte=0, aor=0.0)
            else:
                s = _pick(stock, spot, "call", call_delta, call_dte, max_aor=max_aor)
                if s:
                    fill(s)
        else:  # PUT
            itm_ks = [k for k in put_strikes.get((stock, acct), []) if spot and spot < k]
            if itm_ks:                            # ITM put → flip to covered call floored at put strike
                leg["flip"] = True; leg["typ"] = "CALL→"
                s = _pick(stock, spot, "call", call_delta, call_dte, floor=max(itm_ks), max_aor=max_aor)
                if s:
                    fill(s)
            else:
                s = _pick(stock, spot, "put", put_delta, put_dte, max_aor=max_aor)
                if s:
                    fill(s)

        if leg["strike"]:
            leg["pl"] = (leg["prem"] or 0) * qty * 100            # premium $ this cycle
            leg["cash"] = leg["strike"] * qty * 100               # cash reserved / collateral
        legs.append(leg)
    return legs


def _income_rules(c: dict) -> None:
    rules_card(c,
               "Re-prices your <b>entire open book</b> at a Δ / DTE you choose, then shows "
               "what the account becomes <b>if every leg plays out this cycle</b> — priced at the "
               "<b>bid</b> you actually collect.",
               [("Refresh", "builds the table from TradeLog — every OPEN Call & Put, combined by Stock · Account · type"),
                ("Go", "pulls the chains and prices every row at your settings"),
                ("Call strike", "nearest your Call Δ at the expiry nearest Call DTE"),
                ("Put strike", "nearest your Put Δ at the expiry nearest Put DTE"),
                ("Max AOR %", "caps annualized return — if the Δ-pick is richer, the strike steps "
                              "further OTM (more upside room); lower it (45 → 36) to free upside"),
                ("ITM call", "strike < spot → called away: real strike shown, premium 0"),
                ("ITM put", "strike > spot → flips to a covered call floored at the put strike (never below basis)"),
                ("Projected", "account today + premium collected + upside to strike (calls called away)"),
                ("to ATH", "how far the projection still sits below the account's all-time high (🏆 if it clears it)"),
                ("Return", "reg% = P/L ÷ Cash Reserved · AOR% = reg × 365 ÷ cash-weighted DTE")])


def _ath_seg(c: dict, proj: float, ath: float, hero: bool = False) -> str:
    """'short from ATH' chip: how far the PROJECTED portfolio still sits below its
    all-time high (or above, if the cycle takes it to a new high)."""
    if ath <= 0 or proj <= 0:
        return ""
    gap = ath - proj
    fs = "12.5px" if hero else "11px"
    if gap > 0:
        return (f"<span style='font-size:{fs};font-weight:900;color:{c['neg']};'>"
                f"▼ {_money(gap)} to ATH · {gap / ath * 100:.1f}%</span>")
    return (f"<span style='font-size:{fs};font-weight:900;color:{c['pos']};'>"
            f"🏆 {_money(-gap)} above ATH</span>")


def _proj_html(c: dict, label: str, today: float, prem: float, upside: float,
               hero: bool = False, ath: float = 0.0) -> str:
    """One projected-portfolio card: today → projected (today + premium + called-away upside),
    plus how far that projection still sits below the account's all-time high."""
    gain = prem + upside
    proj = today + gain
    pct = (gain / today * 100) if today else 0.0
    size = "30px" if hero else "21px"
    pad = "12px 18px" if hero else "10px 14px"
    athseg = _ath_seg(c, proj, ath, hero)
    athsub = (f" &nbsp;·&nbsp; {athseg}" if athseg else "")
    if today > 0:
        big = _money(proj)
        side = (f"<span style='font-size:{'15px' if hero else '13px'};font-weight:900;color:{c['pos']};'>"
                f"+{_money(gain)} · +{pct:.1f}%</span>")
        sub = (f"{label} today {_money(today)} &nbsp;·&nbsp; +prem {_money(prem)} "
               f"&nbsp;·&nbsp; +upside {_money(upside)}{athsub}")
    else:
        big = f"+{_money(gain)}"
        side = f"<span style='font-size:12px;font-weight:700;color:{c['muted']};'>this cycle · base loads live</span>"
        sub = f"{label} +prem {_money(prem)} &nbsp;·&nbsp; +upside {_money(upside)}"
    lbl = ("" if hero else
           f"<div style='font-size:10px;font-weight:900;letter-spacing:.4px;color:{c['muted']};margin-bottom:3px;'>{label}</div>")
    return (f"<div style='background:{c['panel']};border:1px solid {c['border']};border-left:3px solid "
            f"{c.get('warn', c['accent'])};border-radius:12px;padding:{pad};margin:2px 0 10px;'>{lbl}"
            f"<div style='display:flex;align-items:baseline;justify-content:space-between;gap:16px;flex-wrap:wrap;'>"
            f"<div style='display:flex;align-items:baseline;gap:10px;'>"
            f"<span style='font-size:{size};font-weight:950;color:{c['text']};'>{big}</span>{side}</div>"
            f"<div style='font-size:11.5px;font-weight:600;color:{c['muted']};'>{sub}</div>"
            f"</div></div>")


def render(c: dict) -> None:
    # ── control bar: Δ steppers · expiry dropdowns · Go (price) · Refresh (rebuild) ──
    cc1, cc2, cma, cc3, cc4, cg, crf = st.columns(
        [1.0, 1.0, 1.0, 0.95, 0.95, 0.8, 0.85], vertical_alignment="bottom")
    cd_i = cc1.number_input("Call Δ", min_value=5, max_value=50, value=25, step=5, key="inc_cd")
    pd_i = cc2.number_input("Put Δ", min_value=5, max_value=50, value=25, step=5, key="inc_pd")
    maxaor_i = cma.number_input("Max AOR %", min_value=10, max_value=100, value=45, step=1,
                                key="inc_maxaor",
                                help="Caps annualized return — lower it to push strikes further "
                                     "OTM for MORE upside room (e.g. 45 → 36)")
    fris = _fridays()
    didx = _nearest_idx(fris, 21)
    c_exp = cc3.selectbox("Call expiry", fris, index=didx, format_func=_fri_label, key="inc_cexp")
    p_exp = cc4.selectbox("Put expiry", fris, index=didx, format_func=_fri_label, key="inc_pexp")
    cdte_v = (c_exp - date.today()).days
    pdte_v = (p_exp - date.today()).days
    go = cg.button("▶ Go", use_container_width=True, type="primary",
                   help="Pull the option chains + price every row at these settings")
    refresh = crf.button("↻ Refresh", use_container_width=True,
                         help="Rebuild the table from TradeLog (fast — no chains)")

    # Step 1 — POPULATE on first visit and on ↻ Refresh (a Refresh drops prior pricing).
    if refresh:
        st.cache_data.clear()
        st.session_state.pop("inc_committed", None)
        st.session_state["inc_pop"] = _populate()
    if "inc_pop" not in st.session_state:
        st.session_state["inc_pop"] = _populate()

    # Step 2 — PRICE on ▶ Go: commit the settings + pull fresh chains.
    if go:
        st.cache_data.clear()
        st.session_state["inc_committed"] = {"cd": int(cd_i), "pd": int(pd_i),
                                             "cdte": int(cdte_v), "pdte": int(pdte_v),
                                             "maxaor": int(maxaor_i)}

    pop = st.session_state.get("inc_pop") or {}
    if pop.get("empty"):
        st.info(pop["empty"]); return
    if not pop.get("rows"):
        st.info("No open Call/Put positions found. Press ↻ Refresh to rebuild from TradeLog."); return

    committed = st.session_state.get("inc_committed")
    priced = bool(committed)
    if priced:
        call_delta = committed["cd"] / 100.0
        put_delta = committed["pd"] / 100.0
        call_dte, put_dte = committed["cdte"], committed["pdte"]
        max_aor = float(committed.get("maxaor") or 0)
        csel, psel = f"{committed['cd']}Δ", f"{committed['pd']}Δ"
        _total = len(pop["rows"])
        _bar = st.progress(0.0, text=f"Pulling option chains… 0/{_total}")

        def _on(i, total, stock):
            _bar.progress(i / total, text=f"Pricing {stock} … {i}/{total}")

        legs = _build_legs(pop, call_delta, put_delta, call_dte, put_dte,
                           progress=_on, max_aor=max_aor)
        _bar.empty()
    else:
        legs = _build_legs(pop, None, None, None, None)      # skeleton only
        csel = psel = ""

    # ── Projected portfolio header (meaningful once priced) ──
    if priced:
        cells = gsheet.monitor_board_cells()
        cap_ira = (cells.get("ira", {}) or {}).get("cap") or 0.0
        cap_llc = (cells.get("llc", {}) or {}).get("cap") or 0.0
        ath_ira = (cells.get("ira", {}) or {}).get("ath") or 0.0
        ath_llc = (cells.get("llc", {}) or {}).get("ath") or 0.0
        inc = [L for L in legs if L["strike"]]

        def _pu(acct):
            """(premium, upside) for one account, or all accounts when acct is None."""
            sub = [L for L in inc if acct is None or L["acct"] == acct]
            prem = sum(L["pl"] for L in sub)
            # upside = shares called away: appreciation spot → call strike. Only NATIVE calls
            # (shares you hold); a flipped ITM put owns no shares yet → premium only.
            up = sum(max(0.0, L["strike"] - L["cur"]) * L["shares"]
                     for L in sub if L["typ"] == "CALL" and not L["flip"] and L["cur"])
            return prem, up

        prem_t, up_t = _pu(None)
        prem_i, up_i = _pu("IRA")
        prem_l, up_l = _pu("LLC")
        covered = len(inc)

        # non-wheel (retirement) sleeve — SAME source as the Cockpit THIS YEAR card:
        # Rollover + Roth "now" = live SPY × shares. These hold no options, so they're FLAT in
        # the projection (they add to today AND to projected equally → pure base, no gain).
        ext = gsheet.monitor_externals()
        ty = {d.get("label"): d for d in (ext.get("this_year") or []) if d.get("label")}
        nonwheel = (ty.get("Rollover", {}).get("now") or 0.0) + (ty.get("Roth", {}).get("now") or 0.0)
        wheel_today = cap_ira + cap_llc
        grand_today = wheel_today + nonwheel

        # 🌐 GRAND TOTAL equation hero — same layout as the Recovery tool:
        #   Current portfolio + Premium + Upside = Projected.
        _accent = c.get("accent", c["text"])
        _raised = c.get("raised", c["panel"])
        g_gain = prem_t + up_t
        g_proj = grand_today + g_gain
        g_pct = (g_gain / grand_today * 100) if grand_today else 0.0

        def _eqcell(lbl, val, col):          # one labelled term in the equation row
            return (f"<div style='padding:7px 15px;'>"
                    f"<div style='font-size:9.5px;font-weight:800;letter-spacing:.5px;"
                    f"color:{c['muted']};text-transform:uppercase;'>{lbl}</div>"
                    f"<div style='font-size:16px;font-weight:900;color:{col};"
                    f"font-variant-numeric:tabular-nums;margin-top:2px;'>{val}</div></div>")

        def _op(sym):                        # the + / = operators between terms
            return (f"<div style='display:flex;align-items:center;padding:0 4px;font-size:16px;"
                    f"font-weight:800;color:{c['muted']};'>{sym}</div>")

        eq = (f"<div style='display:inline-flex;align-items:stretch;flex-wrap:wrap;margin-top:10px;"
              f"border:1px solid {c['border']};border-radius:10px;overflow:hidden;background:{_raised};'>"
              f"{_eqcell('Current portfolio', _money(grand_today), c['text'])}{_op('+')}"
              f"{_eqcell('Premium', '+' + _money(prem_t), c['pos'])}{_op('+')}"
              f"{_eqcell('Upside', '+' + _money(up_t), c['pos'])}{_op('=')}"
              f"{_eqcell('Projected', _money(g_proj), _accent)}</div>")

        chip = (f"all {covered} legs called · calls {csel} · puts {psel}"
                + (f" · cap {int(max_aor)}%" if max_aor else ""))
        retnote = (f"<div style='font-size:10.5px;color:{c['muted']};margin-top:8px;'>"
                   f"current = {_money(wheel_today)} wheel + {_money(nonwheel)} retirement "
                   f"(Rollover + Roth, flat — no options)</div>" if nonwheel else "")

        st.markdown(
            f"<div style='background:{c['panel']};border:1px solid {c['border']};border-left:3px solid "
            f"{_accent};border-radius:12px;padding:12px 18px;margin:4px 0 12px;'>"
            f"<div style='display:flex;align-items:center;gap:10px;flex-wrap:wrap;'>"
            f"<span style='font-size:11px;font-weight:900;letter-spacing:.4px;color:{_accent};'>"
            f"🌐 TOTAL PORTFOLIO</span>"
            f"<span style='font-size:10.5px;font-weight:700;color:{c['muted']};background:{_raised};"
            f"border:1px solid {c['border']};border-radius:20px;padding:2px 11px;'>{chip}</span></div>"
            f"<div style='display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-top:6px;'>"
            f"<span style='font-size:30px;font-weight:950;color:{c['text']};'>{_money(g_proj)}</span>"
            f"<span style='font-size:14px;font-weight:900;color:{c['pos']};background:{c['pos']}1f;"
            f"border-radius:8px;padding:3px 10px;'>+{_money(g_gain)} · +{g_pct:.1f}%</span></div>"
            f"{eq}{retnote}</div>", unsafe_allow_html=True)
        # wheel sleeve (IRA+LLC) — was the hero, now the second line
        st.markdown(_proj_html(c, "IRA+LLC wheel", wheel_today, prem_t, up_t, ath=ath_ira + ath_llc),
                    unsafe_allow_html=True)
        ci, cl = st.columns(2)
        ci.markdown(_proj_html(c, "IRA", cap_ira, prem_i, up_i, ath=ath_ira), unsafe_allow_html=True)
        cl.markdown(_proj_html(c, "LLC", cap_llc, prem_l, up_l, ath=ath_llc), unsafe_allow_html=True)
    else:
        st.info(f"Table built from TradeLog — {len(pop['rows'])} open legs. "
                f"Press ▶ Go to pull the chains and price every row.")

    # ── summary (collapsible, closed by default) + positions table ──
    with st.expander("📊 Summary · LLC / IRA / Total", expanded=False):
        _summary(c, legs, pop["leap_cash"], pop["leap_ct"], pop["cash_by_acct"], priced)

    # result filters (table only — summary + projected stay full-book)
    fa, ft, _fsp = st.columns([1.0, 1.0, 3.0])
    f_acct = fa.selectbox("Account", ["All", "IRA", "LLC"], index=0, key="inc_facct")
    f_typ = ft.selectbox("Opt Type", ["All", "Call", "Put"], index=0, key="inc_ftyp")
    shown = [L for L in legs
             if (f_acct == "All" or L["acct"] == f_acct)
             and (f_typ == "All" or f_typ.upper() in L["typ"])]
    _positions(c, shown, priced)
    _income_rules(c)


# ── LLC / IRA / Total summary (matches Income.gs buildIncomeSummary M:P) ──────
def _summary(c: dict, legs: list[dict], leap_cash: dict, leap_ct: dict, cash_by_acct: dict,
             priced: bool = True) -> None:
    accts = ["LLC", "IRA", "TOTAL"]
    dash3 = ["—", "—", "—"]      # $/return rows aren't computed until the book is priced

    def match(a):
        return [L for L in legs if a == "TOTAL" or L["acct"] == a]

    def agg(a, typ=None):
        """(P/L, cash, Σ dte·cash) for account a, optional type filter."""
        pl = csh = dcash = 0.0
        for L in match(a):
            if typ and typ not in L["typ"]:
                continue
            pl += L["pl"]; csh += L["cash"]; dcash += (L["dte"] or 0) * L["cash"]
        return pl, csh, dcash

    def ret(a, typ=None):
        pl, csh, dcash = agg(a, typ)
        reg = (pl / csh * 100) if csh else 0.0
        aor = (pl * 365 / dcash * 100) if dcash else 0.0     # cash-weighted annualized %
        return f"{reg:.1f}% / {aor:.0f}%" if csh else "—"

    def cnt(a, typ):
        if typ == "LEAP":
            n = leap_ct.get(a, 0) if a != "TOTAL" else sum(leap_ct.values())
        else:
            n = sum(1 for L in match(a) if typ in L["typ"])
        tot = len(match(a)) + (leap_ct.get(a, 0) if a != "TOTAL" else sum(leap_ct.values()))
        return f"{(n / tot * 100):.0f}%" if tot else "0%"

    def leapc(a):
        return leap_cash.get(a, 0.0) if a != "TOTAL" else sum(leap_cash.values())

    def cashd(a):
        return cash_by_acct.get(a, 0.0) if a != "TOTAL" else sum(cash_by_acct.values())

    def reserved(a):
        return sum(L["cash"] for L in match(a)) + leapc(a)

    rows = [
        ("Cash Reserved", [_money(reserved(a)) for a in accts] if priced else dash3, c["text"], 800),
        ("Total P/L", [_money(agg(a)[0]) for a in accts] if priced else dash3, c["pos"], 900),
        ("Total Return", [ret(a) for a in accts] if priced else dash3, c.get("warn", c["text"]), 800),
        ("Call P/L", [_money(agg(a, "CALL")[0]) for a in accts] if priced else dash3, c["text"], 700),
        ("Call Return", [ret(a, "CALL") for a in accts] if priced else dash3, c["muted"], 700),
        ("Put P/L", [_money(agg(a, "PUT")[0]) for a in accts] if priced else dash3, c["text"], 700),
        ("Put Return", [ret(a, "PUT") for a in accts] if priced else dash3, c["muted"], 700),
        ("Put %", [cnt(a, "PUT") for a in accts], c["muted"], 700),
        ("Call %", [cnt(a, "CALL") for a in accts], c["muted"], 700),
        ("LEAP %", [cnt(a, "LEAP") for a in accts], c["muted"], 700),
    ]
    cash_rows = []
    for a in accts:
        resv = reserved(a); csh = cashd(a)
        # Cash % / Deployed need the priced collateral; show $ cash always, the rest only when priced.
        cash_rows.append((csh,
                          (csh / resv * 100) if (priced and resv) else None,
                          (resv + csh) if priced else None))
    gold = c.get("gold", "#f5d36b")

    hdr = "".join(f"<th style='background:{c['raised']};color:{c['text']};border:1px solid {c['border']};"
                  f"padding:7px 14px;text-align:{'left' if i == 0 else 'right'};font-weight:800;"
                  f"font-size:12px;'>{h}</th>" for i, h in enumerate(["SUMMARY", "LLC", "IRA", "TOTAL"]))
    body = ""
    for label, vals, col, fw in rows:
        tds = (f"<td style='border:1px solid {c['border']};padding:6px 14px;color:{c['text']};"
               f"font-weight:800;font-size:12.5px;'>{label}</td>")
        for v in vals:
            tds += (f"<td style='border:1px solid {c['border']};padding:6px 14px;text-align:right;"
                    f"color:{col};font-weight:{fw};font-size:12.5px;'>{v}</td>")
        body += f"<tr style='background:{c['panel']};'>{tds}</tr>"
    for i, label in enumerate(["Cash $", "Cash %", "Cash Deployed"]):
        tds = (f"<td style='border:1px solid {c['border']};padding:6px 14px;color:{gold};"
               f"font-weight:900;font-size:12.5px;'>{label}</td>")
        for cr_ in cash_rows:
            if i == 0:
                v = _money(cr_[0])
            elif i == 1:
                v = f"{cr_[1]:.0f}%" if cr_[1] is not None else "—"
            else:
                v = _money(cr_[2]) if cr_[2] is not None else "—"
            tds += (f"<td style='border:1px solid {c['border']};padding:6px 14px;text-align:right;"
                    f"color:{gold};font-weight:900;font-size:12.5px;'>{v}</td>")
        body += f"<tr style='background:{c.get('panel2', c['raised'])};'>{tds}</tr>"
    st.markdown(f"<div style='overflow:auto;border:1px solid {c['border']};border-radius:10px;margin:4px 0 14px;'>"
                f"<table style='border-collapse:collapse;width:100%;'>"
                f"<thead><tr>{hdr}</tr></thead><tbody>{body}</tbody></table></div>", unsafe_allow_html=True)


# ── positions table (A–L sheet layout) with color-coded Opt-Typ pills + strikes ──
def _positions(c: dict, legs: list[dict], priced: bool) -> None:
    gold = c.get("gold", "#f5c518")
    hdrs = ("STOCK", "ACCOUNT", "OPT TYP", "CURRENT PRICE", "ORIG STRIKE", "STRIKE PRICE", "PREM",
            "QTY", "PROFIT LOSS", "AOR", "CASH RESERVED")
    # per-group column header (repeated inside each expiry group so each batch reads as its own table)
    ghdr = "".join(f"<td style='background:{c['panel']};color:{c['muted']};"
                   f"border:1px solid {c['border']};padding:6px 12px;text-align:{'left' if i < 3 else 'right'};"
                   f"font-weight:800;font-size:10.5px;letter-spacing:.3px;white-space:nowrap;'>{h}</td>"
                   for i, h in enumerate(hdrs))
    dash = "…" if priced else "—"

    def _row_html(L):                       # one leg → one <tr>
        base = "Put" if "PUT" in L["typ"] else "Call"
        # Opt-Typ pill: Call = gold, Put = green, ITM / flipped = orange (in-transition).
        if L["itm"] or L["flip"]:
            pbg, pfg = c.get("warn", "#d97706"), "#101820"
        elif base == "Call":
            pbg, pfg = gold, "#101820"
        else:
            pbg, pfg = c["pos"], "#ffffff"
        tag = " called" if L["itm"] else " flip→CC" if L["flip"] else ""
        pill = (f"<span style='background:{pbg};color:{pfg};padding:2px 9px;border-radius:5px;"
                f"font-size:11px;font-weight:800;'>{base}</span>"
                + (f"<span style='font-size:10px;color:{c['muted']};font-weight:700;'>{tag}</span>" if tag else ""))

        s = L["strike"]
        if L["itm"] or L["flip"]:
            strike_col = c["neg"]
        elif s and L["cur"]:
            strike_col = c["pos"] if (("CALL" in L["typ"] and s >= L["cur"])
                                      or ("PUT" in L["typ"] and s <= L["cur"])) else c["neg"]
        else:
            strike_col = c["muted"]
        strike_html = (dash if not s else
                       f"{_m2(s)}"
                       + (f" <span style='font-size:10px;color:{c['muted']};font-weight:600;'>Δ{L['delta']:.2f}</span>"
                          if L["delta"] is not None else "")
                       + (f" <span style='font-size:9px;color:{c['muted']};'>~est</span>" if L["approx"] else ""))

        aor_txt = (f"{L['aor']:.0f}%" if (L["cash"] and L["aor"]) else dash)
        # ORIG STRIKE = this position's existing strike in TradeLog (where it sits today).
        ostr = L.get("ostrike")
        ostr_txt = (_m2(ostr) + ("·+" if L.get("omulti") else "")) if ostr else "—"
        cells = [
            (L["stock"], "left", c["text"], 800),
            (L["acct"], "left", c["muted"], 700),
            (pill, "left", c["text"], 700),
            (_m2(L["cur"]) if L["cur"] else "—", "right", c["muted"], 600),
            (ostr_txt, "right", c["muted"], 700),
            (strike_html, "right", strike_col, 800),
            (_m2(L["prem"]) if L["prem"] is not None else dash, "right", c["muted"], 600),
            (f"{int(L['qty'])}", "right", c["muted"], 600),
            (_money(L["pl"]) if L["strike"] else dash, "right", c["pos"] if L["pl"] > 0 else c["muted"], 800),
            (aor_txt, "right", c.get("warn", c["text"]), 800),
            (_money(L["cash"]) if L["cash"] else dash, "right", c["text"], 700),
        ]
        tds = "".join(f"<td style='border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
                      f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:13px;'>{v}</td>"
                      for v, al, cl, fw in cells)
        return f"<tr style='background:{c['panel']};'>{tds}</tr>"

    # ── group the legs by their EXISTING expiry (the roll-off batch) ──
    ncol = len(hdrs)
    today = date.today()
    groups: dict[object, list] = {}
    for L in legs:
        groups.setdefault(L.get("exp0"), []).append(L)
    order = sorted(groups.keys(), key=lambda e: (e is None, e or date.max))

    def _tcell(v, al, cl, fw):
        return (f"<td style='border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
                f"color:{cl};font-weight:{fw};white-space:nowrap;font-size:13px;"
                f"background:{c['raised']};'>{v}</td>")

    body = ""
    spacer = f"<tr><td colspan='{ncol}' style='border:none;background:transparent;height:16px;padding:0;'></td></tr>"
    for gi, e in enumerate(order):
        members = groups[e]
        prem_g = sum(L["pl"] for L in members if L["strike"])
        up_g = sum(max(0.0, L["strike"] - L["cur"]) * L["shares"] for L in members
                   if L["strike"] and L["typ"] == "CALL" and not L["flip"] and L["cur"])
        cash_g = sum(L["cash"] for L in members)
        qty_g = sum(L["qty"] for L in members)
        dte = (e - today).days if isinstance(e, date) else None
        label = e.strftime("%b %d, %Y") if isinstance(e, date) else "No expiry date"
        when = (f" · in {dte}d" if (dte is not None and dte >= 0)
                else (f" · {abs(dte)}d ago" if dte is not None else ""))
        # group header: date · count on the left, PREMIUM + UPSIDE for the batch on the right
        ghead = (f"<tr><td colspan='{ncol}' style='background:{c['raised']};border:1px solid {c['border']};"
                 f"padding:9px 14px;'>"
                 f"<span style='font-size:13.5px;font-weight:900;color:{c['text']};'>📅 {label}{when}</span>"
                 f"<span style='font-size:11px;font-weight:700;color:{c['muted']};'>"
                 f" &nbsp;·&nbsp; {len(members)} positions</span>"
                 f"<span style='float:right;font-size:12.5px;font-weight:800;'>"
                 f"<span style='color:{c['muted']};'>PREMIUM </span>"
                 f"<span style='color:{c['pos']};'>+{_money(prem_g)}</span>"
                 f" &nbsp;·&nbsp; <span style='color:{c['muted']};'>UPSIDE </span>"
                 f"<span style='color:{c['pos']};'>+{_money(up_g)}</span></span></td></tr>")
        members_sorted = sorted(members, key=lambda L: (L["stock"], L["acct"], L["typ"]))
        rows_html = "".join(_row_html(L) for L in members_sorted)
        # TOTAL footer for the batch (premium = Σ projected P/L, cash = Σ reserved)
        trow = (_tcell("TOTAL", "left", c["text"], 900) + _tcell("", "left", c["muted"], 600)
                + _tcell("", "left", c["muted"], 600) + _tcell("", "right", c["muted"], 600)
                + _tcell("", "right", c["muted"], 600) + _tcell("", "right", c["muted"], 600)
                + _tcell("", "right", c["muted"], 600)
                + _tcell(f"{int(qty_g)}", "right", c["muted"], 700)
                + _tcell(_money(prem_g), "right", c["pos"], 900)
                + _tcell("", "right", c["muted"], 600)
                + _tcell(_money(cash_g), "right", c["text"], 900))
        # each batch = its own mini-table: [gap] · title bar · its own column header · rows · TOTAL
        body += (spacer if gi else "") + ghead + f"<tr>{ghdr}</tr>" + rows_html + f"<tr>{trow}</tr>"

    # no vertical cap — every expiry batch lays out in full down the page (scroll the page);
    # only horizontal overflow scrolls (wide table). Nested 760px scroll hid later batches.
    st.markdown(f"<div style='overflow-x:auto;overflow-y:visible;'>"
                f"<table style='border-collapse:collapse;width:max-content;min-width:100%;'>"
                f"<tbody>{body}</tbody></table></div>", unsafe_allow_html=True)
    st.caption("Grouped by each leg's current expiry (its roll-off batch). PREMIUM + UPSIDE per batch in the "
               "header. Opt Typ: Call gold · Put green · orange = in-transition. STRIKE green = OTM, red = ITM.")
