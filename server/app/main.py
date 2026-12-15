from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import Depends, FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from app.core.config import settings
from app.api.router import api_router
from app.db.session import init_db, close_db, get_session
from app.api.routes.files import get_file_service, stream_download
from app.services.cleanup_service import run_cleanup_job
import asyncio


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    cleanup_task = asyncio.create_task(periodic_cleanup())
    yield
    cleanup_task.cancel()
    try:
        await cleanup_task
    except asyncio.CancelledError:
        pass
    await close_db()


async def periodic_cleanup():
    while True:
        await asyncio.sleep(settings.CLEANUP_INTERVAL_SECONDS)
        await run_cleanup_job()


app = FastAPI(
    title="FileDrop API",
    description="Temporary file sharing API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    expose_headers=["Content-Disposition"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.exception_handler(HTTPException)
async def api_error(request, exc):
    detail = exc.detail
    body = detail if isinstance(detail, dict) and "error" in detail else {"detail": detail}
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)


@app.exception_handler(500)
async def internal_error_handler(request, exc):
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "INTERNAL_ERROR", "message": "An internal server error occurred"}},
    )

# Only browser routes serve the app. Unknown API paths must retain HTTP errors.
dist = Path(__file__).resolve().parents[2] / "dist"
if (dist / "index.html").is_file():
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    async def frontend():
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/f/{token}", include_in_schema=False)
    async def share(token: str, session=Depends(get_session), service=Depends(get_file_service)):
        # Existing share links should also download without a landing page.
        try:
            return await stream_download(token, "", session, service)
        except HTTPException as exc:
            if exc.status_code not in (401, 404, 410):
                raise
            return await frontend()

    @app.get("/favicon.svg", include_in_schema=False)
    async def favicon():
        return FileResponse(dist / "favicon.svg")
