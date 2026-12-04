from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.auth import get_current_user
from app.db import get_conn
from app.systemd_ctl import stream_journald

router = APIRouter(prefix="/api/logs", tags=["logs"], dependencies=[Depends(get_current_user)])


@router.get("/{project_id}/{service_id}/stream")
async def stream_service_logs(project_id: str, service_id: str):
    with get_conn() as conn:
        svc = conn.execute(
            "SELECT unit FROM services WHERE id = ? AND project_id = ?",
            (service_id, project_id),
        ).fetchone()
        if not svc:
            raise HTTPException(status_code=404, detail="Service not found")

    unit = svc["unit"]

    async def event_generator():
        async for line in stream_journald(unit):
            yield f"data: {line}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")
