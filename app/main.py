from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.auth import router as auth_router
from app.config import settings
from app.db import init_db
from app.routers.logs import router as logs_router
from app.routers.projects import router as projects_router
from app.routers.webhooks import router as webhooks_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="deployd-be", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(logs_router)
app.include_router(webhooks_router)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "deployd-be"}
