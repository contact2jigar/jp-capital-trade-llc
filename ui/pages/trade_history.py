"""🕰️ Trade History — a lookback / research tool.

Pick a Year + Month(s) and see exactly what you traded in that window — great for
studying "how did I do when the market was bad?" (e.g. June–July 2026). It reads
the TradeLog, filters to the chosen period, and for every leg pulls the UNDERLYING's
price on the Open Date and on the Close Date (from Yahoo history) so you can see how
the stock moved under you during the trade.

Two steps, like the other tools:
  • ↻ Refresh  → rebuild the picker options from TradeLog (fast).
  • ▶ Load     → filter to Year/Month(s)/Account and pull the open/close-date
                 underlying prices (progress bar per stock).

Columns (exactly the research set requested):
  STOCK · ACCOUNT · OPT TYP · CLOSE DATE · OPEN DATE · EXPIRY · PRICE @OPEN ·
  PRICE @CLOSE · INIT PREM · RETURN · QTY · PROFIT LOSS · CASH RESERVED
A compact strip up top rolls up the period: trades · P/L · premium · win rate."""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta

import streamlit as st

from services import gsheet
from ui.rules_card import rules_card

# Fidelity "Accounts_History.csv" → our accounts, and the OCC option-symbol parser.
_FID_ACCT = {"Traditional IRA": "IRA", "Limited Liability Company": "LLC"}
_OCC = re.compile(r"-([A-Z]+)(\d{2})(\d{2})(\d{2})([CP])(\d+(?:\.\d+)?)$")

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ── parsers / formatters ─────────────────────────────────────────────────────
def _parse_date(x) -> date | None:
    s = str(x).strip()
    if not s or s in ("—", "-", "nan", "NaN"):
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


def _money(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _m2(v: float) -> str:
    return f"${v:,.2f}"


def _d(d: date | None) -> str:
    return f"{d:%-m/%-d/%y}" if d else "—"


# ── underlying price on a given date (nearest trading day) ───────────────────
@st.cache_data(ttl=3600, show_spinner=False)
def _hist_closes(stock: str, start_iso: str, end_iso: str) -> dict:
    """{date-iso → adj close} for `stock` over [start, end]. {} on failure."""
    try:
        import yfinance as yf
        df = yf.Ticker(stock).history(start=start_iso, end=end_iso,
                                      interval="1d", auto_adjust=True)
        if df is None or df.empty or "Close" not in df:
            return {}
        return {d.date().isoformat(): float(c)
                for d, c in df["Close"].dropna().items()}
    except Exception:
        return {}


def _price_on(closes: dict, d: date | None) -> float | None:
    """Close on `d`, else the nearest prior trading day (walk back ≤6d),
    else the nearest following day (≤6d). None if the window has no data."""
    if not closes or d is None:
        return None
    for delta in range(0, 7):               # d, d-1, … d-6
        k = (d - timedelta(days=delta)).isoformat()
        if k in closes:
            return closes[k]
    for delta in range(1, 7):               # d+1 … d+6
        k = (d + timedelta(days=delta)).isoformat()
        if k in closes:
            return closes[k]
    return None


# ── Step 1: read + normalize every TradeLog leg (fast, no network) ────────────
@st.cache_data(ttl=300, show_spinner=False)
def _all_rows() -> list[dict]:
    df = gsheet.tradelog()
    if df.empty:
        return []
    cols = {col.strip(): col for col in df.columns}

    def cell(row, name):
        col = cols.get(name)
        return row[col] if col is not None else ""

    out: list[dict] = []
    for _, row in df.iterrows():
        stock = str(cell(row, "Stock")).strip().upper()
        opt = str(cell(row, "Opt Typ")).strip().upper()
        if not stock or stock == "CASH" or opt in ("", "NAN"):
            continue
        out.append({
            "stock": stock,
            "acct": str(cell(row, "Account")).strip().upper(),
            "typ": opt,
            "status": str(cell(row, "Status")).strip().upper(),
            "close": _parse_date(cell(row, "Close Date")),
            "open": _parse_date(cell(row, "Open Date")),
            "exp": _parse_date(cell(row, "Exp Date")),
            "strike": _num(cell(row, "Strike Price")),
            "prem": _num(cell(row, "Init Prem")),
            "ret": _num(cell(row, "Return")),
            "qty": _num(cell(row, "Qty")),
            "pl": _num(cell(row, "Profit Loss")),
            "cash": _num(cell(row, "Cash Reserve")),
        })
    return out


def _years(rows: list[dict]) -> list[int]:
    ys = {d.year for r in rows for d in (r["close"], r["open"]) if d}
    return sorted(ys, reverse=True) or [date.today().year]


def _strike(v: float) -> str:
    if not v:
        return "—"
    return f"${int(v)}" if float(v).is_integer() else f"${v:g}"


# ── Fidelity reconcile ────────────────────────────────────────────────────────
def _combine_fidelity(files) -> bytes:
    """Merge several Fidelity exports (each a quarter) into one CSV. Keeps the first
    header, concatenates every data row, and dedupes exact duplicates so overlapping
    quarters don't double-count."""
    header = None
    seen: set = set()
    out: list = []
    for f in files:
        try:
            txt = f.getvalue().decode("utf-8", "ignore").splitlines()
        except Exception:
            continue
        hi = next((i for i, l in enumerate(txt) if l.startswith("Run Date,")), None)
        if hi is None:
            continue
        if header is None:
            header = txt[hi]
        for l in txt[hi + 1:]:
            if not l.strip() or l in seen:
                continue
            seen.add(l)
            out.append(l)
    if header is None:
        return b""
    return ("\n".join([header] + out)).encode("utf-8")


@st.cache_data(ttl=3600, show_spinner=False)
def _fid_coverage(data: bytes):
    """(earliest, latest) Run Date in the merged file — for the 'covering …' caption."""
    try:
        text = data.decode("utf-8", "ignore").splitlines()
    except Exception:
        return None
    hi = next((i for i, l in enumerate(text) if l.startswith("Run Date,")), None)
    if hi is None:
        return None
    ds = [_parse_date(r.get("Run Date")) for r in csv.DictReader(io.StringIO("\n".join(text[hi:])))]
    ds = [d for d in ds if d]
    return (min(ds), max(ds)) if ds else None


# ── parse the real OPEN / CLOSE / premium / outcome ──────────────────────────
@st.cache_data(ttl=3600, show_spinner=False)
def _parse_fidelity(data: bytes) -> dict:
    """Parse a Fidelity 'Accounts_History.csv' into a map of the TRUE contract facts,
    keyed exactly by what we can match on reliably:
        key = (ACCT, TICKER, 'C'|'P', strike, exp-iso)     ← from the OCC Symbol
    value = {open, close, days, prem (qty-wtd Price$), amt, qty, fills, kind}
      kind ∈ {expired, assigned, closed, open}  ← "did I lose the stock?" at the end.
    Open/close dates come from the Run Date of the SOLD-OPEN and the closing leg, so
    they're authoritative even when the TradeLog's own dates were mis-recorded."""
    try:
        text = data.decode("utf-8", "ignore").splitlines()
    except Exception:
        return {}
    hi = next((i for i, l in enumerate(text) if l.startswith("Run Date,")), None)
    if hi is None:
        return {}
    rows = list(csv.DictReader(io.StringIO("\n".join(text[hi:]))))
    asof_re = re.compile(r"AS OF (\d{2})-(\d{2})-(\d{2})")

    opens: dict = {}
    closes: dict = {}
    assigns: dict = {}     # (acct, ticker, strike) → {date, px}  ← the real fill at assignment
    for r in rows:
        act = (r.get("Action", "") or "")
        sym = (r.get("Symbol", "") or "").strip()
        acct = _FID_ACCT.get((r.get("Account", "") or "").strip())
        if not acct:
            continue
        rd = _parse_date(r.get("Run Date"))

        # Assignment STOCK legs carry the real transacted price (= strike) + the "AS OF" date.
        if "ASSIGNED PUTS" in act or "ASSIGNED CALLS" in act:
            tkr = sym.upper()
            px = _num(r.get("Price ($)"))
            if tkr and px > 0:
                am = asof_re.search(act)
                ad = (datetime.strptime("-".join(am.groups()), "%m-%d-%y").date()
                      if am else rd)
                assigns[(acct, tkr, round(px, 2))] = {"date": ad, "px": px}
            continue

        m = _OCC.search(sym)
        if not m:
            continue
        tkr, yy, mm, dd, cp, strike = m.groups()
        key = (acct, tkr, cp, round(float(strike), 2), f"20{yy}-{mm}-{dd}")
        if "SOLD OPENING" in act:
            q = abs(int(float(r.get("Quantity") or 0)))
            px = _num(r.get("Price ($)"))
            o = opens.setdefault(key, {"px": [], "qty": 0, "amt": 0.0, "odates": []})
            o["px"].append((q, px))
            o["qty"] += q
            o["amt"] += _num(r.get("Amount ($)"))
            if rd:
                o["odates"].append(rd)
        elif "BOUGHT CLOSING" in act or "EXPIRED" in act or "ASSIGNED" in act:
            kind = ("closed" if "BOUGHT CLOSING" in act
                    else "expired" if "EXPIRED" in act else "assigned")
            prev = closes.get(key)
            if prev is None or (rd and (prev["cdate"] is None or rd >= prev["cdate"])):
                closes[key] = {"cdate": rd, "kind": kind}

    out: dict = {}
    for key, o in opens.items():
        acct, tkr, cp, strike, _exp = key
        qty = o["qty"] or 1
        wavg = sum(q * p for q, p in o["px"]) / qty
        cl = closes.get(key, {})
        kind = cl.get("kind", "open")
        od = min(o["odates"]) if o["odates"] else None
        cd = cl.get("cdate")
        # when assigned, prefer the real "AS OF" date + capture the real assignment price
        assign_px = None
        if kind == "assigned":
            ag = assigns.get((acct, tkr, strike))
            if ag:
                assign_px = ag["px"]
                if ag.get("date"):
                    cd = ag["date"]
        out[key] = {
            "open": od, "close": cd,
            "days": (cd - od).days if (od and cd) else None,
            "prem": wavg, "amt": o["amt"], "qty": o["qty"], "fills": len(o["px"]),
            "kind": kind, "assign_px": assign_px,
        }
    return out


@st.cache_data(ttl=3600, show_spinner=False)
def _share_assigns(data: bytes) -> dict:
    """(acct, ticker) → sorted [(assign_date, price)] from the 'YOU BOUGHT ASSIGNED PUTS'
    legs. This is the price you were PUT the shares at — your cost basis for the lot the
    covered call is written against."""
    try:
        text = data.decode("utf-8", "ignore").splitlines()
    except Exception:
        return {}
    hi = next((i for i, l in enumerate(text) if l.startswith("Run Date,")), None)
    if hi is None:
        return {}
    rows = list(csv.DictReader(io.StringIO("\n".join(text[hi:]))))
    asof_re = re.compile(r"AS OF (\d{2})-(\d{2})-(\d{2})")
    out: dict = {}
    for r in rows:
        act = (r.get("Action", "") or "")
        if "BOUGHT ASSIGNED PUTS" not in act:
            continue
        acct = _FID_ACCT.get((r.get("Account", "") or "").strip())
        tkr = (r.get("Symbol", "") or "").strip().upper()
        px = _num(r.get("Price ($)"))
        if not acct or not tkr or px <= 0:
            continue
        am = asof_re.search(act)
        ad = (datetime.strptime("-".join(am.groups()), "%m-%d-%y").date()
              if am else _parse_date(r.get("Run Date")))
        out.setdefault((acct, tkr), []).append((ad, px))
    for k in out:
        out[k].sort(key=lambda t: t[0] or date.min)
    return out


def _basis_for(leg: dict, shares: dict) -> float | None:
    """The cost basis the covered call sits on: the most recent put-assignment price for
    (account, stock) on/before the leg's open date; else the earliest known assignment."""
    lots = shares.get((leg["acct"], leg["stock"]))
    if not lots:
        return None
    od = leg.get("disp_open") or leg.get("open")
    prior = [px for d, px in lots if (od is None or d is None or d <= od)]
    return prior[-1] if prior else lots[0][1]


def _fid_key(leg: dict):
    """Build the Fidelity match key for one TradeLog leg (None if unmatchable)."""
    typ = leg["typ"]
    cp = "P" if "PUT" in typ else "C" if "CALL" in typ else None
    exp, strike = leg["exp"], leg.get("strike") or 0.0
    if cp is None or exp is None or strike <= 0:
        return None
    return (leg["acct"], leg["stock"], cp, round(strike, 2), exp.isoformat())


def _outcome(leg: dict, f: dict | None, c: dict) -> tuple[str, str]:
    """(label, color) for the OUTCOME cell — the 'did I lose the stock?' answer. With a Fidelity
    match it uses the real fill; otherwise it falls back to the TradeLog 'Status' column so the
    base view still shows Assigned / Called away / Expired on every row."""
    is_call = "CALL" in leg["typ"] or "LEAP" in leg["typ"]
    assign_col = c.get("gold", c["accent"]) if is_call else c.get("warn", c["text"])
    if f is None:
        st = str(leg.get("status", "")).strip().upper()
        if st.startswith("ASSI"):                        # sheet 'Assinged' → shares changed hands
            return ("Called away" if is_call else "Assigned", assign_col)
        if st.startswith("CALL"):                        # sheet literally 'Called'
            return ("Called away", c.get("gold", c["accent"]))
        if "EXPIR" in st:
            return ("Expired · kept", c["pos"])
        if st in ("CLOSED", "BOUGHT", "ROLLED"):
            return ("Bought back", c["muted"])
        if st in ("OPEN", ""):
            return ("Open", c["muted"])
        return (st.title(), c["muted"])
    kind = f.get("kind", "open")
    if kind == "expired":
        return ("Expired · kept", c["pos"])          # kept the stock, premium clean
    if kind == "assigned":
        label = "Called away" if is_call else "Assigned"
        ap = f.get("assign_px")
        if ap:
            label += f" @ {_strike(ap)}"             # the real assignment price (= strike)
        return (label, c.get("gold", c["accent"]) if is_call else c.get("warn", c["text"]))
    if kind == "closed":
        return ("Bought back", c["muted"])
    return ("Still open?", c["muted"])


# ── rules card ───────────────────────────────────────────────────────────────
def _history_rules(c: dict) -> None:
    rules_card(c,
               "A <b>lookback / research</b> tool: pick a Year + Month(s) and see exactly "
               "what you traded then — with the <b>underlying's price on the Open and Close "
               "dates</b> so you can see how the stock moved under you.",
               [("Year / Month", "which period to study — pick one or more months (empty = whole year)"),
                ("Account / Opt Type", "narrow to IRA or LLC, and to Call / Put / LEAP"),
                ("Load", "filters by Close Date, then pulls the open/close-date underlying prices (Yahoo history)"),
                ("Price @Open / @Close", "the STOCK's price on those dates — the % under @Close is its move across the trade"),
                ("Return / P/L", "straight from your TradeLog — what you actually booked"),
                ("Strip", "period roll-up: trades · total P/L · total premium · win rate")],
               title="How this tool reads your history", sub="the rules")


def render(c: dict) -> None:
    rows_all = st.session_state.get("hist_rows")
    if rows_all is None:
        rows_all = st.session_state["hist_rows"] = _all_rows()

    # ── control bar ──
    years = _years(rows_all)
    yidx = years.index(date.today().year) if date.today().year in years else 0
    all_stocks = sorted({r["stock"] for r in rows_all})
    cc1, cc2, cc3, cc4, cc5, cg, crf = st.columns(
        [0.8, 1.6, 0.85, 0.85, 1.5, 0.85, 0.85], vertical_alignment="bottom")
    year = cc1.selectbox("Year", years, index=yidx, key="hist_year")
    months = cc2.multiselect("Month(s)", _MONTHS, default=[], key="hist_months",
                             help="Pick one or more — leave empty for the whole year")
    acct = cc3.selectbox("Account", ["All", "IRA", "LLC"], index=0, key="hist_acct")
    otyp = cc4.selectbox("Opt Type", ["All", "Call", "Put", "LEAP"], index=0, key="hist_otyp")
    stock_sel = cc5.multiselect("Stock", all_stocks, default=[], key="hist_stock",
                                help="Pick one or more to trace a single stock's whole history — empty = all")
    load = cg.button("▶ Load", use_container_width=True, type="primary",
                     help="Filter + pull the open/close-date underlying prices")
    refresh = crf.button("↻ Refresh", use_container_width=True,
                         help="Reload the TradeLog (fast)")

    # ── Fidelity reconcile (optional): upload one OR MORE Accounts_History.csv files ──
    # Fidelity only exports a quarter at a time — so drop in several (Q3'25, Q4'25, Q1'26…)
    # and the tool merges + dedupes them into one long history.
    ups = st.file_uploader(
        "⬆ Fidelity Accounts_History.csv — drop in one or more quarterly exports; they're "
        "merged into real Open · Close · Days · Premium · Outcome · Basis (did it get called away?)",
        type=["csv"], accept_multiple_files=True, key="hist_fid")
    combined = _combine_fidelity(ups) if ups else b""
    fid_map = _parse_fidelity(combined) if combined else {}
    share_map = _share_assigns(combined) if combined else {}
    if combined:
        cov = _fid_coverage(combined)
        st.caption(f"✓ Merged {len(ups)} Fidelity file{'s' if len(ups) != 1 else ''}"
                   + (f" · covering {cov[0]:%-m/%-d/%y} → {cov[1]:%-m/%-d/%y}" if cov else "")
                   + f" · {len(fid_map)} option contracts, {len(share_map)} assigned lots.")

    if refresh:
        st.cache_data.clear()
        st.session_state["hist_rows"] = rows_all = _all_rows()
        st.session_state.pop("hist_committed", None)

    if load:
        st.session_state["hist_committed"] = {
            "year": int(year), "months": list(months), "acct": acct, "otyp": otyp,
            "stocks": list(stock_sel)}

    committed = st.session_state.get("hist_committed")
    if not committed:
        st.info("Pick a Year + Month(s), then press ▶ Load to pull the history.")
        _history_rules(c)
        return

    # ── filter to the committed period (by Close Date — when the trade was realized) ──
    use_close = True
    mset = {_MONTHS.index(m) + 1 for m in committed["months"]}      # empty = whole year
    yr = committed["year"]

    def in_window(r):
        d = r["close"] if use_close else r["open"]
        if d is None or d.year != yr:
            return False
        return (not mset) or (d.month in mset)

    want_typ = committed.get("otyp", "All").upper()      # ALL / CALL / PUT / LEAP

    def typ_ok(r):
        return want_typ == "ALL" or want_typ in r["typ"]

    sset = set(committed.get("stocks") or [])      # empty = all stocks
    legs = [r for r in rows_all
            if in_window(r) and typ_ok(r)
            and (committed["acct"] == "All" or r["acct"] == committed["acct"])
            and (not sset or r["stock"] in sset)]

    # ── reconcile against Fidelity: attach the real facts + "nice" display dates ──
    for r in legs:
        k = _fid_key(r)
        f = fid_map.get(k) if (k and fid_map) else None
        r["fid"] = f
        # Open/Close shown = Fidelity's authoritative date when matched, else the log's.
        r["disp_open"] = (f["open"] if f and f.get("open") else r["open"])
        r["disp_close"] = (f["close"] if f and f.get("close") else r["close"])
        # cost basis of the shares this call is written against (put-assignment price)
        r["basis"] = _basis_for(r, share_map) if share_map else None

    # drop placeholder/stub rows: $0 premium AND no Fidelity match → not a real option sale
    # (e.g. 1/1→12/31 basis-marker rows with −$1 P/L). Real sold options always have prem > 0.
    n_stub = sum(1 for r in legs if r["prem"] == 0 and not r.get("fid"))
    legs = [r for r in legs if not (r["prem"] == 0 and not r.get("fid"))]

    # group by EXPIRY (newest first), then stock A–Z inside each expiry batch
    legs.sort(key=lambda r: (r["exp"] or date.min, r["stock"]),
              reverse=False)
    legs.sort(key=lambda r: r["exp"] or date.min, reverse=True)

    period = f"{', '.join(committed['months']) or 'All'} {yr}"
    if not legs:
        extra = [committed["acct"]] if committed["acct"] != "All" else []
        if committed.get("otyp", "All") != "All":
            extra.append(committed["otyp"])
        st.warning(f"No trades found for {period}"
                   + (f" · {' · '.join(extra)}" if extra else "") + ".")
        _history_rules(c)
        return

    if not legs:
        st.warning(f"No real trades for {period} — hid {n_stub} placeholder/stub row"
                   f"{'s' if n_stub != 1 else ''} ($0 premium, no match).")
        _history_rules(c)
        return

    # ── pull underlying open/close prices per stock (one history call each) ──
    # use the "nice" display dates (Fidelity when matched) so the move is accurate.
    all_dates = [d for r in legs for d in (r["disp_open"], r["disp_close"]) if d]
    start_iso = (min(all_dates) - timedelta(days=6)).isoformat()
    end_iso = (max(all_dates) + timedelta(days=6)).isoformat()
    stocks = sorted({r["stock"] for r in legs})
    closes_by: dict[str, dict] = {}
    bar = st.progress(0.0, text=f"Pulling price history… 0/{len(stocks)}")
    for i, s in enumerate(stocks, 1):
        bar.progress(i / len(stocks), text=f"Pulling {s} … {i}/{len(stocks)}")
        closes_by[s] = _hist_closes(s, start_iso, end_iso)
    bar.empty()

    for r in legs:
        cb = closes_by.get(r["stock"], {})
        r["px_open"] = _price_on(cb, r["disp_open"])
        r["px_close"] = _price_on(cb, r["disp_close"])

    # ── summary strip ──
    n = len(legs)
    tot_pl = sum(r["pl"] for r in legs)
    # premium: Fidelity's confirmed credit when matched, else the logged Init Prem.
    tot_prem = sum(((r["fid"]["prem"] if r.get("fid") else r["prem"]) * r["qty"] * 100)
                   for r in legs)
    wins = sum(1 for r in legs if r["pl"] > 0)
    wr = wins / n * 100 if n else 0.0
    tot_cash = sum(r["cash"] for r in legs)
    avg_ret = sum(r["ret"] for r in legs) / n if n else 0.0

    chips = [
        ("PERIOD", period, c["text"]),
        ("TRADES", str(n), c["text"]),
        ("TOTAL P/L", _money(tot_pl), c["pos"] if tot_pl >= 0 else c["neg"]),
        ("PREMIUM", _money(tot_prem), c.get("gold", c["text"])),
        ("WIN RATE", f"{wr:.0f}%", c["pos"] if wr >= 50 else c.get("warn", c["text"])),
        ("AVG RETURN", f"{avg_ret:.1f}%", c.get("warn", c["text"])),
        ("CASH USED", _money(tot_cash), c["muted"]),
    ]
    if fid_map:
        matched = sum(1 for r in legs if r.get("fid"))
        chips.append(("FID MATCH", f"{matched}/{n}",
                      c["pos"] if matched == n else c.get("warn", c["text"])))
    cells = "".join(
        f"<div style='flex:1;min-width:92px;padding:8px 12px;border-right:1px solid {c['border']};'>"
        f"<div style='font-size:9.5px;font-weight:900;letter-spacing:.4px;color:{c['muted']};'>{lbl}</div>"
        f"<div style='font-size:17px;font-weight:950;color:{col};margin-top:2px;'>{val}</div></div>"
        for lbl, val, col in chips)
    st.markdown(
        f"<div style='display:flex;flex-wrap:wrap;background:{c['panel']};border:1px solid "
        f"{c['border']};border-left:3px solid {c.get('warn', c['accent'])};border-radius:12px;"
        f"overflow:hidden;margin:2px 0 12px;'>{cells}</div>", unsafe_allow_html=True)

    if n_stub:
        st.caption(f"ⓘ Hid {n_stub} placeholder row{'s' if n_stub != 1 else ''} "
                   f"($0 premium, no Fidelity match — basis-marker stubs, not real option sales).")

    # ⬇ download the currently filtered + priced rows as CSV (clean numbers for Excel)
    fname = (f"trade_history_{yr}_{'_'.join(committed['months']) or 'all'}"
             + (f"_{committed['acct']}" if committed['acct'] != 'All' else "")
             + (f"_{committed.get('otyp', 'All')}" if committed.get('otyp', 'All') != 'All' else "")
             + (f"_{'_'.join(committed.get('stocks'))}" if committed.get('stocks') else "")
             + ".csv")
    dlc, _dlsp = st.columns([1.15, 4.0])
    dlc.download_button("⬇ Download CSV", _legs_csv(legs), file_name=fname, mime="text/csv",
                        use_container_width=True, help=f"Export all {n} filtered trades to CSV")

    _positions(c, legs, bool(fid_map))
    _history_rules(c)


def _legs_csv(legs: list[dict]) -> str:
    """The filtered rows as a CSV string — raw numbers (no $/%, no formatting) so it opens
    clean in Excel/Sheets. Columns mirror the on-screen table + the Fidelity truth."""
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Stock", "Account", "Opt Type", "Strike", "Share Basis", "Strike vs Basis",
                "Px @Open", "Away %", "Open Date", "Close Date", "Expiry", "Days Held",
                "Fid Premium", "Outcome", "Assign Price", "Px @Close", "Underlying Move %",
                "Init Prem", "Return %", "Qty", "Profit/Loss", "Underwater @Open", "Cash Reserved"])
    for L in legs:
        base = "Put" if "PUT" in L["typ"] else "Call" if "CALL" in L["typ"] else L["typ"].title()
        f = L.get("fid")
        po, pc = L.get("px_open"), L.get("px_close")
        mv = ((pc / po - 1) * 100) if (po and pc and po > 0) else None
        aw = _away_pct(L)
        kind = (f.get("kind") if f else "")
        outcome = {"expired": "Expired/kept", "assigned": ("Called away" if base == "Call" else "Assigned"),
                   "closed": "Bought back", "open": "Still open?"}.get(kind, "no match" if f is None else "")
        basis = L.get("basis")
        gap = (L["strike"] - basis) if (basis and L.get("strike")) else None
        w.writerow([
            L["stock"], L["acct"], base, f"{L.get('strike', 0):g}" if L.get("strike") else "",
            f"{basis:g}" if basis else "", f"{gap:+.0f}" if gap is not None else "",
            f"{po:.2f}" if po else "", f"{aw:.1f}" if aw is not None else "",
            _d(L["disp_open"]), _d(L["disp_close"]), _d(L["exp"]),
            (f["days"] if (f and f.get("days") is not None) else ""),
            f"{f['prem']:.2f}" if f else "",
            outcome, (f"{f['assign_px']:g}" if (f and f.get("assign_px")) else ""),
            f"{pc:.2f}" if pc else "", f"{mv:.1f}" if mv is not None else "",
            f"{L['prem']:.2f}" if L["prem"] else "",
            f"{L['ret']:.1f}", int(L["qty"]), round(L["pl"], 2),
            (f"{basis - po:.2f}" if (basis and po and basis - po > 0) else ""),
            round(L["cash"], 2) if L["cash"] else "",
        ])
    return buf.getvalue()


# ── positions table (research column set, grouped by expiry) ──────────────────
def _away_pct(L: dict) -> float | None:
    """OTM cushion at open: how far the strike sat from the stock price the day it
    opened. + = sold out-of-the-money (cushion), − = sold in-the-money."""
    po, k = L.get("px_open"), L.get("strike") or 0.0
    if not po or po <= 0 or k <= 0:
        return None
    return ((k - po) / po * 100) if ("PUT" not in L["typ"]) else ((po - k) / po * 100)


def _positions(c: dict, legs: list[dict], fid_on: bool) -> None:
    gold = c.get("gold", "#f5c518")
    tint = "rgba(245,197,24,0.09)"          # faint gold wash for the Fidelity-sourced block

    # (header, align, is_fid_block)
    cols = [("STOCK", "left", 0), ("ACCOUNT", "left", 0), ("OPT TYP", "left", 0),
            ("STRIKE", "right", 0)]
    if fid_on:
        cols += [("BASIS", "right", 0)]                 # put-assignment price for the shares
    cols += [("PX @OPEN", "right", 0), ("AWAY%", "right", 0),
             ("OPEN", "right", 0), ("CLOSE", "right", 0), ("EXPIRY", "right", 0)]
    if fid_on:
        cols += [("DAYS", "right", 1), ("PREM", "right", 1), ("OUTCOME", "left", 1)]
    cols += [("PX @CLOSE", "right", 0), ("INIT PREM", "right", 0), ("RETURN", "right", 0),
             ("QTY", "right", 0), ("PROFIT LOSS", "right", 0)]
    if not fid_on:
        cols += [("OUTCOME", "left", 0)]                # Assigned / Called away / Expired (from Status)
    if fid_on:
        cols += [("UW @OPEN", "right", 0)]              # how far underwater (basis − px@open)
    cols += [("CASH RES", "right", 0)]
    ncol = len(cols)

    # ── grouped header band (so it's obvious which columns came from Fidelity) ──
    if fid_on:
        bands = [("CONTRACT", 5, 0), ("AT OPEN", 2, 0), ("DATES", 3, 0),
                 ("✦ FROM FIDELITY", 3, 1), ("RESULT", 7, 0)]
    else:
        bands = [("CONTRACT", 4, 0), ("AT OPEN", 2, 0), ("DATES", 3, 0), ("RESULT", 7, 0)]
    band = "".join(
        f"<th colspan='{span}' style='position:sticky;top:0;z-index:3;"
        f"background:{gold if fb else c['raised']};color:{'#101820' if fb else c['muted']};"
        f"border:1px solid {c['border']};padding:5px 12px;text-align:center;"
        f"font-weight:900;font-size:10.5px;letter-spacing:.6px;white-space:nowrap;'>{lbl}</th>"
        for lbl, span, fb in bands)
    head = "".join(
        f"<th style='position:sticky;top:28px;z-index:2;background:{c['raised']};color:{c['text']};"
        f"border:1px solid {c['border']};padding:8px 12px;text-align:{al};"
        f"font-weight:800;font-size:12px;white-space:nowrap;'>{h}</th>"
        for h, al, fb in cols)

    def td(v, al, cl, fw, fb=0):
        bg = f"background:{tint};" if fb else ""
        return (f"<td style='border:1px solid {c['border']};padding:7px 12px;text-align:{al};"
                f"color:{cl};font-weight:{fw};{bg}white-space:nowrap;font-size:13px;'>{v}</td>")

    rows = ""
    cur_exp = object()                        # sentinel so the first group always prints a header
    for L in legs:
        # ── expiry group header (count · premium · cash for the batch) ──
        if L["exp"] != cur_exp:
            cur_exp = L["exp"]
            grp = [g for g in legs if g["exp"] == cur_exp]
            gp = sum(((g["fid"]["prem"] if g.get("fid") else g["prem"]) * g["qty"] * 100) for g in grp)
            gc = sum(g["cash"] for g in grp)
            rows += (f"<tr><td colspan='{ncol}' style='background:{c['raised']};border:1px solid "
                     f"{c['border']};padding:6px 12px;font-weight:900;font-size:12px;color:{c['text']};'>"
                     f"▸ EXP {_d(cur_exp)}"
                     f"<span style='color:{c['muted']};font-weight:700;'>  ·  {len(grp)} trade"
                     f"{'s' if len(grp) != 1 else ''}  ·  prem {_money(gp)}  ·  cash {_money(gc)}</span>"
                     f"</td></tr>")

        base = "Put" if "PUT" in L["typ"] else "Call" if "CALL" in L["typ"] else L["typ"].title()
        pbg, pfg = ((gold, "#101820") if base == "Call"
                    else (c["pos"], "#ffffff") if base == "Put"
                    else (c.get("warn", "#d97706"), "#101820"))
        pill = (f"<span style='background:{pbg};color:{pfg};padding:2px 9px;border-radius:5px;"
                f"font-size:11px;font-weight:800;'>{base}</span>")

        f = L.get("fid")
        po, pc = L.get("px_open"), L.get("px_close")
        aw = _away_pct(L)
        aw_s = (f"<span style='color:{c['pos'] if aw >= 0 else c['neg']};'>"
                f"{'+' if aw >= 0 else ''}{aw:.1f}%</span>") if aw is not None else "—"
        # date confidence: solid + BOLD when Fidelity-verified, muted + light when it's the log's
        dcol = c["text"] if f else c["muted"]
        dfw = 800 if f else 500
        move = ""
        if po and pc and po > 0:
            mv = (pc / po - 1) * 100
            move = (f" <span style='font-size:9.5px;color:{c['pos'] if mv >= 0 else c['neg']};"
                    f"font-weight:700;'>{'+' if mv >= 0 else ''}{mv:.1f}%</span>")
        out_lbl, out_col = _outcome(L, f, c)

        # STRIKE with a small gap-vs-basis line (− = sold under basis = underwater CC)
        strike_html = _strike(L.get("strike"))
        basis = L.get("basis")
        if fid_on and basis and L.get("strike"):
            gap = L["strike"] - basis
            gcol = c["neg"] if gap < -0.01 else c["pos"] if gap > 0.01 else c.get("warn", c["text"])
            gtxt = ("±0" if abs(gap) < 0.01
                    else (f"-${abs(gap):,.0f}" if gap < 0 else f"+${gap:,.0f}"))
            strike_html += (f" <span style='font-size:9.5px;color:{gcol};font-weight:700;'>{gtxt}</span>")
        cells = [td(L["stock"], "left", c["text"], 800),
                 td(L["acct"], "left", c["muted"], 700),
                 td(pill, "left", c["text"], 700),
                 td(strike_html, "right", c["text"], 800)]
        if fid_on:
            cells.append(td(_strike(basis) if basis else "—", "right", c["muted"], 700))
        cells += [td(_m2(po) if po else "—", "right", c["text"], 700),
                  td(aw_s, "right", c["text"], 700),
                  td(_d(L["disp_open"]), "right", dcol, dfw),
                  td(_d(L["disp_close"]), "right", dcol, dfw),
                  td(_d(L["exp"]), "right", c["muted"], 600)]
        if fid_on:
            cells += [td(str(f["days"]) if (f and f.get("days") is not None) else "—", "right", c["text"], 700, 1),
                      td(_m2(f["prem"]) if f else "—", "right", gold if f else c["muted"], 800, 1),
                      td(out_lbl, "left", out_col, 800, 1)]
        cells += [td((_m2(pc) if pc else "—") + move, "right", c["text"], 700),
                  td(_m2(L["prem"]) if L["prem"] else "—", "right", c["muted"], 600),
                  td(f"{L['ret']:.1f}%", "right", c.get("warn", c["text"]), 800),
                  td(f"{int(L['qty'])}", "right", c["muted"], 600),
                  td(_money(L["pl"]), "right", c["pos"] if L["pl"] > 0 else c["neg"] if L["pl"] < 0 else c["muted"], 800)]
        if not fid_on:
            cells.append(td(out_lbl, "left", out_col, 800))
        if fid_on:
            # underwater at open: basis − stock price the day you wrote the call (per share)
            uw_html = "—"
            if basis and po:
                uw = basis - po
                if uw > 0.01:
                    uw_html = (f"-${uw:,.0f} <span style='font-size:9.5px;color:{c['neg']};"
                               f"font-weight:700;'>-{uw / basis * 100:.0f}%</span>")
                    cells.append(td(uw_html, "right", c["neg"], 800))
                else:
                    cells.append(td("above", "right", c["pos"], 700))
            else:
                cells.append(td("—", "right", c["muted"], 600))
        cells += [td(_money(L["cash"]) if L["cash"] else "—", "right", c["text"], 700)]
        # highlight the whole row when this option got ASSIGNED (put → acquired shares) or
        # CALLED AWAY (call → lost shares) — the moment stock changed hands.
        assigned = (bool(f and f.get("kind") == "assigned")
                    or str(L.get("status", "")).startswith("ASSI"))
        rowbg = "rgba(56,139,209,0.22)" if assigned else c["panel"]
        rows += f"<tr style='background:{rowbg};'>{''.join(cells)}</tr>"

    st.markdown(f"<div style='overflow:auto;max-height:860px;border:1px solid {c['border']};border-radius:9px;'>"
                f"<table style='border-collapse:collapse;width:max-content;min-width:100%;'>"
                f"<thead><tr>{band}</tr><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>",
                unsafe_allow_html=True)
    cap = ("Opt Typ: Call gold · Put green · LEAP orange.  STRIKE vs PX @OPEN → AWAY% is the "
           "OTM cushion the day you opened.  Grouped by expiry.  "
           "<b>OUTCOME</b> = what happened (Assigned · Called away · Expired · kept) straight from the "
           "TradeLog Status; the <b>CLOSE</b> date is when it happened.  "
           "🔵 Blue-highlighted rows = the option was ASSIGNED (put → you got the shares) or "
           "CALLED AWAY (call → shares left) — i.e. stock changed hands.")
    if fid_on:
        cap += ("  BASIS = the put-assignment price for those shares; the line under STRIKE is "
                "strike − basis (red = sold UNDER basis = underwater CC).  UW @OPEN = how far "
                "underwater the shares were the day you opened (basis − px@open).  Gold block = "
                "Fidelity truth: real OPEN/CLOSE dates, DAYS held, premium collected, and the "
                "OUTCOME (Expired = kept · Called away/Assigned @ the real fill price).")
    else:
        cap += "  Upload your Fidelity Accounts_History.csv above to add real dates, premium & outcome."
    st.caption(cap)
