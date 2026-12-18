"""Minimalist, responsive Streamlit UI for the L&D AI Competency & Progression Pipeline."""
from __future__ import annotations

import streamlit as st

from ldp.ui import backend as B
from ldp.ui.theme import build_theme_css
from ldp.ui.views import render_governance, render_overview, render_plans, render_quality

st.set_page_config(
    page_title="L&D Competency Pipeline",
    layout="wide",
    initial_sidebar_state="collapsed",
)

if "dark_mode" not in st.session_state:
    st.session_state["dark_mode"] = st.query_params.get("theme", "").lower() == "dark"

B.bootstrap_if_empty()

# Top header bar with live Dark Mode toggle and clean reset control
hdr_left, hdr_toggle, hdr_reset = st.columns([6, 1.5, 1.1], vertical_alignment="center")
with hdr_left:
    st.title("L&D Competency Pipeline")
    st.markdown(
        '<p class="ldp-subtitle">Governed data, unified feature store, and dynamic schedule engine for onboarding, promotion, and PoC shifts.</p>',
        unsafe_allow_html=True,
    )
with hdr_toggle:
    st.toggle("Dark mode", key="dark_mode")
with hdr_reset:
    if st.button("Reset", use_container_width=True):
        B.reset_workspace()
        st.session_state.pop("event_feedback", None)
        st.session_state.pop("gate_feedback", None)
        st.session_state.pop("verify_res", None)
        st.session_state.pop("drift_res", None)
        st.rerun()

st.markdown(build_theme_css(bool(st.session_state["dark_mode"])), unsafe_allow_html=True)

data = B.load_overview_data()
tab_overview, tab_quality, tab_plans, tab_gov = st.tabs(
    ["Overview", "Quality", "Plans", "Safeguards"]
)

with tab_overview:
    render_overview(data)
with tab_quality:
    render_quality(data)
with tab_plans:
    render_plans()
with tab_gov:
    render_governance()
