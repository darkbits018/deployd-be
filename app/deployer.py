import asyncio
import json
import time

import httpx

from app.db import get_conn
from app.systemd_ctl import is_systemd_available, restart_systemd_unit


async def _run_shell(cmd: list[str], cwd: str) -> tuple[bool, list[str]]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    lines = out.decode("utf-8", errors="replace").splitlines() or ["(no output)"]
    return proc.returncode == 0, lines


async def execute_deploy(service_id: str, branch: str, commit_msg: str = "manual deploy") -> int:
    with get_conn() as conn:
        svc = conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
        if not svc:
            raise ValueError(f"Service {service_id} not found")

        cur = conn.execute(
            "INSERT INTO build_runs (service_id, status, branch, commit_msg, duration, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (service_id, "deploying", branch, commit_msg, "...", "just now"),
        )
        run_id = int(cur.lastrowid)
        conn.execute("UPDATE services SET status = 'deploying' WHERE id = ?", (service_id,))

    started = time.monotonic()
    stage_defs = ["Pull Code", "Install Deps", "Restart Service", "Health Check"]
    final_status = "passed"

    for idx, stage_name in enumerate(stage_defs):
        t0 = time.monotonic()
        ok = True
        logs: list[str] = []

        if not is_systemd_available():
            await asyncio.sleep(0.3)
            logs = [f"[dev] {stage_name} on {service_id} ({branch}) -> ok"]
        elif stage_name == "Pull Code":
            ok, logs = await _run_shell(["git", "pull", "origin", branch], svc["app_dir"])
        elif stage_name == "Install Deps":
            if svc["kind"] == "FastAPI":
                ok, logs = await _run_shell(
                    [f"{svc['app_dir']}/.venv/bin/pip", "install", "-r", "requirements.txt"],
                    svc["app_dir"],
                )
            else:
                logs = ["Static/non-Python service — skipped"]
        elif stage_name == "Restart Service":
            ok, msg = restart_systemd_unit(svc["unit"])
            logs = [msg]
        elif stage_name == "Health Check":
            if svc["port"]:
                try:
                    async with httpx.AsyncClient(timeout=5) as client:
                        res = await client.get(f"http://127.0.0.1:{svc['port']}/api/health")
                        ok = res.status_code < 500
                        logs = [f"GET http://127.0.0.1:{svc['port']}/api/health -> {res.status_code}"]
                except Exception as exc:
                    ok = False
                    logs = [f"Health check failed: {exc}"]
            else:
                logs = ["No HTTP port configured — skipped"]

        dur = f"{max(1, int(time.monotonic() - t0))}s"
        stage_status = "passed" if ok else "failed"

        with get_conn() as conn:
            conn.execute(
                "INSERT INTO build_stages (run_id, position, name, status, duration, logs_json) VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, idx, stage_name, stage_status, dur, json.dumps(logs)),
            )

        if not ok:
            final_status = "failed"
            break

    total_dur = f"{max(1, int(time.monotonic() - started))}s"
    svc_status = "running" if final_status == "passed" else "failed"

    with get_conn() as conn:
        conn.execute(
            "UPDATE build_runs SET status = ?, duration = ? WHERE id = ?",
            (final_status, total_dur, run_id),
        )
        conn.execute("UPDATE services SET status = ? WHERE id = ?", (svc_status, service_id))

    return run_id
