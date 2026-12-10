import hashlib
import hmac
import json

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request

from app.config import settings
from app.db import get_conn
from app.deployer import execute_deploy

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


def verify_github_signature(payload: bytes, signature_header: str | None) -> bool:
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        settings.webhook_secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header)


@router.post("/github")
async def github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_hub_signature_256: str | None = Header(default=None),
):
    body = await request.body()
    if not verify_github_signature(body, x_hub_signature_256):
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature")

    payload = json.loads(body.decode("utf-8"))
    repo = payload.get("repository", {}).get("full_name")
    ref = payload.get("ref", "")
    branch = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else "main"
    commit_msg = (payload.get("head_commit") or {}).get("message", "github push")

    if not repo:
        return {"ignored": True, "reason": "missing repository"}

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.branch
            FROM services s
            JOIN projects p ON p.id = s.project_id
            WHERE p.repo = ? AND s.branch = ?
            """,
            (repo, branch),
        ).fetchall()

    triggered = []
    for row in rows:
        background_tasks.add_task(execute_deploy, row["id"], branch, commit_msg)
        triggered.append(row["id"])

    return {"triggered": triggered, "repo": repo, "branch": branch}
