"""🏖️ Retirement Planner — "will my money last?" what-if (web port of the iPhone page).

Grows Current Savings at the Pre-Retirement Return up to Retirement Age (no withdrawals),
then at the Post-Retirement Return while drawing the Retirement Income each year through Life
Expectancy. Three tabs: Summary (inputs + verdict) · Chart (balance over time) · Schedule
(Age · Cumulative · Retirement draw · Ending).

Current Savings DEFAULTS to the live wheel capital (Monitor Board) and is editable, with a
Reset. Illustrative planning calculator Jigar asked to build — NOT a trade forecast (the
NEVER-PROJECT rule is about trade talk; deliberate planners are fine). Full dollars, no K/M."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from ui.pages import command_center


def _m(v: float) -> str:
    """Full dollars, comma-grouped, no K/M (Jigar's rule)."""
    return ("−$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _live_wheel() -> float:
    """Live wheel capital (IRA+LLC) from the Monitor Board; safe fallback."""
    try:
        data = command_center.board_data() or {}
        r = data.get("r") or {}
        wcap = (r.get("ira", {}).get("wcap") or 0.0) + (r.get("llc", {}).get("wcap") or 0.0)
        if wcap > 0:
            return wcap
    except Exception:
        pass
    return 1_083_897.0


def _schedule(savings: float, cur_age: int, ret_age: int, life: int,
              ret_income: float, pre: float, post: float) -> list[tuple[int, float, float, float]]:
    """(age, cumulative-after-growth, retirement-draw, ending) per year."""
    life = max(cur_age, life)
    rows: list[tuple[int, float, float, float]] = [(cur_age, savings, 0.0, savings)]
    prev = savings
    for age in range(cur_age + 1, life + 1):
        retired = age > ret_age
        rate = (post if retired else pre) / 100.0
        cumulative = prev * (1 + rate)
        draw = ret_income if retired else 0.0
        ending = cumulative - draw
        rows.append((age, cumulative, draw, ending))
        prev = ending
    return rows


def render(c: dict) -> None:
    ink, mut, pos, neg = c["text"], c["muted"], c["pos"], c["neg"]
    gold, blue = c["gold"], c["blue"]
    panel, line = c["panel"], c.get("border", c["raised"])

    wheel = _live_wheel()

    st.markdown(
        f"<div style='font-size:22px;font-weight:800;color:{ink};margin-bottom:2px'>"
        f"🏖️ Retirement Planner</div>", unsafe_allow_html=True)
    st.caption("Will your money last? Default savings = current wheel capital · edit any field.")

    # seed Current Savings to the live wheel once (so Reset can clear it back)
    if "rp_savings" not in st.session_state:
        st.session_state["rp_savings"] = float(round(wheel))

    _reset_keys = ["rp_savings", "rp_income", "rp_curage", "rp_retage",
                   "rp_life", "rp_retincome", "rp_prer", "rp_postr"]
    _, rr = st.columns([5, 1])
    if rr.button("↺ Reset", key="rp_reset", help="Clear all fields back to defaults (savings → current wheel)"):
        for k in _reset_keys:
            st.session_state.pop(k, None)
        st.rerun()

    # ── inputs (2 columns, mirrors the iPhone Summary tab) ──
    a, b = st.columns(2)
    income = a.number_input("Current Annual Income ($)", min_value=0.0, step=5_000.0,
                            value=150_000.0, key="rp_income")
    savings = b.number_input("Current Savings ($)", min_value=0.0, step=10_000.0,
                             key="rp_savings", help=f"Defaults to live wheel capital ({_m(wheel)}).")
    b.caption(f"live wheel = {_m(wheel)}")

    d, e = st.columns(2)
    cur_age = int(d.number_input("Current Age", min_value=18, max_value=100, step=1,
                                 value=52, key="rp_curage"))
    ret_age = int(e.number_input("Retirement Age", min_value=30, max_value=100, step=1,
                                 value=55, key="rp_retage"))
    f, g = st.columns(2)
    life = int(f.number_input("Life Expectancy", min_value=50, max_value=110, step=1,
                              value=90, key="rp_life"))
    ret_income = g.number_input("Retirement Income ($/yr)", min_value=0.0, step=5_000.0,
                                value=150_000.0, key="rp_retincome")
    h, j = st.columns(2)
    pre = h.number_input("Pre-Retirement Return (%)", min_value=0.0, max_value=40.0, step=0.5,
                         value=12.0, key="rp_prer")
    post = j.number_input("Post-Retirement Return (%)", min_value=0.0, max_value=40.0, step=0.5,
                          value=10.0, key="rp_postr")

    rows = _schedule(savings, cur_age, ret_age, life, ret_income, pre, post)
    ran_out = next((age for (age, _c, _d, end) in rows if end < 0), None)
    final_end = rows[-1][3] if rows else savings
    ok = ran_out is None

    tab_sum, tab_chart, tab_sched = st.tabs(["Summary", "Chart", "Schedule"])

    # ── SUMMARY ──
    with tab_sum:
        if ok:
            st.markdown(
                f"<div style='background:{panel};border:1px solid {line};border-radius:12px;"
                f"padding:16px'>"
                f"<div style='font-size:13px;font-weight:800;color:{pos}'>✅ ON TRACK</div>"
                f"<div style='font-size:15px;color:{ink};margin-top:6px'>Your current savings are "
                f"enough to meet your goal.</div>"
                f"<div style='font-size:12px;color:{mut};margin-top:8px'>At the age of {life}, you "
                f"will still have</div>"
                f"<div style='font-size:34px;font-weight:800;color:{pos};line-height:1.1'>"
                f"{_m(final_end)}</div></div>", unsafe_allow_html=True)
        else:
            st.markdown(
                f"<div style='background:{panel};border:1px solid {neg};border-radius:12px;"
                f"padding:16px'>"
                f"<div style='font-size:13px;font-weight:800;color:{neg}'>⚠️ SHORTFALL</div>"
                f"<div style='font-size:15px;color:{ink};margin-top:6px'>Your savings run short "
                f"before life expectancy.</div>"
                f"<div style='font-size:12px;color:{mut};margin-top:8px'>You run out of money at age</div>"
                f"<div style='font-size:34px;font-weight:800;color:{neg};line-height:1.1'>"
                f"{ran_out}</div></div>", unsafe_allow_html=True)

        rep = (int(round(ret_income / income * 100)) if income else 0)
        st.markdown(
            f"<div style='margin-top:10px;font-size:13px;color:{mut};line-height:1.9'>"
            f"<b style='color:{ink}'>Start (age {cur_age}):</b> {_m(savings)} &nbsp;·&nbsp; "
            f"<b style='color:{ink}'>Retire:</b> age {ret_age}, draw {_m(ret_income)}/yr &nbsp;·&nbsp; "
            f"<b style='color:{ink}'>Returns:</b> {pre:g}% pre / {post:g}% post &nbsp;·&nbsp; "
            f"<b style='color:{ink}'>Income replaced:</b> {rep}% of {_m(income)}</div>",
            unsafe_allow_html=True)

    # ── CHART — ending balance over the years ──
    with tab_chart:
        chart_df = pd.DataFrame(
            {"Age": [r[0] for r in rows], "Ending balance": [r[3] for r in rows]}
        ).set_index("Age")
        st.area_chart(chart_df, color=(pos if ok else neg), height=320)
        peak = max((r[3] for r in rows), default=savings)
        k1, k2, k3 = st.columns(3)
        k1.metric("Start", _m(savings))
        k2.metric("Peak", _m(peak))
        k3.metric(f"Age {life}", _m(final_end))
        st.caption(f"Retirement starts at age {ret_age}. Grows {pre:g}% pre-retirement, "
                   f"{post:g}% post, drawing {_m(ret_income)}/yr.")

    # ── SCHEDULE — Age · Cumulative · Retirement · Ending ──
    with tab_sched:
        head = (f"font-size:11px;font-weight:700;color:{mut};padding:6px 8px;"
                f"border-bottom:1px solid {line}")
        body = (f"<div style='max-height:520px;overflow-y:auto'>"
                f"<table style='width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums'>"
                f"<thead><tr>"
                f"<th style='{head};text-align:left'>AGE</th>"
                f"<th style='{head};text-align:right'>CUMULATIVE</th>"
                f"<th style='{head};text-align:right'>RETIREMENT</th>"
                f"<th style='{head};text-align:right'>ENDING</th></tr></thead><tbody>")
        for (age, cum, draw, end) in rows:
            ec = neg if end < 0 else ink
            dc = neg if draw > 0 else mut
            body += (f"<tr>"
                     f"<td style='padding:4px 8px;color:{ink};font-weight:600'>{age}</td>"
                     f"<td style='padding:4px 8px;text-align:right;color:{mut}'>{_m(cum)}</td>"
                     f"<td style='padding:4px 8px;text-align:right;color:{dc}'>"
                     f"{_m(draw) if draw > 0 else '–'}</td>"
                     f"<td style='padding:4px 8px;text-align:right;color:{ec};font-weight:600'>"
                     f"{_m(end)}</td></tr>")
        body += "</tbody></table></div>"
        st.markdown(body, unsafe_allow_html=True)
