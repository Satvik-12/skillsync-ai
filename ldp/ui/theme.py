"""OKLCH-calibrated light and dark theme tokens and responsive CSS for Streamlit."""
from __future__ import annotations

LIGHT_TOKENS = {
    "bg": "oklch(98.2% 0.004 240)",
    "bg_subtle": "oklch(95.8% 0.007 240)",
    "surface": "oklch(99.6% 0.002 240)",
    "border": "oklch(89% 0.012 240)",
    "border_strong": "oklch(78% 0.015 240)",
    "text": "oklch(21% 0.02 245)",
    "text_muted": "oklch(45% 0.02 245)",
    "accent": "oklch(43% 0.11 195)",
    "accent_hover": "oklch(37% 0.12 195)",
    "accent_fg": "oklch(98.5% 0.004 195)",
    "accent_tint": "oklch(94% 0.025 195)",
    "ok_fg": "oklch(38% 0.12 155)",
    "ok_bg": "oklch(94% 0.03 155)",
    "warn_fg": "oklch(45% 0.13 75)",
    "warn_bg": "oklch(95% 0.04 80)",
    "err_fg": "oklch(45% 0.16 25)",
    "err_bg": "oklch(94% 0.035 25)",
    "toolbar_icon_filter": "none",
    "toolbar_icon_hover_filter": "none",
    "scheme": "light",
}

DARK_TOKENS = {
    "bg": "oklch(16.5% 0.014 245)",
    "bg_subtle": "oklch(14.0% 0.014 245)",
    "surface": "oklch(20.5% 0.016 245)",
    "border": "oklch(29.5% 0.018 245)",
    "border_strong": "oklch(40% 0.02 245)",
    "text": "oklch(92% 0.008 240)",
    "text_muted": "oklch(72% 0.014 240)",
    "accent": "oklch(74% 0.12 190)",
    "accent_hover": "oklch(80% 0.11 190)",
    "accent_fg": "oklch(16% 0.02 195)",
    "accent_tint": "oklch(25% 0.04 195)",
    "ok_fg": "oklch(77% 0.13 155)",
    "ok_bg": "oklch(24% 0.045 155)",
    "warn_fg": "oklch(82% 0.13 80)",
    "warn_bg": "oklch(26% 0.05 80)",
    "err_fg": "oklch(76% 0.15 25)",
    "err_bg": "oklch(25% 0.055 25)",
    "toolbar_icon_filter": "brightness(0) invert(0.88)",
    "toolbar_icon_hover_filter": "brightness(0) invert(0.96)",
    "scheme": "dark",
}


def build_theme_css(dark_mode: bool) -> str:
    """Return scoped CSS variables and responsive rules for light or dark theme."""
    t = DARK_TOKENS if dark_mode else LIGHT_TOKENS
    return f"""
<style>
:root {{
  color-scheme: {t["scheme"]};
  --ldp-bg: {t["bg"]};
  --ldp-bg-subtle: {t["bg_subtle"]};
  --ldp-surface: {t["surface"]};
  --ldp-border: {t["border"]};
  --ldp-border-strong: {t["border_strong"]};
  --ldp-text: {t["text"]};
  --ldp-text-muted: {t["text_muted"]};
  --ldp-accent: {t["accent"]};
  --ldp-accent-hover: {t["accent_hover"]};
  --ldp-accent-fg: {t["accent_fg"]};
  --ldp-accent-tint: {t["accent_tint"]};
  --ldp-ok-fg: {t["ok_fg"]};
  --ldp-ok-bg: {t["ok_bg"]};
  --ldp-warn-fg: {t["warn_fg"]};
  --ldp-warn-bg: {t["warn_bg"]};
  --ldp-err-fg: {t["err_fg"]};
  --ldp-err-bg: {t["err_bg"]};
  --ldp-toolbar-icon-filter: {t["toolbar_icon_filter"]};
  --ldp-toolbar-icon-hover-filter: {t["toolbar_icon_hover_filter"]};
  --ldp-font-sans: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  --ldp-font-mono: ui-monospace, "Cascadia Code", "SFMono-Regular", Consolas, monospace;
}}

* {{
  scrollbar-color: var(--ldp-border-strong) var(--ldp-bg);
  scrollbar-width: thin;
}}

::selection {{
  background: var(--ldp-accent-tint);
  color: var(--ldp-text);
}}

html, body, .stApp, [data-testid="stAppViewContainer"] {{
  background-color: var(--ldp-bg) !important;
  color: var(--ldp-text) !important;
  font-family: var(--ldp-font-sans) !important;
}}

[data-testid="stHeader"] {{
  background-color: var(--ldp-bg) !important;
  border-bottom: 1px solid var(--ldp-border);
}}

[data-testid="stHeader"] button,
[data-testid="stHeader"] a,
[data-testid="stHeader"] svg,
[data-testid="stToolbarActionButtonLabel"],
[data-testid="stStatusWidget"] * {{
  color: var(--ldp-text-muted) !important;
  fill: var(--ldp-text-muted) !important;
}}

[data-testid="stToolbarActionButtonIcon"] {{
  filter: var(--ldp-toolbar-icon-filter) !important;
}}

[data-testid="stHeader"] button:hover,
[data-testid="stHeader"] a:hover {{
  background-color: var(--ldp-surface) !important;
  color: var(--ldp-text) !important;
}}

[data-testid="stHeader"] button:hover svg,
[data-testid="stHeader"] button:hover [data-testid="stToolbarActionButtonLabel"],
[data-testid="stHeader"] a:hover svg {{
  color: var(--ldp-text) !important;
  fill: var(--ldp-text) !important;
}}

[data-testid="stHeader"] [data-testid="stToolbarActionButton"]:hover [data-testid="stToolbarActionButtonIcon"] {{
  filter: var(--ldp-toolbar-icon-hover-filter) !important;
}}

[data-testid="stSidebar"] {{
  background-color: var(--ldp-bg-subtle) !important;
  border-right: 1px solid var(--ldp-border);
}}

.block-container {{
  max-width: 1120px;
  padding-top: 5.25rem !important;
  padding-bottom: 3rem !important;
}}

.stApp, [data-testid="stAppViewContainer"] {{
  color: var(--ldp-text);
}}

.stApp p, .stApp label, .stApp li, .stApp [data-testid="stMarkdownContainer"] {{
  color: var(--ldp-text);
}}

.stApp [data-testid="stCaptionContainer"] p {{
  color: var(--ldp-text-muted);
}}

.react-aria-Popover, [data-testid="stSelectboxVirtualDropdown"],
[data-baseweb="popover"], [data-baseweb="menu"], [role="listbox"], [role="option"] {{
  background-color: var(--ldp-surface) !important;
  color: var(--ldp-text) !important;
  border-color: var(--ldp-border) !important;
}}

.react-aria-Popover *, [data-testid="stSelectboxVirtualDropdown"] *,
[data-baseweb="popover"] *, [data-baseweb="menu"] *, [role="listbox"] *, [role="option"] * {{
  color: var(--ldp-text) !important;
}}

[role="option"]:hover, [role="option"][data-focused="true"], [role="option"][aria-selected="true"] {{
  background-color: var(--ldp-accent-tint) !important;
}}

[data-testid="stAlert"], [data-testid="stAlertContainer"] {{
  background-color: var(--ldp-surface) !important;
  border: 1px solid var(--ldp-border-strong) !important;
  border-radius: 10px !important;
  color: var(--ldp-text) !important;
}}

[data-testid="stAlert"] p, [data-testid="stAlertContainer"] p {{
  color: var(--ldp-text) !important;
}}

[data-testid="stCode"], [data-testid="stCode"] pre, pre {{
  background-color: var(--ldp-bg-subtle) !important;
  color: var(--ldp-text) !important;
  border: 1px solid var(--ldp-border) !important;
  border-radius: 8px !important;
}}

[data-testid="stWidgetLabel"] label, [data-testid="stWidgetLabel"] p,
[data-testid="stCheckbox"] label span, [data-testid="stCheckbox"] p {{
  color: var(--ldp-text) !important;
}}

[data-testid="stCheckbox"]:not([data-selected="true"]) > label:has(input:not([role="switch"])) > div:first-of-type {{
  background-color: var(--ldp-surface) !important;
  border: 1.5px solid var(--ldp-border-strong) !important;
}}

[data-testid="stCheckbox"][data-selected="true"] > label:has(input:not([role="switch"])) > div:first-of-type {{
  background-color: var(--ldp-accent) !important;
  border-color: var(--ldp-accent) !important;
}}

[data-testid="stCheckbox"]:not([data-selected="true"]) > label:has(input[role="switch"]) > div:first-of-type {{
  background-color: var(--ldp-border-strong) !important;
}}

[data-testid="stCheckbox"][data-selected="true"] > label:has(input[role="switch"]) > div:first-of-type {{
  background-color: var(--ldp-accent) !important;
}}

h1, h2, h3, h4 {{
  color: var(--ldp-text) !important;
}}

h1 {{
  font-size: 1.625rem !important;
  font-weight: 650 !important;
  letter-spacing: -0.02em !important;
  line-height: 1.25 !important;
  margin-bottom: 0.25rem !important;
}}

h2 {{
  font-size: 1.25rem !important;
  font-weight: 600 !important;
  letter-spacing: -0.015em !important;
  margin-top: 1.75rem !important;
  margin-bottom: 0.65rem !important;
}}

h3 {{
  font-size: 1.05rem !important;
  font-weight: 600 !important;
  margin-top: 1.35rem !important;
  margin-bottom: 0.5rem !important;
}}

.ldp-subtitle {{
  color: var(--ldp-text-muted) !important;
  font-size: 0.9375rem;
  line-height: 1.5;
  margin: 0 0 1rem 0;
  max-width: 68ch;
}}

.ldp-kpi-grid {{
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 0.875rem;
  margin: 0.75rem 0 1.5rem 0;
}}

.ldp-kpi {{
  background: var(--ldp-surface);
  border: 1px solid var(--ldp-border);
  border-radius: 10px;
  padding: 0.9rem 1.05rem;
}}

.ldp-kpi-label {{
  font-size: 0.8125rem;
  color: var(--ldp-text-muted) !important;
  margin-bottom: 0.25rem;
}}

.ldp-kpi-val {{
  font-family: var(--ldp-font-mono);
  font-variant-numeric: tabular-nums;
  font-size: 1.45rem;
  font-weight: 600;
  color: var(--ldp-text) !important;
}}

.ldp-pill {{
  display: inline-block;
  font-family: var(--ldp-font-mono);
  font-size: 0.75rem;
  font-weight: 600;
  padding: 0.2rem 0.55rem;
  border-radius: 999px;
  border: 1px solid var(--ldp-border);
  line-height: 1.3;
  vertical-align: middle;
}}

.ldp-pill-ok {{
  background: var(--ldp-ok-bg);
  color: var(--ldp-ok-fg) !important;
  border-color: var(--ldp-ok-fg);
}}

.ldp-pill-warn {{
  background: var(--ldp-warn-bg);
  color: var(--ldp-warn-fg) !important;
  border-color: var(--ldp-warn-fg);
}}

.ldp-pill-err {{
  background: var(--ldp-err-bg);
  color: var(--ldp-err-fg) !important;
  border-color: var(--ldp-err-fg);
}}

.ldp-pill-neutral {{
  background: var(--ldp-bg-subtle);
  color: var(--ldp-text-muted) !important;
}}

/* Streamlit controls & surfaces */
.stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] > button {{
  min-height: 2.75rem;
  border-radius: 8px !important;
  border: 1px solid var(--ldp-border-strong) !important;
  background-color: var(--ldp-surface) !important;
  color: var(--ldp-text) !important;
  font-weight: 550 !important;
  transition: border-color 160ms ease, background-color 160ms ease;
}}

.stButton > button[kind="primary"],
[data-testid="stBaseButton-primary"] {{
  background-color: var(--ldp-accent) !important;
  border-color: var(--ldp-accent) !important;
  color: var(--ldp-accent-fg) !important;
}}

.stButton > button[kind="primary"] *,
.stButton > button[kind="primary"] p,
.stButton > button[kind="primary"] span,
[data-testid="stBaseButton-primary"] *,
[data-testid="stBaseButton-primary"] p,
[data-testid="stBaseButton-primary"] span {{
  color: var(--ldp-accent-fg) !important;
}}

.stButton > button:not([kind="primary"]) *,
[data-testid="stBaseButton-secondary"] *,
[data-testid="stFormSubmitButton"] > button * {{
  color: var(--ldp-text) !important;
}}

.stButton > button[kind="primary"]:hover,
[data-testid="stBaseButton-primary"]:hover {{
  background-color: var(--ldp-accent-hover) !important;
  border-color: var(--ldp-accent-hover) !important;
}}

.stButton > button:hover, [data-testid="stFormSubmitButton"] > button:hover {{
  border-color: var(--ldp-accent) !important;
}}

.stButton > button:focus-visible, [data-testid="stFormSubmitButton"] > button:focus-visible, input:focus-visible, select:focus-visible, textarea:focus-visible {{
  outline: 2px solid var(--ldp-accent) !important;
  outline-offset: 2px !important;
}}

[data-testid="stSelectbox"] .react-aria-ComboBox [role="group"],
[data-testid="stTextInputRootElement"],
[data-testid="stNumberInputContainer"],
[data-testid="stDateInputField"],
[data-baseweb="select"] > div,
[data-baseweb="input"] > div {{
  background-color: var(--ldp-surface) !important;
  color: var(--ldp-text) !important;
  border: 1px solid var(--ldp-border-strong) !important;
  border-radius: 8px !important;
}}

[data-testid="stSelectbox"] input,
[data-testid="stSelectbox"] button,
[data-testid="stTextInputField"],
[data-testid="stNumberInputField"],
[data-testid="stDateInputField"] [role="spinbutton"],
.react-aria-DateField [role="spinbutton"],
.stTextInput input,
.stNumberInput input,
.stDateInput input,
[data-baseweb="select"] span,
[data-baseweb="select"] div {{
  background-color: transparent !important;
  color: var(--ldp-text) !important;
  caret-color: var(--ldp-text) !important;
}}

[data-testid="stSelectbox"] svg,
[data-testid="stNumberInput"] button,
[data-testid="stNumberInput"] svg,
[data-testid="stDateInput"] svg,
[data-baseweb="select"] svg {{
  color: var(--ldp-text-muted) !important;
  fill: var(--ldp-text-muted) !important;
  background: transparent !important;
}}

[data-testid="stTabs"] [role="tablist"],
[data-baseweb="tab-list"] {{
  gap: 0.35rem;
  border-bottom: 1px solid var(--ldp-border);
  margin-bottom: 1rem;
  flex-wrap: wrap;
}}

[data-testid="stTab"],
[data-baseweb="tab"] {{
  min-height: 2.75rem;
  padding: 0.5rem 0.85rem !important;
  color: var(--ldp-text-muted) !important;
  font-weight: 550 !important;
  background: transparent !important;
}}

[data-testid="stTab"] p,
[data-testid="stTab"] span {{
  color: var(--ldp-text-muted) !important;
  font-weight: 550 !important;
}}

[data-testid="stTab"][aria-selected="true"],
[data-testid="stTab"][aria-selected="true"] p,
[data-testid="stTab"][aria-selected="true"] span,
[data-baseweb="tab"][aria-selected="true"] {{
  color: var(--ldp-accent) !important;
  font-weight: 600 !important;
}}

[data-testid="stTabs"] .react-aria-SelectionIndicator,
[data-baseweb="tab-highlight"] {{
  background-color: var(--ldp-accent) !important;
}}

[data-testid="stTabs"] button {{
  background: var(--ldp-bg) !important;
  color: var(--ldp-text-muted) !important;
}}

[data-testid="stForm"] {{
  background-color: var(--ldp-bg-subtle) !important;
  border: 1px solid var(--ldp-border) !important;
  border-radius: 10px !important;
}}

[data-testid="stExpander"] {{
  background-color: var(--ldp-surface) !important;
  border: 1px solid var(--ldp-border) !important;
  border-radius: 10px !important;
}}

[data-testid="stExpander"] summary,
[data-testid="stExpander"] summary span,
[data-testid="stExpander"] [data-testid="stIconMaterial"] {{
  color: var(--ldp-text) !important;
  font-weight: 550;
}}

.ldp-table-wrap {{
  width: 100%;
  overflow-x: auto;
  border: 1px solid var(--ldp-border);
  border-radius: 10px;
  background: var(--ldp-surface);
  margin: 0.5rem 0 1.25rem 0;
}}

table.ldp-table {{
  width: 100%;
  border-collapse: collapse;
  font-size: 0.875rem;
  font-variant-numeric: tabular-nums;
}}

table.ldp-table th {{
  text-align: left;
  font-weight: 600;
  color: var(--ldp-text-muted);
  background: var(--ldp-bg-subtle);
  border-bottom: 1px solid var(--ldp-border);
  padding: 0.65rem 0.85rem;
  white-space: nowrap;
}}

table.ldp-table td {{
  padding: 0.6rem 0.85rem;
  border-bottom: 1px solid var(--ldp-border);
  color: var(--ldp-text);
  vertical-align: top;
}}

table.ldp-table tr:last-child td {{
  border-bottom: none;
}}

.ldp-mono {{
  font-family: var(--ldp-font-mono);
  font-size: 0.84rem;
}}

.ldp-meta-line {{
  color: var(--ldp-text-muted) !important;
  font-size: 0.875rem;
  margin: 0.35rem 0 0.85rem 0;
}}

@media (max-width: 768px) {{
  .block-container {{
    padding-left: 1rem !important;
    padding-right: 1rem !important;
    padding-top: 4.75rem !important;
  }}
  .ldp-kpi-grid {{
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }}
  [data-testid="stTab"],
  [data-baseweb="tab"] {{
    padding: 0.45rem 0.6rem !important;
    font-size: 0.875rem !important;
  }}
  h1 {{
    font-size: 1.375rem !important;
  }}
}}
</style>
"""
