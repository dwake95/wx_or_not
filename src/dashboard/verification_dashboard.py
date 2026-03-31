#!/usr/bin/env python3
"""
Verification Dashboard — Plotly Dash app for weather model verification metrics.

Displays model comparison, accuracy over time, lead time degradation,
regional heatmaps, decision metrics, and live collection stats.

Handles the case where verification_scores is empty by showing a
"collecting data..." placeholder with model_forecasts counts.

Run on port 8052.
"""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
from dash import Dash, html, dcc, dash_table, Input, Output, callback

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.config.regions import REGIONS

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

REGION_BOUNDS = {
    name: cfg["bounds"] for name, cfg in REGIONS.items()
}

REGION_LABELS = {
    name: cfg["name"] for name, cfg in REGIONS.items()
}

MODEL_COLORS = {
    "GFS": "#1f77b4",
    "GFS_0.25": "#1f77b4",
    "NAM": "#ff7f0e",
    "NAM_12km": "#ff7f0e",
    "HRRR": "#2ca02c",
}


def _safe_query(query: str, params: tuple = ()) -> pd.DataFrame:
    """Run a read query and return a DataFrame; empty on error."""
    try:
        with get_db_connection() as conn:
            return pd.read_sql_query(query, conn, params=params)
    except Exception as e:
        print(f"[dashboard] query error: {e}")
        return pd.DataFrame()


def classify_region(lat: float, lon: float) -> str:
    """Map a lat/lon point to the nearest configured region."""
    for name, bounds in REGION_BOUNDS.items():
        if (bounds["lat_min"] <= lat <= bounds["lat_max"]
                and bounds["lon_min"] <= lon <= bounds["lon_max"]):
            return REGION_LABELS[name]
    return "Other"


# ---------------------------------------------------------------------------
# Data loaders (called on each callback so data stays fresh)
# ---------------------------------------------------------------------------

def load_verification_scores(verification_type_filter: str = "both") -> pd.DataFrame:
    """Load verification scores with optional filtering by verification type."""
    df = _safe_query("SELECT * FROM verification_scores ORDER BY valid_time DESC")
    if not df.empty:
        # Apply verification type filter
        if verification_type_filter != "both":
            # Handle legacy records where verification_type might be NULL
            if "verification_type" in df.columns:
                # Treat NULL as 'station_obs' for backwards compatibility
                df["verification_type"] = df["verification_type"].fillna("station_obs")
                df = df[df["verification_type"] == verification_type_filter]
            else:
                # If column doesn't exist yet, assume all are station_obs
                if verification_type_filter != "station_obs":
                    return pd.DataFrame()  # No model_analysis data yet

        # Add region classification
        if "location_lat" in df.columns and "location_lon" in df.columns:
            df["region"] = df.apply(
                lambda r: classify_region(r["location_lat"], r["location_lon"]), axis=1
            )
    return df


def load_forecast_counts() -> pd.DataFrame:
    return _safe_query("""
        SELECT model_name,
               COUNT(*) AS row_count,
               MAX(init_time) AS last_init_time,
               MAX(created_at) AS last_created
        FROM model_forecasts
        GROUP BY model_name
    """)


def load_observation_counts() -> pd.DataFrame:
    return _safe_query("""
        SELECT obs_type,
               COUNT(*) AS row_count,
               MAX(obs_time) AS last_obs_time
        FROM observations
        GROUP BY obs_type
    """)


# ---------------------------------------------------------------------------
# App layout
# ---------------------------------------------------------------------------

app = Dash(
    __name__,
    title="Weather Verification Dashboard",
    update_title="Updating...",
)

app.layout = html.Div(
    style={"fontFamily": "Segoe UI, Roboto, sans-serif", "margin": "0 auto",
           "maxWidth": "1400px", "padding": "20px", "backgroundColor": "#f8f9fa"},
    children=[
        # -- Header --
        html.Div(
            style={"backgroundColor": "#2c3e50", "color": "white", "padding": "20px 30px",
                   "borderRadius": "8px", "marginBottom": "20px"},
            children=[
                html.H1("Weather Model Verification Dashboard",
                         style={"margin": "0 0 5px 0", "fontSize": "28px"}),
                html.P("Real-time forecast accuracy & decision metrics",
                       style={"margin": 0, "opacity": 0.8}),
            ],
        ),

        # -- Live stats header --
        html.Div(id="live-stats", style={"marginBottom": "20px"}),

        # -- Variable selector --
        html.Div(
            style={"marginBottom": "20px", "display": "flex", "alignItems": "center", "gap": "12px"},
            children=[
                html.Label("Variable:", style={"fontWeight": "bold"}),
                dcc.Dropdown(
                    id="variable-dropdown",
                    options=[
                        {"label": "Temperature 2m", "value": "temperature_2m"},
                        {"label": "Wind Speed 10m", "value": "wind_speed_10m"},
                        {"label": "MSLP", "value": "mslp"},
                        {"label": "Dewpoint 2m", "value": "dewpoint_2m"},
                    ],
                    value="temperature_2m",
                    clearable=False,
                    style={"width": "260px"},
                ),
            ],
        ),

        # -- Verification type filter --
        html.Div(
            style={"marginBottom": "20px", "display": "flex", "alignItems": "center", "gap": "12px"},
            children=[
                html.Label("Verification Type:", style={"fontWeight": "bold"}),
                dcc.RadioItems(
                    id="verification-type-filter",
                    options=[
                        {"label": " Both", "value": "both"},
                        {"label": " Station Obs", "value": "station_obs"},
                        {"label": " Model Analysis", "value": "model_analysis"},
                    ],
                    value="both",
                    inline=True,
                    style={"display": "flex", "gap": "20px"},
                    labelStyle={"cursor": "pointer"},
                ),
            ],
        ),

        # -- Tabs for different views --
        dcc.Tabs(
            id="tabs",
            value="verification",
            children=[
                dcc.Tab(
                    label="Verification Metrics",
                    value="verification",
                    children=[
                        # -- Charts row 1 --
                        html.Div(
                            style={"display": "grid", "gridTemplateColumns": "1fr 1fr", "gap": "20px",
                                   "marginBottom": "20px", "marginTop": "20px"},
                            children=[
                                html.Div(dcc.Graph(id="model-comparison-chart"),
                                         style={"backgroundColor": "white", "borderRadius": "8px",
                                                "padding": "10px", "boxShadow": "0 1px 3px rgba(0,0,0,0.12)"}),
                                html.Div(dcc.Graph(id="accuracy-over-time-chart"),
                                         style={"backgroundColor": "white", "borderRadius": "8px",
                                                "padding": "10px", "boxShadow": "0 1px 3px rgba(0,0,0,0.12)"}),
                            ],
                        ),

                        # -- Charts row 2 --
                        html.Div(
                            style={"display": "grid", "gridTemplateColumns": "1fr 1fr", "gap": "20px",
                                   "marginBottom": "20px"},
                            children=[
                                html.Div(dcc.Graph(id="lead-time-chart"),
                                         style={"backgroundColor": "white", "borderRadius": "8px",
                                                "padding": "10px", "boxShadow": "0 1px 3px rgba(0,0,0,0.12)"}),
                                html.Div(dcc.Graph(id="regional-heatmap"),
                                         style={"backgroundColor": "white", "borderRadius": "8px",
                                                "padding": "10px", "boxShadow": "0 1px 3px rgba(0,0,0,0.12)"}),
                            ],
                        ),

                        # -- Decision metrics table --
                        html.Div(
                            style={"backgroundColor": "white", "borderRadius": "8px",
                                   "padding": "20px", "boxShadow": "0 1px 3px rgba(0,0,0,0.12)",
                                   "marginBottom": "20px"},
                            children=[
                                html.H3("Decision Metrics (Last 7 Days)", style={"marginTop": 0}),
                                html.Div(id="decision-metrics-table"),
                            ],
                        ),
                    ],
                ),
                dcc.Tab(
                    label="Model Performance",
                    value="performance",
                    children=[html.Div(id="performance-tab-content", style={"padding": "20px"})],
                ),
                dcc.Tab(
                    label="Ensemble Consensus",
                    value="ensemble",
                    children=[html.Div(id="ensemble-tab-content", style={"padding": "20px"})],
                ),
                dcc.Tab(
                    label="Weather Regimes",
                    value="regimes",
                    children=[html.Div(id="regimes-tab-content", style={"padding": "20px"})],
                ),
                dcc.Tab(
                    label="Physical Consistency",
                    value="physical",
                    children=[html.Div(id="physical-tab-content", style={"padding": "20px"})],
                ),
            ],
        ),

        # -- Auto-refresh every 5 minutes --
        dcc.Interval(id="interval-refresh", interval=5 * 60 * 1000, n_intervals=0),
    ],
)


# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------

@callback(
    Output("live-stats", "children"),
    Input("interval-refresh", "n_intervals"),
)
def update_live_stats(_n):
    fc = load_forecast_counts()
    obs = load_observation_counts()
    vs_count_df = _safe_query("SELECT COUNT(*) AS cnt FROM verification_scores")
    vs_count = int(vs_count_df.iloc[0]["cnt"]) if not vs_count_df.empty else 0

    cards = []
    # Forecast model cards
    if not fc.empty:
        for _, row in fc.iterrows():
            freshness = ""
            if row.get("last_created") and not pd.isna(row["last_created"]):
                last = pd.Timestamp(row["last_created"])
                if last.tzinfo is None:
                    last = last.tz_localize("UTC")
                age = datetime.now(timezone.utc) - last
                hrs = age.total_seconds() / 3600
                freshness = f"{hrs:.1f}h ago"
            cards.append(
                html.Div(
                    style={"backgroundColor": "#3498db", "color": "white",
                           "padding": "15px 20px", "borderRadius": "8px",
                           "minWidth": "180px"},
                    children=[
                        html.Div(row["model_name"], style={"fontWeight": "bold", "fontSize": "16px"}),
                        html.Div(f"{int(row['row_count']):,} forecasts",
                                 style={"fontSize": "22px", "fontWeight": "bold"}),
                        html.Div(freshness, style={"opacity": 0.8, "fontSize": "13px"}),
                    ],
                )
            )

    # Observation cards
    if not obs.empty:
        for _, row in obs.iterrows():
            cards.append(
                html.Div(
                    style={"backgroundColor": "#27ae60", "color": "white",
                           "padding": "15px 20px", "borderRadius": "8px",
                           "minWidth": "180px"},
                    children=[
                        html.Div(row["obs_type"].upper(), style={"fontWeight": "bold", "fontSize": "16px"}),
                        html.Div(f"{int(row['row_count']):,} obs",
                                 style={"fontSize": "22px", "fontWeight": "bold"}),
                    ],
                )
            )

    # Verification card
    cards.append(
        html.Div(
            style={"backgroundColor": "#8e44ad" if vs_count > 0 else "#95a5a6",
                   "color": "white", "padding": "15px 20px", "borderRadius": "8px",
                   "minWidth": "180px"},
            children=[
                html.Div("Verification Pairs", style={"fontWeight": "bold", "fontSize": "16px"}),
                html.Div(f"{vs_count:,}" if vs_count > 0 else "0 — awaiting data",
                         style={"fontSize": "22px", "fontWeight": "bold"}),
            ],
        )
    )

    return html.Div(
        style={"display": "flex", "gap": "15px", "flexWrap": "wrap"},
        children=cards,
    )


def _empty_figure(message: str) -> go.Figure:
    """Return a placeholder figure with a centered message."""
    fig = go.Figure()
    fig.add_annotation(
        text=message, xref="paper", yref="paper", x=0.5, y=0.5,
        showarrow=False, font=dict(size=18, color="#7f8c8d"),
    )
    fig.update_layout(
        xaxis=dict(visible=False), yaxis=dict(visible=False),
        plot_bgcolor="white", height=350,
    )
    return fig


# -- 1. Model Comparison Bar Chart --
@callback(
    Output("model-comparison-chart", "figure"),
    Input("variable-dropdown", "value"),
    Input("verification-type-filter", "value"),
    Input("interval-refresh", "n_intervals"),
)
def update_model_comparison(variable, verification_type, _n):
    df = load_verification_scores(verification_type)
    if df.empty or variable not in df["variable"].unique():
        return _empty_figure("Collecting verification data...\nRun verification to populate.")

    sub = df[df["variable"] == variable]
    agg = sub.groupby("model_name")["absolute_error"].mean().reset_index()
    agg.columns = ["Model", "MAE"]

    title_suffix = {
        "station_obs": " (Station Obs)",
        "model_analysis": " (Model Analysis)",
        "both": ""
    }.get(verification_type, "")

    fig = px.bar(
        agg, x="Model", y="MAE",
        color="Model",
        color_discrete_map=MODEL_COLORS,
        title=f"Mean Absolute Error by Model — {variable}{title_suffix}",
    )
    fig.update_layout(showlegend=False, height=350, plot_bgcolor="white")
    return fig


# -- 2. Accuracy Over Time (7-day rolling MAE) --
@callback(
    Output("accuracy-over-time-chart", "figure"),
    Input("variable-dropdown", "value"),
    Input("verification-type-filter", "value"),
    Input("interval-refresh", "n_intervals"),
)
def update_accuracy_over_time(variable, verification_type, _n):
    df = load_verification_scores(verification_type)
    if df.empty or variable not in df["variable"].unique():
        return _empty_figure("Collecting verification data...\nRun verification to populate.")

    sub = df[df["variable"] == variable].copy()
    sub["date"] = pd.to_datetime(sub["valid_time"]).dt.date

    daily = sub.groupby(["date", "model_name"])["absolute_error"].mean().reset_index()
    daily = daily.sort_values("date")

    fig = go.Figure()
    for model in daily["model_name"].unique():
        m = daily[daily["model_name"] == model].copy()
        m["rolling_mae"] = m["absolute_error"].rolling(window=7, min_periods=1).mean()
        fig.add_trace(go.Scatter(
            x=m["date"], y=m["rolling_mae"],
            mode="lines+markers", name=model,
            line=dict(color=MODEL_COLORS.get(model), width=2),
        ))

    title_suffix = {
        "station_obs": " (Station Obs)",
        "model_analysis": " (Model Analysis)",
        "both": ""
    }.get(verification_type, "")

    fig.update_layout(
        title=f"7-Day Rolling MAE — {variable}{title_suffix}",
        xaxis_title="Date", yaxis_title="MAE",
        height=350, plot_bgcolor="white", legend=dict(orientation="h", y=-0.2),
    )
    return fig


# -- 3. Lead Time Degradation --
@callback(
    Output("lead-time-chart", "figure"),
    Input("variable-dropdown", "value"),
    Input("verification-type-filter", "value"),
    Input("interval-refresh", "n_intervals"),
)
def update_lead_time(variable, verification_type, _n):
    df = load_verification_scores(verification_type)
    if df.empty or variable not in df["variable"].unique():
        return _empty_figure("Collecting verification data...\nRun verification to populate.")

    sub = df[df["variable"] == variable].copy()

    # Bucket lead times
    bins = [0, 1, 3, 6, 12, 24, 48, 9999]
    labels = ["0-1h", "1-3h", "3-6h", "6-12h", "12-24h", "24-48h", "48h+"]
    sub["lead_bucket"] = pd.cut(sub["lead_time_hours"], bins=bins, labels=labels, right=True)

    agg = sub.groupby(["lead_bucket", "model_name"])["absolute_error"].mean().reset_index()

    fig = go.Figure()
    for model in agg["model_name"].unique():
        m = agg[agg["model_name"] == model]
        fig.add_trace(go.Scatter(
            x=m["lead_bucket"].astype(str), y=m["absolute_error"],
            mode="lines+markers", name=model,
            line=dict(color=MODEL_COLORS.get(model), width=2),
        ))

    title_suffix = {
        "station_obs": " (Station Obs)",
        "model_analysis": " (Model Analysis)",
        "both": ""
    }.get(verification_type, "")

    fig.update_layout(
        title=f"Lead Time Degradation — {variable}{title_suffix}",
        xaxis_title="Lead Time", yaxis_title="MAE",
        height=350, plot_bgcolor="white", legend=dict(orientation="h", y=-0.2),
    )
    return fig


# -- 4. Regional Heatmap --
@callback(
    Output("regional-heatmap", "figure"),
    Input("variable-dropdown", "value"),
    Input("verification-type-filter", "value"),
    Input("interval-refresh", "n_intervals"),
)
def update_regional_heatmap(variable, verification_type, _n):
    df = load_verification_scores(verification_type)
    if df.empty or variable not in df["variable"].unique():
        return _empty_figure("Collecting verification data...\nRun verification to populate.")

    sub = df[df["variable"] == variable]
    agg = sub.groupby(["region", "model_name"])["absolute_error"].mean().reset_index()

    if agg.empty:
        return _empty_figure("No regional data yet.")

    pivot = agg.pivot(index="region", columns="model_name", values="absolute_error")
    regions = pivot.index.tolist()
    models = pivot.columns.tolist()

    fig = go.Figure(data=go.Heatmap(
        z=pivot.values,
        x=models,
        y=regions,
        colorscale="YlOrRd",
        colorbar_title="MAE",
        text=np.round(pivot.values, 2),
        texttemplate="%{text}",
    ))

    title_suffix = {
        "station_obs": " (Station Obs)",
        "model_analysis": " (Model Analysis)",
        "both": ""
    }.get(verification_type, "")

    fig.update_layout(
        title=f"Regional Model Skill — {variable}{title_suffix}",
        height=350, plot_bgcolor="white",
    )
    return fig


# -- 5. Decision Metrics Table --
@callback(
    Output("decision-metrics-table", "children"),
    Input("variable-dropdown", "value"),
    Input("verification-type-filter", "value"),
    Input("interval-refresh", "n_intervals"),
)
def update_decision_table(variable, verification_type, _n):
    df = load_verification_scores(verification_type)
    if df.empty:
        return html.Div(
            "No verification data yet. Decision metrics (CSI, Hit Rate, FAR) will appear "
            "after verification runs against collected observations.",
            style={"color": "#7f8c8d", "padding": "30px", "textAlign": "center",
                   "fontSize": "16px"},
        )

    # Filter to last 7 days
    now = pd.Timestamp.now(tz="UTC")
    sub = df.copy()
    sub["valid_time"] = pd.to_datetime(sub["valid_time"], utc=True)
    sub = sub[(sub["variable"] == variable) & (sub["valid_time"] >= now - timedelta(days=7))]

    if sub.empty:
        return html.Div("No data in last 7 days for this variable.",
                         style={"color": "#7f8c8d", "padding": "20px", "textAlign": "center"})

    # Compute decision metrics per model using thresholds from verification system
    from src.verification.forecast_verification import VARIABLE_MAPPINGS, calculate_threshold_metrics

    thresholds = VARIABLE_MAPPINGS.get(variable, {}).get("default_thresholds", [])
    if not thresholds:
        return html.Div("No decision thresholds configured for this variable.",
                         style={"color": "#7f8c8d", "padding": "20px", "textAlign": "center"})

    rows = []
    for model in sub["model_name"].unique():
        msub = sub[sub["model_name"] == model]
        hits = misses = false_alarms = correct_negatives = 0
        for _, r in msub.iterrows():
            for thresh in thresholds:
                res = calculate_threshold_metrics(r["forecast_value"], r["observed_value"], [thresh])
                outcome = res[thresh]["outcome"]
                if outcome == "hit":
                    hits += 1
                elif outcome == "miss":
                    misses += 1
                elif outcome == "false_alarm":
                    false_alarms += 1
                else:
                    correct_negatives += 1

        total_pos = hits + misses + false_alarms
        csi = hits / total_pos if total_pos > 0 else 0
        hit_rate = hits / (hits + misses) if (hits + misses) > 0 else 0
        far = false_alarms / (false_alarms + hits) if (false_alarms + hits) > 0 else 0

        # Determine verification type label
        if "verification_type" in msub.columns:
            vtype = msub["verification_type"].mode()[0] if not msub["verification_type"].isna().all() else "station_obs"
            vtype_label = {"station_obs": "Station", "model_analysis": "Analysis"}.get(vtype, "Mixed")
        else:
            vtype_label = "Station"

        rows.append({
            "Model": model,
            "Variable": variable,
            "Verif Type": vtype_label,
            "CSI": round(csi, 3),
            "Hit Rate": round(hit_rate, 3),
            "FAR": round(far, 3),
            "Hits": hits,
            "Misses": misses,
            "False Alarms": false_alarms,
            "Pairs": len(msub),
        })

    if not rows:
        return html.Div("Insufficient data for decision metrics.",
                         style={"color": "#7f8c8d", "padding": "20px", "textAlign": "center"})

    table_df = pd.DataFrame(rows)
    return dash_table.DataTable(
        data=table_df.to_dict("records"),
        columns=[{"name": c, "id": c} for c in table_df.columns],
        style_header={"backgroundColor": "#2c3e50", "color": "white",
                      "fontWeight": "bold", "textAlign": "center"},
        style_cell={"textAlign": "center", "padding": "8px 12px"},
        style_data_conditional=[
            {"if": {"filter_query": "{CSI} >= 0.7"}, "backgroundColor": "#d5f5e3"},
            {"if": {"filter_query": "{CSI} < 0.3"}, "backgroundColor": "#fadbd8"},
        ],
    )


# ---------------------------------------------------------------------------
# New tab callbacks
# ---------------------------------------------------------------------------

@callback(Output("performance-tab-content", "children"), [Input("interval-refresh", "n_intervals")])
def update_performance_tab(_n):
    """Model Performance tab - rolling MAE by model/variable/region."""
    df = _safe_query("""
        SELECT model_name, variable, region, lead_time_hours,
               mae_7d, mae_30d, rmse_7d, bias_7d, rank_7d, sample_count_7d
        FROM model_performance
        ORDER BY variable, region, rank_7d
    """)

    if df.empty:
        return html.Div("No model performance data available. Run feature pipeline to populate.",
                       style={"color": "#7f8c8d", "padding": "20px", "textAlign": "center"})

    return html.Div([
        html.H3("Rolling Model Performance Metrics", style={"marginBottom": "15px"}),
        dash_table.DataTable(
            data=df.to_dict("records"),
            columns=[
                {"name": "Model", "id": "model_name"},
                {"name": "Variable", "id": "variable"},
                {"name": "Region", "id": "region"},
                {"name": "Lead Time (h)", "id": "lead_time_hours"},
                {"name": "MAE 7d", "id": "mae_7d", "type": "numeric", "format": {"specifier": ".3f"}},
                {"name": "MAE 30d", "id": "mae_30d", "type": "numeric", "format": {"specifier": ".3f"}},
                {"name": "RMSE 7d", "id": "rmse_7d", "type": "numeric", "format": {"specifier": ".3f"}},
                {"name": "Bias 7d", "id": "bias_7d", "type": "numeric", "format": {"specifier": ".3f"}},
                {"name": "Rank", "id": "rank_7d"},
                {"name": "Samples", "id": "sample_count_7d"},
            ],
            style_header={"backgroundColor": "#2c3e50", "color": "white",
                         "fontWeight": "bold", "textAlign": "center"},
            style_cell={"textAlign": "center", "padding": "8px 12px"},
            style_data_conditional=[
                {"if": {"filter_query": "{rank_7d} = 1"}, "backgroundColor": "#d5f5e3"},
                {"if": {"filter_query": "{rank_7d} > 3"}, "backgroundColor": "#fadbd8"},
            ],
            page_size=20,
        ),
    ])


@callback(Output("ensemble-tab-content", "children"), [Input("interval-refresh", "n_intervals")])
def update_ensemble_tab(_n):
    """Ensemble Consensus tab - inter-model spread and outlier frequency."""
    df = _safe_query("""
        SELECT variable, region, lead_time_hours,
               AVG(consensus_std) as avg_spread,
               AVG(n_models) as avg_n_models,
               COUNT(*) as n_forecasts
        FROM ensemble_consensus
        WHERE valid_time >= NOW() - INTERVAL '7 days'
        GROUP BY variable, region, lead_time_hours
        ORDER BY variable, region, lead_time_hours
    """)

    if df.empty:
        return html.Div("No ensemble consensus data available. Run ensemble consensus calculator.",
                       style={"color": "#7f8c8d", "padding": "20px", "textAlign": "center"})

    # Spread over time chart
    time_df = _safe_query("""
        SELECT valid_time, variable, consensus_std, n_models
        FROM ensemble_consensus
        WHERE valid_time >= NOW() - INTERVAL '7 days'
        ORDER BY valid_time
    """)

    if not time_df.empty:
        time_df["valid_time"] = pd.to_datetime(time_df["valid_time"])
        spread_chart = px.line(
            time_df,
            x="valid_time",
            y="consensus_std",
            color="variable",
            title="Inter-Model Spread Over Time (Last 7 Days)",
            labels={"consensus_std": "Spread (σ)", "valid_time": "Time"},
        )
    else:
        spread_chart = go.Figure()

    return html.Div([
        html.H3("Ensemble Consensus Metrics", style={"marginBottom": "15px"}),
        dcc.Graph(figure=spread_chart, style={"marginBottom": "20px"}),
        dash_table.DataTable(
            data=df.to_dict("records"),
            columns=[
                {"name": "Variable", "id": "variable"},
                {"name": "Region", "id": "region"},
                {"name": "Lead Time (h)", "id": "lead_time_hours"},
                {"name": "Avg Spread", "id": "avg_spread", "type": "numeric", "format": {"specifier": ".3f"}},
                {"name": "Avg N Models", "id": "avg_n_models", "type": "numeric", "format": {"specifier": ".1f"}},
                {"name": "Forecasts", "id": "n_forecasts"},
            ],
            style_header={"backgroundColor": "#2c3e50", "color": "white",
                         "fontWeight": "bold", "textAlign": "center"},
            style_cell={"textAlign": "center", "padding": "8px 12px"},
            page_size=20,
        ),
    ])


@callback(Output("regimes-tab-content", "children"), [Input("interval-refresh", "n_intervals")])
def update_regimes_tab(_n):
    """Weather Regimes tab - regime distribution and regime-conditional skill."""
    df = _safe_query("""
        SELECT regime, region, COUNT(*) as frequency
        FROM weather_regimes
        WHERE valid_time >= NOW() - INTERVAL '30 days'
        GROUP BY regime, region
        ORDER BY region, frequency DESC
    """)

    if df.empty:
        return html.Div("No weather regime data available. Run regime detector.",
                       style={"color": "#7f8c8d", "padding": "20px", "textAlign": "center"})

    # Pie chart of regime distribution
    total_df = df.groupby("regime")["frequency"].sum().reset_index()
    pie_chart = px.pie(
        total_df,
        values="frequency",
        names="regime",
        title="Weather Regime Distribution (Last 30 Days)",
    )

    return html.Div([
        html.H3("Weather Regime Analysis", style={"marginBottom": "15px"}),
        dcc.Graph(figure=pie_chart, style={"marginBottom": "20px"}),
        html.H4("Regime Frequency by Region", style={"marginTop": "20px", "marginBottom": "10px"}),
        dash_table.DataTable(
            data=df.to_dict("records"),
            columns=[
                {"name": "Regime", "id": "regime"},
                {"name": "Region", "id": "region"},
                {"name": "Frequency", "id": "frequency"},
            ],
            style_header={"backgroundColor": "#2c3e50", "color": "white",
                         "fontWeight": "bold", "textAlign": "center"},
            style_cell={"textAlign": "center", "padding": "8px 12px"},
            page_size=20,
        ),
    ])


@callback(Output("physical-tab-content", "children"), [Input("interval-refresh", "n_intervals")])
def update_physical_tab(_n):
    """Physical Consistency tab - consistency scores and flag rates."""
    # Get consistency scores by model
    score_df = _safe_query("""
        SELECT
            model_name,
            AVG(CASE WHEN passed THEN 1.0 ELSE 0.0 END) as pass_rate,
            COUNT(*) as total_checks,
            SUM(CASE WHEN severity = 'severe' THEN 1 ELSE 0 END) as severe_failures,
            SUM(CASE WHEN severity = 'moderate' THEN 1 ELSE 0 END) as moderate_failures,
            SUM(CASE WHEN severity = 'minor' THEN 1 ELSE 0 END) as minor_failures
        FROM physical_consistency_checks
        WHERE created_at >= NOW() - INTERVAL '7 days'
        GROUP BY model_name
        ORDER BY pass_rate DESC
    """)

    # Get check failure breakdown
    check_df = _safe_query("""
        SELECT
            check_name,
            COUNT(*) as total,
            SUM(CASE WHEN passed THEN 1 ELSE 0 END) as passed,
            SUM(CASE WHEN NOT passed THEN 1 ELSE 0 END) as failed
        FROM physical_consistency_checks
        WHERE created_at >= NOW() - INTERVAL '7 days'
        GROUP BY check_name
        ORDER BY failed DESC
    """)

    if score_df.empty:
        return html.Div("No physical consistency data available. Run physical consistency checker.",
                       style={"color": "#7f8c8d", "padding": "20px", "textAlign": "center"})

    return html.Div([
        html.H3("Physical Consistency Analysis", style={"marginBottom": "15px"}),

        html.H4("Consistency Scores by Model (Last 7 Days)", style={"marginTop": "20px", "marginBottom": "10px"}),
        dash_table.DataTable(
            data=score_df.to_dict("records"),
            columns=[
                {"name": "Model", "id": "model_name"},
                {"name": "Pass Rate", "id": "pass_rate", "type": "numeric", "format": {"specifier": ".1%"}},
                {"name": "Total Checks", "id": "total_checks"},
                {"name": "Severe Failures", "id": "severe_failures"},
                {"name": "Moderate Failures", "id": "moderate_failures"},
                {"name": "Minor Failures", "id": "minor_failures"},
            ],
            style_header={"backgroundColor": "#2c3e50", "color": "white",
                         "fontWeight": "bold", "textAlign": "center"},
            style_cell={"textAlign": "center", "padding": "8px 12px"},
            style_data_conditional=[
                {"if": {"filter_query": "{pass_rate} >= 0.95"}, "backgroundColor": "#d5f5e3"},
                {"if": {"filter_query": "{pass_rate} < 0.80"}, "backgroundColor": "#fadbd8"},
            ],
        ),

        html.H4("Check Failure Rates", style={"marginTop": "30px", "marginBottom": "10px"}),
        dash_table.DataTable(
            data=check_df.to_dict("records"),
            columns=[
                {"name": "Check Name", "id": "check_name"},
                {"name": "Total", "id": "total"},
                {"name": "Passed", "id": "passed"},
                {"name": "Failed", "id": "failed"},
            ],
            style_header={"backgroundColor": "#2c3e50", "color": "white",
                         "fontWeight": "bold", "textAlign": "center"},
            style_cell={"textAlign": "center", "padding": "8px 12px"},
        ),
    ])


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8052, debug=False)
