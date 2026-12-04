import json

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from app.auth import get_current_user
from app.db import get_conn
from app.deployer import execute_deploy
from app.systemd_ctl import get_service_metrics, restart_systemd_unit

router = APIRouter(prefix="/api/projects", tags=["projects"], dependencies=[Depends(get_current_user)])


class DeployRequest(BaseModel):
    branch: str = "main"


@router.get("")
def list_projects():
    with get_conn() as conn:
        projects = conn.execute("SELECT * FROM projects").fetchall()
        result = []
        for p in projects:
            svcs = conn.execute("SELECT * FROM services WHERE project_id = ?", (p["id"],)).fetchall()
            result.append(
                {
                    "id": p["id"],
                    "name": p["name"],
                    "domain": p["domain"],
                    "repo": p["repo"],
                    "db": p["db_name"],
                    "services": [
                        {
                            "id": s["id"],
                            "name": s["name"],
                            "kind": s["kind"],
                            "port": s["port"],
                            "unit": s["unit"],
                            "status": get_service_metrics(s["unit"], s["status"])["status"],
                        }
                        for s in svcs
                    ],
                }
            )
        return result


@router.get("/{project_id}/services/{service_id}")
def get_service_overview(project_id: str, service_id: str):
    with get_conn() as conn:
        proj = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        svc = conn.execute(
            "SELECT * FROM services WHERE id = ? AND project_id = ?",
            (service_id, project_id),
        ).fetchone()
        if not proj or not svc:
            raise HTTPException(status_code=404, detail="Service not found")

        runs = conn.execute(
            "SELECT * FROM build_runs WHERE service_id = ? ORDER BY id DESC LIMIT 20",
            (service_id,),
        ).fetchall()

        metrics = get_service_metrics(svc["unit"], svc["status"])
        passed = sum(1 for r in runs if r["status"] == "passed")
        success_rate = f"{round((passed / len(runs)) * 100)}%" if runs else "100%"

        return {
            "project": dict(proj),
            "service": {
                **dict(svc),
                **metrics,
                "successRate": success_rate,
                "runs": [
                    {
                        "id": r["id"],
                        "status": r["status"],
                        "branch": r["branch"],
                        "msg": r["commit_msg"],
                        "dur": r["duration"],
                        "ago": r["created_at"],
                    }
                    for r in runs
                ],
            },
        }


@router.get("/{project_id}/services/{service_id}/builds/{run_id}")
def get_build_detail(project_id: str, service_id: str, run_id: int):
    with get_conn() as conn:
        run = conn.execute(
            "SELECT * FROM build_runs WHERE id = ? AND service_id = ?",
            (run_id, service_id),
        ).fetchone()
        if not run:
            raise HTTPException(status_code=404, detail="Build not found")

        stages = conn.execute(
            "SELECT * FROM build_stages WHERE run_id = ? ORDER BY position ASC",
            (run_id,),
        ).fetchall()

        return {
            "id": run["id"],
            "status": run["status"],
            "branch": run["branch"],
            "msg": run["commit_msg"],
            "dur": run["duration"],
            "ago": run["created_at"],
            "stages": [
                {
                    "name": st["name"],
                    "status": st["status"],
                    "dur": st["duration"],
                    "logs": json.loads(st["logs_json"]),
                }
                for st in stages
            ],
        }


@router.post("/{project_id}/services/{service_id}/restart")
def restart_service(project_id: str, service_id: str):
    with get_conn() as conn:
        svc = conn.execute(
            "SELECT * FROM services WHERE id = ? AND project_id = ?",
            (service_id, project_id),
        ).fetchone()
        if not svc:
            raise HTTPException(status_code=404, detail="Service not found")

        ok, msg = restart_systemd_unit(svc["unit"])
        conn.execute(
            "UPDATE services SET status = ? WHERE id = ?",
            ("running" if ok else "failed", service_id),
        )
        return {"ok": ok, "message": msg}


@router.post("/{project_id}/services/{service_id}/deploy")
async def trigger_deploy(
    project_id: str,
    service_id: str,
    body: DeployRequest,
    background_tasks: BackgroundTasks,
):
    with get_conn() as conn:
        svc = conn.execute(
            "SELECT * FROM services WHERE id = ? AND project_id = ?",
            (service_id, project_id),
        ).fetchone()
        if not svc:
            raise HTTPException(status_code=404, detail="Service not found")

    background_tasks.add_task(execute_deploy, service_id, body.branch, f"manual deploy ({body.branch})")
    return {"queued": True, "service_id": service_id, "branch": body.branch}
