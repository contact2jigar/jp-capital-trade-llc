"""Shared per-account summary table — the Recovery Portfolio style, reused across tools (Recovery
Portfolio · Income Planner · Projection) so the "by account" breakdown reads the same everywhere:
a colored account dot + label, right-aligned tabular numbers, and a bold TOTAL row on the raised bg.

Call it with a flexible column spec so each tool feeds its own columns:

    headers = [("Account", "left"), ("Holdings", "center"), ("Now", "right"), ...]
    rows = [
        {"dot": "#58a6ff", "cells": [("IRA", "left", text_col, 800), ("17", "center", mut, 600), ...]},
        ...
        {"total": True, "cells": [("TOTAL", "left", text_col, 900), ...]},   # strong, raised bg
    ]
    st.markdown(account_summary(c, headers, rows), unsafe_allow_html=True)

Each cell is (value_html, align, color, weight). The first cell of a row gets the dot when "dot" is set.
Standard account colors: IRA #58a6ff · LLC #a56bff · Rollover #43c463 · Roth #e3a63a · TOD #f2555a.
"""
from __future__ import annotations

# Canonical account dot colors — the single source so every tool's table matches.
ACCT_DOT = {"IRA": "#58a6ff", "LLC": "#a56bff", "ROLLOVER IRA": "#43c463", "ROLLOVER": "#43c463",
            "ROTH IRA": "#e3a63a", "ROTH": "#e3a63a", "INDIVIDUAL-TOD": "#f2555a", "TOD": "#f2555a"}


def dot_for(label: str, fallback: str = "#58a6ff") -> str:
    return ACCT_DOT.get(str(label).strip().upper(), fallback)


def account_summary(c: dict, headers: list[tuple[str, str]], rows: list[dict]) -> str:
    """Return the HTML for one per-account summary table. See the module docstring for the shape."""
    head = "".join(
        f"<th style='background:{c['raised']};color:{c['text']};border:1px solid {c['border']};"
        f"padding:8px 11px;text-align:{al};font-weight:700;font-size:11.5px;white-space:nowrap;'>{h}</th>"
        for h, al in headers)
    base = f"border:1px solid {c['border']};padding:8px 11px;white-space:nowrap;"
    body = ""
    for r in rows:
        strong = r.get("total", False)
        bg = c["raised"] if strong else c["panel"]
        tds = ""
        for i, (val, al, col, w) in enumerate(r["cells"]):
            dot = ""
            if i == 0 and r.get("dot"):
                dot = (f"<span style='display:inline-block;width:9px;height:9px;border-radius:50%;"
                       f"background:{r['dot']};margin-right:8px;vertical-align:middle;'></span>")
            fw = 900 if strong else w
            tnum = "font-variant-numeric:tabular-nums;" if al == "right" else ""
            tds += (f"<td style='{base}text-align:{al};{tnum}color:{col};font-weight:{fw};'>{dot}{val}</td>")
        body += f"<tr style='background:{bg}'>{tds}</tr>"
    return (f"<div style='overflow:auto;border:1px solid {c['border']};border-radius:10px;margin:10px 0 2px;'>"
            f"<table style='border-collapse:collapse;font-size:13px;width:100%;'>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")
