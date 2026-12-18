"""Minimalist HTML table, badge, and KPI rendering helpers (zero nested cards)."""
from __future__ import annotations

import html
from typing import Any

import streamlit as st


def pill(label: str, tone: str = "neutral") -> str:
    safe = html.escape(str(label))
    cls = {
        "ok": "ldp-pill ldp-pill-ok",
        "warn": "ldp-pill ldp-pill-warn",
        "err": "ldp-pill ldp-pill-err",
    }.get(tone, "ldp-pill ldp-pill-neutral")
    return f'<span class="{cls}">{safe}</span>'


def status_tone(status: str) -> str:
    up = str(status).upper()
    if up in ("PASS", "SUCCESS", "OK", "TRUE", "APPLIED", "APPROVED_BY_HUMAN", "RESOLVED"):
        return "ok"
    if up in ("PASS_WITH_WARNINGS", "WARN", "PARTIAL", "DRAFT_PENDING_HUMAN_APPROVAL", "REVISED_PENDING_ACK", "OPEN"):
        return "warn"
    if up in ("QUARANTINE", "DEAD_LETTER", "FAILED", "ERROR", "REJECTED", "DENIED", "FALSE"):
        return "err"
    return "neutral"


def render_kpis(items: list[tuple[str, str]]) -> None:
    cells = "".join(
        f'<div class="ldp-kpi"><div class="ldp-kpi-label">{html.escape(k)}</div>'
        f'<div class="ldp-kpi-val">{html.escape(str(v))}</div></div>'
        for k, v in items
    )
    st.markdown(f'<div class="ldp-kpi-grid">{cells}</div>', unsafe_allow_html=True)


def render_table(headers: list[str], rows: list[list[Any]], pill_cols: set[int] | None = None, mono_cols: set[int] | None = None) -> None:
    """Render an accessible, horizontally scrollable HTML table with semantic pills."""
    pill_cols = pill_cols or set()
    mono_cols = mono_cols or set()
    ths = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    trs: list[str] = []
    for row in rows:
        tds: list[str] = []
        for idx, val in enumerate(row):
            txt = "-" if val in (None, "") else str(val)
            if idx in pill_cols:
                cell = pill(txt, status_tone(txt))
            elif idx in mono_cols:
                cell = f'<span class="ldp-mono">{html.escape(txt)}</span>'
            else:
                cell = html.escape(txt)
            tds.append(f"<td>{cell}</td>")
        trs.append("<tr>" + "".join(tds) + "</tr>")
    body = "".join(trs) if trs else f'<tr><td colspan="{len(headers)}">No records yet.</td></tr>'
    st.markdown(
        f'<div class="ldp-table-wrap"><table class="ldp-table"><thead><tr>{ths}</tr></thead><tbody>{body}</tbody></table></div>',
        unsafe_allow_html=True,
    )
