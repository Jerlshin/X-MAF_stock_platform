"""Assemble the FastAPI application from its routers.

Router registration order sets the order routes appear in `/docs` and in the
OpenAPI document, so it is fixed to match the order the single-module app
declared them in — the schema is part of what clients see.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from investment_research.interfaces.http.routers import (
    catalog,
    ingestion,
    reports,
    screener,
)
from investment_research.platform.paths import UI_ROOT

app = FastAPI(title="StockStartAI Investment Research System")
app.mount("/ui", StaticFiles(directory=UI_ROOT), name="ui")

app.include_router(catalog.router)
app.include_router(screener.router)
app.include_router(ingestion.router)
app.include_router(reports.router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
