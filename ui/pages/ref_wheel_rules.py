"""Reference — JP Wheel Rules.

• 2.0 (default): the 6 rules Jigar distilled from the 2026 drawdown — just the rules, no proof.
• 1.0: the original unified checklist (8 CSP GATES + 4 WHEEL rules).
Source of truth = memory `six-lessons-drawdown-nov-28-2026.md` +
`eight-gates-already-existed-rayan-chase-nov-21-2026.md`.
"""

from __future__ import annotations

import streamlit as st

# ── 2.0 — the 6 drawdown rules (n, emoji, name, the-rule) ──
LESSONS = [
    (1, "🛡️", "Cash Vault",           "30% of all-time-high wheel capital, always in cash — never deployed."),
    (2, "🎯", "Weekly Goal",          "No overtrading. Weekly goal = 30% of wheel capital ÷ 52. Hit it, then stop."),
    (3, "🧮", "40-40-20 Rule",        "Core / Growth / Spec — never 100% one thing. Cluster caps hold."),
    (4, "🛟", "JP Put Hedge",         "Every Growth/AI put gets a 10Δ hedge — take it only if AOR after hedge ≥ 24–27%."),
    (5, "📐", "30Δ Rule",             "Every short call and short put ≥ 30Δ — always, never 15–20Δ."),
    (6, "🧢", "2.5% Cap Per Name",    "Any single name, IRA + LLC combined, ≤ 2.5% of wheel capital. Duplicates OK only if the combined stays under."),
]

# ── 1.0 — the original unified checklist (n, emoji, name, what-it-enforces, is_gate) ──
RULES = [
    (1,  "🛡️", "Cash Vault",         "30% of ATH always in cash — never deployed. It saved the book.", True),
    (2,  "📊", "VIX Allocation",     "Cash target set by the VIX regime band (more fear → more cash).", True),
    (3,  "🧮", "40-40-20",           "Core / Growth / Spec — never 100% one thing. Cluster caps hold.", True),
    (4,  "🎯", "Entry Setup",        "Path A or Path B confirmed before any new entry.", True),
    (5,  "💰", "AOR Floor",          "CSP annualized return ≥ 30% — else the capital sits.", True),
    (6,  "🚦", "CC Breaker",         "CC + LEAP < 30% of capital — above it, freeze new writes.", True),
    (7,  "⚖️", "Cap",                "≤ 5% of capital in any single stock.", True),
    (8,  "🪜", "Ladder Deployment",  "Deploy ⅓ of the gap-cash per week — never all at once.", True),
    (9,  "🛟", "JP Hedge",           "Short 30Δ + long 10Δ put, 36–40% AOR. It never closes.", False),
    (10, "📅", "4 Weeks, Not 3",     "Write 28 DTE — lower strike, more premium, same AOR.", False),
    (11, "✅", "Assigned = CC Now",  "Covered call at 30Δ the moment shares land. No waiting.", False),
    (12, "📉", "Room to DCA",        "Fewer lots now, so a −40% drop is buyable later.", False),
]


def render(c: dict) -> None:
    b = c.get("muted", "#888")
    text = c["text"]
    pos = c.get("pos", "#2f7e25")
    neg = c.get("neg", "#b62027")
    gold = c.get("gold", "#b8860b")
    border = c.get("border", "#e3e3e3")
    raised = c.get("raised", c.get("panel", "#f3f3f3"))
    row_a = c.get("panel", "#141922")
    row_b = raised

    st.markdown(f"<div style='font-size:23px;font-weight:800;color:{text}'>JP Wheel Rules</div>",
                unsafe_allow_html=True)
    view = st.radio("Version", ["The 6 Rules", "1.0 · Checklist"],
                    horizontal=True, label_visibility="collapsed", key="wheel_rules_view")

    if view == "The 6 Rules":
        _render_lessons(c, b, text, pos, gold, border, row_a, row_b)
    else:
        _render_checklist(c, b, text, pos, neg, gold, border, raised, row_a, row_b)


def _weekly_goal_desc(default: str) -> str:
    """Live weekly goal = 30% of wheel (IRA+LLC) capital ÷ 52, from the cached board data.
    Falls back to the formula-only text if the board can't be loaded."""
    try:
        from ui.pages import command_center as cc

        data = cc.board_data()
        r = data["r"]
        cap = (r["ira"].get("wcap") or 0) + (r["llc"].get("wcap") or 0)   # wheel capital (cap − vault)
        wk = cap * 0.30 / 52
        if wk > 0:
            return f"No overtrading. Weekly goal = ${wk:,.0f} (30% of wheel capital ÷ 52). Hit it, then stop."
    except Exception:
        pass
    return default


def _render_lessons(c, b, text, pos, gold, border, row_a, row_b) -> None:
    sub = (f"<div style='font-size:14px;color:{pos};font-weight:700;margin:4px 0 2px'>"
           f"What the 2026 drawdown taught — the 6 rules, nothing else.</div>")

    head = (f"<tr>"
            f"<th style='width:46px;text-align:center;padding:8px 10px;color:{b};"
            f"font-size:10px;letter-spacing:.5px;border-bottom:2px solid {border};'>#</th>"
            f"<th style='text-align:left;padding:8px 12px;color:{b};font-size:10px;"
            f"letter-spacing:.5px;border-bottom:2px solid {border};'>RULE</th>"
            f"<th style='text-align:left;padding:8px 12px;color:{b};font-size:10px;"
            f"letter-spacing:.5px;border-bottom:2px solid {border};'>THE RULE</th></tr>")

    rows = head
    for i, (n, emoji, name, desc) in enumerate(LESSONS):
        if n == 2:
            desc = _weekly_goal_desc(desc)
        bg = row_a if i % 2 == 0 else row_b
        rows += (
            f"<tr style='background:{bg};'>"
            f"<td style='text-align:center;padding:13px 10px;font-weight:800;color:{gold};"
            f"border-left:3px solid {gold};border-bottom:1px solid {border};'>{n}</td>"
            f"<td style='padding:13px 12px;border-bottom:1px solid {border};white-space:nowrap;'>"
            f"<span style='font-size:16px;'>{emoji}</span>&nbsp;&nbsp;"
            f"<span style='font-size:15px;font-weight:800;color:{text};'>{name}</span></td>"
            f"<td style='padding:13px 12px;font-size:14px;color:{text};border-bottom:1px solid {border};'>{desc}</td>"
            f"</tr>")

    table = (f"<div style='overflow-x:auto;border:1px solid {border};border-radius:12px;margin:14px 0 8px;'>"
             f"<table style='border-collapse:collapse;width:100%;min-width:480px;'>{rows}</table></div>")

    note = (f"<div style='margin-top:12px;font-size:12px;color:{b};line-height:1.7;'>"
            f"Distilled from the 2026 drawdown. The original 8-gate + 4-wheel checklist is under "
            f"<b>1.0 · Checklist</b>.</div>")

    st.markdown(sub + table + note, unsafe_allow_html=True)


def _render_checklist(c, b, text, pos, neg, gold, border, raised, row_a, row_b) -> None:
    sub = (f"<div style='font-size:14px;color:{pos};font-weight:700;margin:4px 0 2px'>"
           f"The 8 gates + the drawdown lessons — one checklist. Miss a gate → no trade.</div>")

    rows = (f"<tr>"
            f"<th style='width:46px;text-align:center;padding:8px 10px;background:{raised};color:{b};"
            f"font-size:10px;letter-spacing:.5px;border-bottom:2px solid {border};'>#</th>"
            f"<th style='text-align:left;padding:8px 12px;background:{raised};color:{b};font-size:10px;"
            f"letter-spacing:.5px;border-bottom:2px solid {border};'>RULE</th>"
            f"<th style='text-align:left;padding:8px 12px;background:{raised};color:{b};font-size:10px;"
            f"letter-spacing:.5px;border-bottom:2px solid {border};'>WHAT IT ENFORCES</th>"
            f"<th style='width:78px;text-align:center;padding:8px 10px;background:{raised};color:{b};"
            f"font-size:10px;letter-spacing:.5px;border-bottom:2px solid {border};'>TYPE</th></tr>")

    for i, (n, emoji, name, desc, gate) in enumerate(RULES):
        bg = row_a if i % 2 == 0 else row_b
        accent = gold if gate else pos
        tag = (f"<span style='font-size:9.5px;font-weight:800;letter-spacing:.3px;color:{gold};"
               f"background:{gold}1f;border-radius:5px;padding:2px 7px;'>GATE</span>" if gate else
               f"<span style='font-size:9.5px;font-weight:800;letter-spacing:.3px;color:{pos};"
               f"background:{pos}1f;border-radius:5px;padding:2px 7px;'>WHEEL</span>")
        rows += (
            f"<tr style='background:{bg};'>"
            f"<td style='text-align:center;padding:11px 10px;font-weight:800;color:{b};"
            f"border-left:3px solid {accent};border-bottom:1px solid {border};'>{n}</td>"
            f"<td style='padding:11px 12px;border-bottom:1px solid {border};white-space:nowrap;'>"
            f"<span style='font-size:16px;'>{emoji}</span>&nbsp;&nbsp;"
            f"<span style='font-size:15px;font-weight:800;color:{text};'>{name}</span></td>"
            f"<td style='padding:11px 12px;font-size:13.5px;color:{b};border-bottom:1px solid {border};'>{desc}</td>"
            f"<td style='text-align:center;padding:11px 10px;border-bottom:1px solid {border};'>{tag}</td>"
            f"</tr>")

    table = (f"<div style='overflow-x:auto;border:1px solid {border};border-radius:12px;margin:14px 0 8px;'>"
             f"<table style='border-collapse:collapse;width:100%;min-width:560px;'>{rows}</table></div>")

    footer = (f"<div style='display:flex;align-items:center;gap:10px;background:{neg}14;border:1px solid {neg}55;"
              f"border-radius:10px;padding:11px 15px;margin-top:6px;'>"
              f"<span style='font-size:18px;'>⛔</span>"
              f"<span style='font-size:13.5px;font-weight:800;color:{text};'>Miss any GATE → NO TRADE.</span>"
              f"<span style='font-size:12px;color:{b};'>&nbsp;The WHEEL rules keep every open position earning.</span>"
              f"</div>")

    note = (f"<div style='margin-top:14px;font-size:12px;color:{b};line-height:1.7;'>"
            f"These aren't new lessons — they're the gates from the locked Rules tab (8/23), re-learned the hard "
            f"way in the 2026 drawdown. The two actually dropped from Sept: <b>#6 CC Breaker</b> and "
            f"<b>#8 Ladder Deployment</b>.</div>")

    st.markdown(sub + table + footer + note, unsafe_allow_html=True)
