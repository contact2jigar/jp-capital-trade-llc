"""Reference — JP Strategy v3 (LOCKED Nov 1, 2026).

The hedged-wheel rule. Short a 30Δ PUT (standard CSP), buy a hedge PUT closest to 10Δ that
keeps AOR-after-hedge ≥ 36%, and HOLD the hedge to expiration — no GTC. Proven on a 13-position
retrofit backtest of real Oct 2026 assignments: $34,158 saved on a $66,252 naked loss (52%
recovered), drawdown cut from −18.5% to −8.9%.

Source of truth = memory `jp-strategy-v3-nov-1-2026.md`. Keep this page in sync with it.
"""

from __future__ import annotations

import streamlit as st


def _sec(c: dict, accent: str, title: str, sub: str) -> str:
    return (f"<div style='display:flex;align-items:baseline;gap:10px;border-left:4px solid {accent};"
            f"padding:4px 0 4px 12px;margin:18px 0 8px'>"
            f"<span style='font-size:15px;font-weight:800;color:{c['text']};text-transform:uppercase;"
            f"letter-spacing:.03em'>{title}</span>"
            f"<span style='font-size:12px;color:{c.get('muted', '#888')}'>{sub}</span></div>")


def _rows(c: dict, accent: str, items: list) -> str:
    out = ""
    for n, head, tail in items:
        num = (f"<span style='display:inline-flex;align-items:center;justify-content:center;"
               f"min-width:20px;height:20px;border-radius:5px;background:{accent}22;color:{accent};"
               f"font-size:11px;font-weight:800;margin-right:10px'>{n}</span>" if n else
               f"<span style='color:{accent};margin-right:10px;font-weight:800'>•</span>")
        tailh = (f" <span style='color:{c.get('muted', '#888')};font-size:12px'>— {tail}</span>"
                 if tail else "")
        out += (f"<div style='display:flex;align-items:baseline;padding:4px 0 4px 14px;font-size:13px;"
                f"color:{c['text']}'>{num}<span><b>{head}</b>{tailh}</span></div>")
    return out


def _table(c: dict, cols: list[str], rows: list[list[str]], aligns: list[str] | None = None) -> str:
    b = c.get("muted", "#888")
    bsoft = c.get("border_soft", c.get("border", "#ddd"))
    raised = c.get("raised", c.get("panel", "#f3f3f3"))
    aligns = aligns or (["left"] + ["right"] * (len(cols) - 1))
    head = "".join(f"<th style='text-align:{a};color:{b};font-size:10px;font-weight:700;"
                   f"letter-spacing:.4px;text-transform:uppercase;padding:7px 12px;background:{raised};"
                   f"border-bottom:1px solid {bsoft}'>{h}</th>" for h, a in zip(cols, aligns))
    body = ""
    for r in rows:
        tds = "".join(f"<td style='text-align:{a};padding:7px 12px;border-bottom:1px solid {bsoft};"
                      f"color:{c['text']};font-size:13px'>{cell}</td>" for cell, a in zip(r, aligns))
        body += f"<tr>{tds}</tr>"
    return (f"<div style='overflow-x:auto;border:1px solid {bsoft};border-radius:10px;margin:4px 0 8px'>"
            f"<table style='width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def render(c: dict) -> None:
    b = c.get("muted", "#888")
    pos, neg, amb = c.get("pos", "#2f7e25"), c.get("neg", "#b62027"), c.get("gold", "#b8860b")
    blue = "#3b82f6"

    head = (f"<div style='font-size:22px;font-weight:800;color:{c['text']}'>JP Strategy v3</div>"
            f"<div style='font-size:14px;color:{pos};font-weight:700;margin-top:2px'>"
            f"LOCKED Nov 1, 2026 — the hedged wheel.</div>")

    onesent = (f"<div style='border-left:4px solid {pos};background:{pos}14;border-radius:8px;"
               f"padding:11px 14px;margin:12px 0 4px;font-size:13px;color:{c['text']};line-height:1.6'>"
               f"Short a <b>30Δ PUT</b> (standard CSP), buy a hedge PUT <b>closest to 10Δ</b> that keeps "
               f"<b>AOR after hedge ≥ 36%</b>, and <b>hold the hedge to expiration — NO GTC.</b> "
               f"The hedge is pure asymmetric crash insurance: small budgeted cost, uncapped payoff.</div>")

    rules = _sec(c, blue, "The 5 operational rules", "the whole strategy") + _rows(c, blue, [
        ("1", "Short strike: 30Δ PUT", "standard JP CSP, fat premium"),
        ("2", "Hedge strike: closest to 10Δ", "subject to AOR after hedge ≥ 36%"),
        ("3", "Preferred AOR-after-hedge band: 36–40%", "can go above if a true 10Δ fits"),
        ("4", "No GTC on hedge", "hold to expiration, always"),
        ("5", "Hedge DTE = short DTE", "match-DTE, keep it simple"),
    ])

    delta = _sec(c, amb, "Delta refresher", "PUT delta ≈ P(ITM), negative") + _table(
        c, ["Delta", "≈ P(ITM)", "Where strike sits", "Our use"],
        [["−0.50", "50%", "At-the-money", "Never — too close"],
         ["−0.30", "~30%", "Slightly OTM", "<b>SHORT</b> (sell for premium)"],
         ["−0.20", "~20%", "Further OTM", "—"],
         ["−0.10", "~10%", "Deep OTM", "<b>HEDGE</b> (buy crash protection)"],
         ["−0.05", "~5%", "Very deep OTM", "Too cheap, won't help"]],
        aligns=["left", "right", "left", "left"])

    whyaor = _sec(c, blue, "Why the 36–40% AOR floor", "sizing the hedge") + _rows(c, blue, [
        ("", "36% = CSP floor", "minimum acceptable return on reserve"),
        ("", "40% = comfortable cushion", "sweet spot = max affordable crash protection"),
        ("", "10Δ breaks 36%?", "step DOWN (further OTM) until floor respected"),
        ("", "10Δ gives > 40%?", "fine — cheap hedge, take the true 10Δ"),
    ])

    whygtc = _sec(c, pos, "Why NO GTC — let it ride", "proven on the backtest") + _table(
        c, ["Hedge mult at expiry", "Count", "%"],
        [["30×+", "1", "7.7%"],
         ["15–29×", "6", "46.2%"],
         ["10–14×", "2", "15.4%"],
         ["5–9×", "3", "23.1%"],
         ["0×", "1", "7.7%"]])
    whygtc += (f"<div style='padding:2px 0 6px 14px;font-size:13px;color:{c['text']};line-height:1.6'>"
               f"<b>69% of hedges exceeded 10× cost at expiration.</b> An 8× GTC fires early on the first "
               f"drop, then the stock keeps falling and we're hedgeless on the deeper crash. "
               f"<b>GTC captures 8× once; hold-to-expiration captured 15–40×</b> (CLS alone = 39×).</div>")

    proof = _sec(c, pos, "Backtest proof", "13 real Oct 2026 assignments") + _table(
        c, ["Metric", "Naked", "With JP hedge"],
        [["Total loss", f"<span style='color:{neg};font-weight:700'>−$66,252</span>",
          f"<span style='color:{neg};font-weight:700'>−$32,094</span>"],
         ["Saved", "—", f"<span style='color:{pos};font-weight:800'>+$34,158 (52%)</span>"],
         ["Drawdown", "−18.5%", "−8.9%"],
         ["Hedge cost / payoff", "—", "$2,652 → $36,810"]])

    workflow = _sec(c, amb, "Workflow — each new JP CSP", "step by step") + _rows(c, amb, [
        ("1", "Pick short strike at 30Δ", "standard framework"),
        ("2", "Base AOR = (prem × 365) / (strike × DTE) × 100", ""),
        ("3", "Scan PUT chain for hedge closest to 10Δ", ""),
        ("4", "AOR after = ((prem − hedge) × 365) / (strike × DTE) × 100", ""),
        ("5", "AOR after < 36%? → step DOWN until floor respected", ""),
        ("6", "Prefer the true 10Δ even if AOR after is 44–45%", ""),
        ("7", "Buy the hedge PUT", "match-DTE"),
        ("8", "DO NOT place a closing GTC on the hedge", ""),
        ("9", "Hold to expiration — worthless OR full intrinsic", ""),
        ("10", "Log to TradeLogJPStrategy tab", ""),
    ])

    obsolete = _sec(c, neg, "What v3 replaces", "deleted") + _rows(c, neg, [
        ("", "8× GTC on hedge", "deleted — hold to expiration"),
        ("", "4× / 8× / 15× GTC ladder", "deleted"),
        ("", "Hedge as weekly premium stream", "now batched at expiration"),
        ("", "Longer-DTE hedge variants", "match-DTE is simpler"),
        ("", "Strict 20–21% budget cap", "soft guide — AOR floor is the real cap"),
    ])

    note = (f"<div style='margin-top:16px;font-size:11px;color:{b};border-top:1px solid {c['border']};"
            f"padding-top:8px'>Memory: <code>jp-strategy-v3-nov-1-2026.md</code> · Trackers: "
            f"<code>JP_Backtest.html</code> (live) + <code>JP_Backtest_v1.html</code> (snapshot) · "
            f"Sheet: <code>TradeLogJPStrategy</code> tab. Keep this page in sync with memory.</div>")

    st.markdown(head + onesent + rules + delta + whyaor + whygtc + proof + workflow + obsolete + note,
                unsafe_allow_html=True)
