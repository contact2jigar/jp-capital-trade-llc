"""Shared 'how this tool picks the strike' card — small, simple numbered steps,
same visual language as the JP Strategy v3 reference page. Each tool calls
`rules_card(c, lead, steps)` at the END of its page so the logic is self-documenting
and lives in one place per tool (easy to edit).
"""

from __future__ import annotations

import streamlit as st


def rules_card(c: dict, lead: str, steps: list[tuple[str, str]],
               title: str = "How this tool picks the strike", sub: str = "the rules") -> None:
    text = c["text"]
    mut = c.get("muted", "#888")
    pos = c.get("pos", "#2f7e25")
    border = c.get("border", "#ddd")
    blue = c.get("blue", "#3b82f6")

    lead_html = (f"<div style='border-left:4px solid {pos};background:{pos}14;border-radius:8px;"
                 f"padding:11px 14px;margin:14px 0 4px;font-size:13px;color:{text};line-height:1.6'>{lead}</div>"
                 if lead else "")   # empty lead → no blurb box, just the numbered steps

    hdr = (f"<div style='display:flex;align-items:baseline;gap:10px;border-left:4px solid {blue};"
           f"padding:4px 0 4px 12px;margin:14px 0 6px'>"
           f"<span style='font-size:14px;font-weight:800;color:{text};text-transform:uppercase;"
           f"letter-spacing:.03em'>{title}</span>"
           f"<span style='font-size:12px;color:{mut}'>{sub}</span></div>")

    rows = ""
    for i, (head, tail) in enumerate(steps, 1):
        num = (f"<span style='display:inline-flex;align-items:center;justify-content:center;"
               f"min-width:20px;height:20px;border-radius:5px;background:{blue}22;color:{blue};"
               f"font-size:11px;font-weight:800;margin-right:10px'>{i}</span>")
        tailh = f" <span style='color:{mut};font-size:12px'>— {tail}</span>" if tail else ""
        rows += (f"<div style='display:flex;align-items:baseline;padding:4px 0 4px 14px;font-size:13px;"
                 f"color:{text}'>{num}<span><b>{head}</b>{tailh}</span></div>")

    st.markdown(f"<div style='margin-top:8px'></div>", unsafe_allow_html=True)
    st.markdown(lead_html + hdr + rows, unsafe_allow_html=True)
