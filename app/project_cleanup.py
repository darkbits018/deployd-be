import re
import shutil
from pathlib import Path
from typing import Awaitable, Callable

from app.deployment_executor import run_command

CommandRunner = Callable[[list[str], Path | None], Awaitable[tuple[bool, list[str]]]]


class ProjectCleanupError(RuntimeError):
    pass


def _project_root(root: Path, project_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", project_id):
        raise ValueError("invalid project id")
    resolved_root = root.resolve()
    project_root = (resolved_root / project_id).resolve()
    if project_root.parent != resolved_root:
        raise ValueError("project path escaped deployment root")
    return project_root


async def cleanup_project(
    project_id: str,
    deployment_mode: str,
    root: Path,
    runner: CommandRunner = run_command,
) -> None:
    project_root = _project_root(root, project_id)

    if deployment_mode == "systemd":
        ok, logs = await runner(
            ["sudo", "/usr/local/sbin/deployd-delete-project", project_id],
            project_root,
        )
        if not ok:
            raise ProjectCleanupError("systemd cleanup failed: " + " | ".join(logs))
    elif deployment_mode == "compose":
        if (project_root / "compose.yml").is_file():
            ok, logs = await runner(
                ["docker", "compose", "down", "--remove-orphans"],
                project_root,
            )
            if not ok:
                raise ProjectCleanupError("compose cleanup failed: " + " | ".join(logs))
    else:
        raise ProjectCleanupError("legacy projects must be cleaned up manually before deletion")

    if project_root.exists():
        shutil.rmtree(project_root)
