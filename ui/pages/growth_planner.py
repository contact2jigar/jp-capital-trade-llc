"""🚀 Growth Planner — a 2027 what-if built on the way premium actually works.

Two sliders instead of one:
  1. Deployment %      — how much of the WHEEL capital is put to work
  2. Target AOR %      — the annual option return on the DEPLOYED money

Premium is earned on deployed capital only, so the realistic return on the whole
wheel capital = deployment × AOR. The card shows BOTH views (on deployed $ and on
wheel $) so the comparison is explicit, plus the projected end-of-year portfolio.

Starting portfolio defaults to the LIVE wheel capital (Monitor Board: wcap IRA+LLC),
and is editable. Illustrative scenario — not a forecast (Jigar's NEVER-PROJECT rule
stays for trade talk; this is a deliberate planning calculator he asked to build)."""

from __future__ import annotations

import json
import os
from datetime import date

import streamlit as st

from services import config_store
from ui.pages import command_center

# Persist the three sliders (+ the date last changed) so the planning assumptions stick
# across restarts — Jigar: "save date when I change, all 3 type of %".
_STATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "growth_planner_state.json")


def _load_state() -> dict:
    try:
        with open(_STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(deploy: int, aor: int, loss: int, compound: bool = False) -> str:
    """Local JSON fallback cache (used when the Config-sheet write-back isn't reachable)."""
    today = date.today().isoformat()
    try:
        with open(_STATE_PATH, "w") as f:
            json.dump({"deploy": deploy, "aor": aor, "loss": loss,
                       "compound": compound, "changed": today}, f)
    except Exception:
        pass
    return today


def _m(v: float) -> str:
    """Full dollars, comma-grouped, no K/M (Jigar's rule)."""
    return ("−$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _live_wheel() -> tuple[float, float]:
    """(wheel_capital, current_deployment_pct) live from the Monitor Board; safe fallback."""
    try:
        data = command_center.board_data() or {}
        r = data.get("r") or {}
        wcap = (r.get("ira", {}).get("wcap") or 0.0) + (r.get("llc", {}).get("wcap") or 0.0)
        dep = (r.get("ira", {}).get("dep") or 0.0) + (r.get("llc", {}).get("dep") or 0.0)
        if wcap > 0:
            return wcap, max(0.0, min(100.0, dep / wcap * 100.0))
    except Exception:
        pass
    return 1_078_205.0, 70.0            # last-known wheel capital, ~current deployment


def render(c: dict) -> None:
    ink, mut, pos, neg = c["text"], c["muted"], c["pos"], c["neg"]
    blue, gold, accent = c["blue"], c["gold"], c["accent"]
    panel, raised, line = c["panel"], c["raised"], c.get("border", c["raised"])

    wcap_live, deploy_live = _live_wheel()

    st.markdown(
        f"<div style='font-size:22px;font-weight:800;color:{ink};margin-bottom:2px'>"
        f"🚀 Growth Planner</div>",
        unsafe_allow_html=True)

    # ── defaults: Config sheet (single source of truth) → local json fallback → live ──
    saved = _load_state()                       # local json fallback cache
    _cfg = config_store.load_config()

    def _default(key, json_key, fallback):
        v = _cfg.get(f"growth_planner.{key}")
        return v if v is not None else saved.get(json_key, fallback)

    _dep_def = int(_default("deployment_pct", "deploy", round(deploy_live)))
    _aor_def = int(_default("target_aor_pct", "aor", 30))
    _loss_def = int(_default("annual_loss_allowance_pct", "loss", 10))
    _comp_def = bool(_cfg.get("growth_planner.compound_enabled", saved.get("compound", False)))
    # seed session_state once so widgets restore saved/config values on reopen
    for _k, _v in (("gp_deploy", _dep_def), ("gp_aor", _aor_def),
                   ("gp_loss", _loss_def), ("gp_compound", _comp_def)):
        if _k not in st.session_state:
            st.session_state[_k] = _v

    # ── inputs ──────────────────────────────────────────────────────────────────
    a, b = st.columns([1, 1])
    start = a.number_input("Starting portfolio — Wheel Capital ($)",
                           value=float(round(wcap_live)), step=10_000.0, min_value=0.0,
                           key="gp_start",
                           help="Defaults to your live wheel capital. Edit to run any what-if.")
    compound = b.toggle("Reinvest premium monthly (compound)", key="gp_compound",
                        help="On: each month's premium is added back and the next month earns on the larger base.")

    deploy = st.slider("① Deployment % — how much of wheel capital is put to work",
                       min_value=30, max_value=100, step=1, key="gp_deploy", format="%d%%")
    _start_now = float(st.session_state.get("gp_start", wcap_live) or wcap_live)
    st.caption(f"⚙️ **Deployed {_m(_start_now * deploy / 100)}**  ·  💵 **Idle cash "
               f"{_m(_start_now * (1 - deploy / 100))}**")
    aor = st.slider("② Target return on DEPLOYED capital (AOR %)",
                    min_value=5, max_value=60, step=1, key="gp_aor", format="%d%%")
    loss = st.slider("③ Annual trading loss allowance (%)",
                     min_value=0, max_value=30, step=1, key="gp_loss", format="%d%%")

    # Persist whenever any input differs from the loaded default: write back to the
    # Config sheet (source of truth) AND the local json fallback, and stamp the date.
    _now = {"deployment_pct": deploy, "target_aor_pct": aor,
            "annual_loss_allowance_pct": loss, "compound_enabled": compound}
    _prev = {"deployment_pct": _dep_def, "target_aor_pct": _aor_def,
             "annual_loss_allowance_pct": _loss_def, "compound_enabled": _comp_def}
    if _now != _prev:
        for _k, _v in _now.items():
            if _now[_k] != _prev[_k]:
                config_store.set_value("growth_planner", _k, _v)   # no-op until doPost is extended
        config_store.clear_cache()
        changed = _save_state(deploy, aor, loss, compound)
    else:
        changed = saved.get("changed")
    if changed:
        st.caption(f"Assumptions saved {changed}")

    # ── math — premium on deployed capital; effective % on wheel = deploy × AOR ───
    deploy_f, aor_f = deploy / 100.0, aor / 100.0
    deployed = start * deploy_f
    idle = start - deployed
    if compound:
        port = start
        for _ in range(12):
            port += (port * deploy_f) * (aor_f / 12.0)   # premium reinvested → base grows
        projected = port
        annual_premium = projected - start
    else:
        annual_premium = deployed * aor_f
        projected = start + annual_premium
    eff_wheel = (annual_premium / start * 100.0) if start else 0.0     # premium return on wheel capital
    # loss allowance — a buffer for trading losses in bad conditions (% of wheel capital)
    trading_loss = start * (loss / 100.0)
    net_profit = annual_premium - trading_loss
    projected_net = start + net_profit
    net_month = net_profit / 12.0
    net_week = net_profit / 52.0
    net_return = (net_profit / start * 100.0) if start else 0.0        # return on wheel after loss
    # reverse insight: AOR on deployed needed to clear his 30%-of-wheel weekly-goal target
    aor_for_goal = (30.0 / deploy_f) if deploy_f else 0.0

    # ── projected hero (NET of loss allowance) ──────────────────────────────────────
    gcol = pos if net_profit >= 0 else neg
    st.markdown(
        f"<div style='background:{panel};border:1px solid {line};border-radius:14px;"
        f"padding:16px 18px;margin-top:6px'>"
        f"<div style='font-size:11px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;"
        f"color:{mut}'>Projected December 2027 — Net</div>"
        f"<div style='font-size:40px;font-weight:800;color:{gcol};line-height:1.1;margin:2px 0 6px'>"
        f"{_m(projected_net)}</div>"
        # premium (+) / loss (−) breakdown
        f"<div style='display:flex;justify-content:space-between;max-width:420px;margin-top:4px'>"
        f"<span style='font-size:12.5px;color:{mut}'>Annual premium target</span>"
        f"<span style='font-size:14px;font-weight:800;color:{pos};font-variant-numeric:tabular-nums'>"
        f"+{_m(annual_premium)}</span></div>"
        f"<div style='display:flex;justify-content:space-between;max-width:420px;margin-top:4px;"
        f"padding-bottom:10px;border-bottom:1px solid {line}'>"
        f"<span style='font-size:12.5px;color:{mut}'>Trading loss allowance ({loss:.0f}%)</span>"
        f"<span style='font-size:14px;font-weight:800;color:{neg};font-variant-numeric:tabular-nums'>"
        f"−{_m(trading_loss)}</span></div>"
        # net annual / monthly / weekly
        f"<div style='display:flex;gap:30px;flex-wrap:wrap;margin-top:12px'>"
        f"<div><div style='font-size:10.5px;color:{mut};text-transform:uppercase;letter-spacing:.05em'>"
        f"Annual net</div><div style='font-size:22px;font-weight:800;color:{gcol}'>"
        f"{_m(net_profit)}</div></div>"
        f"<div><div style='font-size:10.5px;color:{mut};text-transform:uppercase;letter-spacing:.05em'>"
        f"Monthly</div><div style='font-size:22px;font-weight:800;color:{ink}'>"
        f"{_m(net_month)}</div></div>"
        f"<div><div style='font-size:10.5px;color:{mut};text-transform:uppercase;letter-spacing:.05em'>"
        f"Weekly</div><div style='font-size:22px;font-weight:800;color:{ink}'>"
        f"{_m(net_week)}</div></div></div></div>",
        unsafe_allow_html=True)

    # ── the comparison: on DEPLOYED vs on WHEEL ─────────────────────────────────────
    def tile(title, base_lbl, base_val, ret_lbl, ret_val, accent_col):
        return (f"<div style='flex:1;min-width:230px;background:{raised};border:1px solid {accent_col};"
                f"border-radius:12px;padding:13px 15px'>"
                f"<div style='font-size:11px;font-weight:800;letter-spacing:.05em;text-transform:uppercase;"
                f"color:{accent_col}'>{title}</div>"
                f"<div style='display:flex;justify-content:space-between;align-items:baseline;margin-top:8px'>"
                f"<span style='font-size:11px;color:{mut}'>{base_lbl}</span>"
                f"<span style='font-size:17px;font-weight:800;color:{ink};font-variant-numeric:tabular-nums'>"
                f"{base_val}</span></div>"
                f"<div style='display:flex;justify-content:space-between;align-items:baseline;margin-top:5px'>"
                f"<span style='font-size:11px;color:{mut}'>{ret_lbl}</span>"
                f"<span style='font-size:17px;font-weight:800;color:{pos};font-variant-numeric:tabular-nums'>"
                f"{ret_val}</span></div></div>")

    st.markdown(
        f"<div style='display:flex;gap:12px;flex-wrap:wrap;margin-top:12px'>"
        + tile("On deployed capital", "Deployed", _m(deployed),
               "AOR", f"{aor:.0f}%", blue)
        + tile("On wheel capital", "Premium return", f"{eff_wheel:.1f}%",
               "Net return", f"{net_return:.1f}%", gold)
        + "</div>",
        unsafe_allow_html=True)

    # ── one compact tracking line ─────────────────────────────────────────────────────
    st.markdown(
        f"<div style='background:{raised};border-left:3px solid {accent};border-radius:8px;"
        f"padding:9px 12px;margin-top:12px;font-size:12px;color:{ink}'>"
        f"🎯 To clear your <b>30%-of-wheel goal</b> at {deploy}% deployment you'd need "
        f"<b>{aor_for_goal:.0f}% AOR</b> on deployed · idle {_m(idle)}</div>",
        unsafe_allow_html=True)
