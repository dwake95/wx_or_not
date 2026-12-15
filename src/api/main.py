"""
Weather Model Selector - Dashboard API

FastAPI application for monitoring system health and verification metrics.
Serves model selection from src.ml.selector_service.
"""
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.api import dashboard
from src.ml import pick_log, selector_service
from src.utils.database import get_db_connection

# Initialize FastAPI app
app = FastAPI(
    title="Weather Model Selector Dashboard",
    description="Monitoring and visualization for forecast verification system",
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
)

# CORS middleware for development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # In production, restrict to specific origins
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
app.include_router(dashboard.router, prefix="/api", tags=["dashboard"])

# Mount static files
static_dir = Path(__file__).parent.parent.parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# Root endpoint serves dashboard HTML
@app.get("/", response_class=HTMLResponse)
async def root():
    """Serve main dashboard page."""
    templates_dir = Path(__file__).parent.parent.parent / "templates"
    dashboard_html = templates_dir / "dashboard.html"

    if dashboard_html.exists():
        return dashboard_html.read_text()
    else:
        return """
        <html>
            <head><title>Weather Model Selector</title></head>
            <body>
                <h1>Weather Model Selector Dashboard</h1>
                <p>Dashboard UI is being set up...</p>
                <p><a href="/api/docs">API Documentation</a></p>
            </body>
        </html>
        """

@app.get("/health")
async def health_check():
    """
    Report whether the service can actually serve a pick, not merely that the
    process is up.

    The previous version returned "healthy" unconditionally, which stayed green
    through the entire period the recommendation endpoint was fabricating a
    GFS answer from a model file that did not exist. Health that cannot go red
    is not a health check.
    """
    variables = selector_service.available_variables()
    detail: Dict[str, Any] = {
        "service": "weather-model-selector",
        "version": "1.0.0",
        "servable_variables": variables,
    }

    if not variables:
        detail["status"] = "unhealthy"
        detail["reason"] = "no trained selector in models/"
        return JSONResponse(status_code=503, content=detail)

    # Serving applies a bias correction and a band from lattice_model_error_stats.
    # selector_service refuses a stat older than STATS_MAX_STALE_DAYS and falls
    # back to uncorrected output, so a stale table degrades every pick silently.
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT max(as_of_date) FROM lattice_model_error_stats")
                row = cur.fetchone()
        stats_as_of = row[0] if row else None
    except Exception as e:
        detail["status"] = "unhealthy"
        detail["reason"] = f"error stats unreadable: {e}"
        return JSONResponse(status_code=503, content=detail)

    detail["stats_as_of"] = str(stats_as_of) if stats_as_of else None
    if stats_as_of is None:
        detail["status"] = "unhealthy"
        detail["reason"] = "lattice_model_error_stats is empty"
        return JSONResponse(status_code=503, content=detail)

    age = (date.today() - stats_as_of).days
    detail["stats_age_days"] = age
    detail["stats_max_stale_days"] = selector_service.STATS_MAX_STALE_DAYS
    if age > selector_service.STATS_MAX_STALE_DAYS:
        detail["status"] = "degraded"
        detail["reason"] = (
            f"error stats are {age} days old; picks are served uncorrected "
            f"and without a band. Check the build_error_stats cron."
        )
        return JSONResponse(status_code=503, content=detail)

    detail["status"] = "healthy"
    return detail


@app.get("/api/v1/select")
async def select_model(
    variable: str = Query(..., description="Canonical variable, e.g. wind_speed_10m"),
    station_id: str = Query(..., description="Station or buoy id, e.g. KSEA"),
    valid_time: Optional[str] = Query(
        None, description="ISO-8601 target time, e.g. 2026-12-16T06:00:00Z"),
    lead_hours: Optional[int] = Query(
        None, description="Hours from now; used only when valid_time is absent"),
    require_verified: bool = Query(
        True, description="Prefer a candidate that has a verified bias at this lead"),
    log: bool = Query(
        True, description="Record this pick in selector_pick_log for later scoring"),
):
    """
    Return the recommended model for one station and one target time, with its
    bias-corrected value, verified error band, and the full candidate ranking.

    This is station-scoped and target-time-scoped because that is the grain the
    error statistics are measured at. The retired /api/v1/recommend took a
    region and a lead, which no stat in the system is keyed by.
    """
    if valid_time is not None:
        try:
            vt = datetime.fromisoformat(valid_time.replace("Z", "+00:00"))
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail=f"valid_time {valid_time!r} is not ISO-8601")
        if vt.tzinfo is None:
            vt = vt.replace(tzinfo=timezone.utc)
    elif lead_hours is not None:
        vt = (datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
              + timedelta(hours=lead_hours))
    else:
        raise HTTPException(
            status_code=422, detail="give either valid_time or lead_hours")

    servable = selector_service.available_variables()
    if variable not in servable:
        raise HTTPException(
            status_code=404,
            detail=f"no trained selector for {variable!r}; have {servable}")

    # No blanket except-Exception here. The version this replaced caught every
    # failure and returned {"recommended_model": "GFS_0.25", "confidence": 0.5},
    # so a missing model file, an unreachable database and a genuine GFS
    # recommendation were indistinguishable to the caller -- and because the
    # model file never existed, every single response was that fabrication.
    # A failure now surfaces as a 5xx.
    result = selector_service.select(
        variable=variable, station_id=station_id, valid_time=vt,
        require_verified=require_verified)

    if result.get("status") != "ok":
        # select() reports its own refusals (no candidates, stats too stale) in
        # `status`; pass them through as 404 rather than dressing them as a pick.
        raise HTTPException(status_code=404, detail=result)

    # Recorded before the outcome exists, with the always-GFS counterfactual
    # alongside it, so the gain can eventually be shown prospectively rather
    # than only by replaying history the model was fitted on. log_pick never
    # raises: a bookkeeping failure must not cost the caller its forecast.
    if log:
        pick_id = pick_log.log_pick(result, served_by='api')
        if pick_id is not None:
            result = {**result, 'pick_id': pick_id}

    return result


@app.get("/api/v1/recommend")
async def get_recommendation_retired():
    """Retired: superseded by /api/v1/select."""
    raise HTTPException(
        status_code=410,
        detail={
            "error": "This endpoint is retired.",
            "replacement": "/api/v1/select",
            "why": (
                "It was backed by model_recommender.recommend(), which loads "
                "models/recommender.pkl. That file has never existed, so the "
                "endpoint returned a hardcoded GFS_0.25 at confidence 0.5 for "
                "every request it ever served. It also took a region and a "
                "lead_hours, which no error statistic in this system is keyed "
                "by. /api/v1/select takes a station and a target time, which "
                "are the grain the statistics are measured at."
            ),
        },
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "src.api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        log_level="info"
    )
