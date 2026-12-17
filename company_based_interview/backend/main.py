from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from backend.routes import interview_flow as flow_routes
from backend.routes import dev_tools as dev_routes
from backend.routes import interviews as interviews_routes
from backend.routes import packages as packages_routes
from backend.routes import questions as questions_routes
from backend.routes import roles as roles_routes
from backend.routes import companies as companies_routes
from backend.routes import documents, health
from backend.core.config import settings


from backend.routes.voice import router as voice_router

from backend.routes.live_interview import router as live_router
from backend.routes.fillers import router as filler_router
from backend.routes.reports import router as report_router
from backend.core.rate_limit import limit_per_minute
from backend.core.logging_setup import setup_logging

setup_logging()

from backend.database.migration import run_migrations

run_migrations()

app = FastAPI(
    title="Company Based Interview API",
    debug=settings.DEBUG,
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(self), microphone=(self), geolocation=()",
}
APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self' ws: wss:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
MAX_BODY_BYTES = max(settings.MAX_PDF_MB, settings.MAX_AUDIO_MB) * 1024 * 1024


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"detail": "Request body is too large."})
    response = await call_next(request)
    for key, value in SECURITY_HEADERS.items():
        response.headers.setdefault(key, value)
    if request.url.path == "/app" or request.url.path.startswith("/app/"):
        response.headers["Content-Security-Policy"] = APP_CSP
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


app.include_router(health.router)
app.include_router(documents.router)
app.include_router(questions_routes.router)
app.include_router(companies_routes.router)
app.include_router(roles_routes.router)
app.include_router(packages_routes.router)
app.include_router(interviews_routes.router)
app.include_router(dev_routes.router)
app.include_router(flow_routes.router, dependencies=[Depends(limit_per_minute("interview-flow", 60))])
app.include_router(flow_routes.dev_router)
app.include_router(
    voice_router,
    dependencies=[Depends(dev_routes._only_in_debug), Depends(limit_per_minute("voice", 20))],
)
app.include_router(live_router)
app.include_router(filler_router, dependencies=[Depends(limit_per_minute("fillers", 120))])
app.include_router(report_router)
# The web app lives in the frontend/ folder next to backend/ and is served at /app.
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/app", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")