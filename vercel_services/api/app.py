"""Stateless preview metadata. The production platform API stays on Render."""
from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


@app.get("/preview-api/healthz")
def health():
    return JSONResponse(
        {"service": "preview-api", "mode": "metadata_only", "trading": False, "live_payments": False},
        headers={"Cache-Control": "no-store"},
    )
