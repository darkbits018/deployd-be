from datetime import date as dt_date

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.auth import get_current_user
from app.db import get_conn
from app.systemd_ctl import get_journald_logs_by_date, stream_journald

router = APIRouter(prefix="/api/logs", tags=["logs"], dependencies=[Depends(get_current_user)])


def _get_unit(project_id: str, service_id: str) -> str:
    with get_conn() as conn:
        svc = conn.execute(
            "SELECT unit FROM services WHERE id = ? AND project_id = ?",
            (service_id, project_id),
        ).fetchone()
        if not svc:
            raise HTTPException(status_code=404, detail="Service not found")
        return svc["unit"]


@router.get("/{project_id}/{service_id}")
def get_logs_by_date(
    project_id: str,
    service_id: str,
    date: str = Query(..., description="Calendar date in YYYY-MM-DD format"),
):
    try:
        dt_date.fromisoformat(date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid date format, expected YYYY-MM-DD") from exc

    unit = _get_unit(project_id, service_id)
    lines = get_journald_logs_by_date(unit, date)
    return {"date": date, "unit": unit, "lines": lines}


@router.get("/{project_id}/{service_id}/stream")
async def stream_service_logs(project_id: str, service_id: str):
    unit = _get_unit(project_id, service_id)

    async def event_generator():
        async for line in stream_journald(unit):
            yield f"data: {line}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")
