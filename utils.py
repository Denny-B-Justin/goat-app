"""
GoAT — Chart utility functions.

All Plotly figure construction lives here so app.py stays callback-only
and chart logic is independently testable.

Public API
----------
build_project_status_chart(df)     → go.Figure
build_lending_instrument_chart(df) → go.Figure
build_empty_chart(message)         → go.Figure   (placeholder / error state)
"""

import logging
import pandas as pd
import plotly.graph_objects as go
from typing import Optional

from constants import CHART_COLORS, CHART_LAYOUT_DEFAULTS

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════════════════════
# Internal helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _merged_layout(**overrides) -> dict:
    """
    Return a layout dict that starts from CHART_LAYOUT_DEFAULTS and applies
    chart-specific overrides (title, axis labels, etc.).

    Uses a shallow merge, which is intentional: callers supply the full
    xaxis / yaxis / title dicts they want rather than patching individual keys.
    """
    base = dict(CHART_LAYOUT_DEFAULTS)
    base.update(overrides)
    return base


def _safe_str_list(series: pd.Series) -> list:
    """Convert a column to a clean Python list of strings (for Plotly x-axis)."""
    return series.fillna("Unknown").astype(str).tolist()


# ═══════════════════════════════════════════════════════════════════════════════
# Public chart builders
# ═══════════════════════════════════════════════════════════════════════════════

def build_project_status_chart(df: Optional[pd.DataFrame]) -> go.Figure:
    """
    Stacked bar chart — Number of Projects (Y) vs Approval FY (X),
    one bar segment per Project Status value.

    Expected input columns (from build_project_status_query):
        approval_fy     : fiscal year integer / string
        project_status  : status label (e.g. "Active", "Closed")
        project_count   : distinct project count per cell
    """
    if df is None or df.empty:
        logger.warning("[GoAT] build_project_status_chart: empty dataframe")
        return build_empty_chart("No project status data for the selected filters.")
    
    df = df.copy()
    df["approval_fy"] = pd.to_numeric(df["approval_fy"], errors="coerce")
    sorted_years = [str(int(y)) for y in sorted(df["approval_fy"].dropna().unique())]
    fig      = go.Figure()
    statuses = sorted(df["project_status"].dropna().unique())

    for idx, status in enumerate(statuses):
        subset = (
            df[df["project_status"] == status]
            .assign(approval_fy=lambda d: d["approval_fy"].astype(int))
            .sort_values("approval_fy")
        )
        colour = CHART_COLORS[idx % len(CHART_COLORS)]
        fig.add_trace(go.Bar(
            x    = _safe_str_list(subset["approval_fy"]),
            y    = subset["project_count"].tolist(),
            name = status,
            marker_color = colour,
            hovertemplate = (
                f"<b>{status}</b><br>"
                "FY %{x}<br>"
                "Projects: <b>%{y:,}</b>"
                "<extra></extra>"
            ),
        ))

    fig.update_layout(
        **_merged_layout(
            title=dict(
                text      = "Project Status",
                font      = dict(size=15, color="#E2E8F0"),
                x         = 0,
                xanchor   = "left",
            ),
            xaxis=dict(
                title      = dict(text="Approval FY", font=dict(color="#A0AEC0", size=12)),
                gridcolor  = "#2d2d2d",
                zeroline   = False,
                tickfont   = dict(color="#A0AEC0", size=11),
                categoryorder = "array",
                categoryarray = sorted_years,
            ),
            yaxis=dict(
                title      = dict(text="Number of Projects", font=dict(color="#A0AEC0", size=12)),
                gridcolor  = "#2d2d2d",
                zeroline   = False,
                tickfont   = dict(color="#A0AEC0", size=11),
            ),
        )
    )
    return fig


def build_lending_instrument_chart(df: Optional[pd.DataFrame]) -> go.Figure:
    """
    Stacked bar chart — Number of Projects (Y) vs Approval FY (X),
    one bar segment per Lending Instrument value.

    Expected input columns (from build_lending_instrument_query):
        approval_fy         : fiscal year integer / string
        lending_instrument  : instrument label (e.g. "Investment Project Financing")
        project_count       : distinct project count per cell
    """
    if df is None or df.empty:
        logger.warning("[GoAT] build_lending_instrument_chart: empty dataframe")
        return build_empty_chart("No lending instrument data for the selected filters.")
    df = df.copy()
    df["approval_fy"] = pd.to_numeric(df["approval_fy"], errors="coerce")
    sorted_years = [str(int(y)) for y in sorted(df["approval_fy"].dropna().unique())]
    fig         = go.Figure()
    instruments = sorted(df["lending_instrument"].dropna().unique())

    for idx, instr in enumerate(instruments):
        subset = (
            df[df["lending_instrument"] == instr]
            .assign(approval_fy=lambda d: d["approval_fy"].astype(int))
            .sort_values("approval_fy")
        )
        colour = CHART_COLORS[idx % len(CHART_COLORS)]
        fig.add_trace(go.Bar(
            x    = _safe_str_list(subset["approval_fy"]),
            y    = subset["project_count"].tolist(),
            name = instr,
            marker_color = colour,
            hovertemplate = (
                f"<b>{instr}</b><br>"
                "FY %{x}<br>"
                "Projects: <b>%{y:,}</b>"
                "<extra></extra>"
            ),
        ))

    fig.update_layout(
        **_merged_layout(
            title=dict(
                text      = "Lending Instrument",
                font      = dict(size=15, color="#E2E8F0"),
                x         = 0,
                xanchor   = "left",
            ),
            xaxis=dict(
                title      = dict(text="Approval FY", font=dict(color="#A0AEC0", size=12)),
                gridcolor  = "#2d2d2d",
                zeroline   = False,
                tickfont   = dict(color="#A0AEC0", size=11),
                categoryorder = "array",
                categoryarray = sorted_years,
            ),
            yaxis=dict(
                title      = dict(text="Number of Projects", font=dict(color="#A0AEC0", size=12)),
                gridcolor  = "#2d2d2d",
                zeroline   = False,
                tickfont   = dict(color="#A0AEC0", size=11),
            ),
        )
    )
    return fig


def build_empty_chart(message: str = "No data available.") -> go.Figure:
    """
    Return a blank dark-themed placeholder figure.
    Used when a query returns no rows, or when a DB error occurs.
    """
    fig = go.Figure()
    fig.update_layout(
        paper_bgcolor = "#1e1e1e",
        plot_bgcolor  = "#1e1e1e",
        xaxis         = dict(visible=False),
        yaxis         = dict(visible=False),
        margin        = dict(l=0, r=0, t=0, b=0),
        annotations   = [
            dict(
                text      = message,
                x=0.5, y=0.5,
                xref      = "paper",
                yref      = "paper",
                showarrow = False,
                font      = dict(
                    color  = "#718096",
                    size   = 13,
                    family = "Inter, -apple-system, BlinkMacSystemFont, sans-serif",
                ),
            )
        ],
    )
    return fig