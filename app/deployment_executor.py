import asyncio
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from app.deployment_planner import DeploymentPlan, render_compose_file, render_systemd_units

CommandRunner = Callable[[list[str], Path | None], Awaitable[tuple[bool, list[str]]]]


@dataclass(frozen=True)
class DeploymentStage:
    name: str
    status: str
    logs: list[str]


async def run_command(argv: list[str], cwd: Path | None = None) -> tuple[bool, list[str]]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd) if cwd else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await proc.communicate()
    lines = output.decode("utf-8", errors="replace").splitlines() or ["(no output)"]
    return proc.returncode == 0, lines


def _project_root(root: Path, project_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", project_id):
        raise ValueError("invalid project id")
    root = root.resolve()
    project_root = (root / project_id).resolve()
    if project_root.parent != root:
        raise ValueError("project path escaped deployment root")
    project_root.mkdir(parents=True, exist_ok=True)
    return project_root


def _write_environment(plan: DeploymentPlan, project_root: Path) -> None:
    contents = "".join(f"{key}={value}\n" for key, value in sorted(plan.environment.items()))
    (project_root / ".env").write_text(contents, encoding="utf-8")


async def _clone(repo: str, branch: str, destination: Path, runner: CommandRunner) -> tuple[bool, list[str]]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if (destination / ".git").exists():
        return await runner(["git", "fetch", "origin", branch], destination)
    return await runner(["git", "clone", "--branch", branch, repo, str(destination)], destination.parent)


async def execute_compose_deploy(
    plan: DeploymentPlan,
    root: Path = Path("/opt/apps"),
    runner: CommandRunner = run_command,
) -> list[DeploymentStage]:
    project_root = _project_root(root, plan.project_id)
    _write_environment(plan, project_root)
    stages: list[DeploymentStage] = []

    clone_logs: list[str] = []
    for name, repo, branch in (
        ("frontend", plan.frontend.repo, plan.frontend.branch),
        ("backend", plan.backend.repo, plan.backend.branch),
    ):
        ok, logs = await _clone(repo, branch, project_root / name, runner)
        clone_logs.extend([f"{name}: {line}" for line in logs])
        if not ok:
            stages.append(DeploymentStage("Clone Repositories", "failed", clone_logs))
            return stages
    stages.append(DeploymentStage("Clone Repositories", "passed", clone_logs))

    compose_path = project_root / "compose.yml"
    compose_path.write_text(render_compose_file(plan), encoding="utf-8")
    ok, logs = await runner(["docker", "compose", "config"], project_root)
    stages.append(DeploymentStage("Validate Compose", "passed" if ok else "failed", logs))
    if not ok:
        return stages

    ok, logs = await runner(["docker", "compose", "up", "-d", "--build"], project_root)
    stages.append(DeploymentStage("Start Compose", "passed" if ok else "failed", logs))
    return stages


async def execute_systemd_deploy(
    plan: DeploymentPlan,
    root: Path = Path("/opt/apps"),
    systemd_dir: Path = Path("/etc/systemd/system"),
    runner: CommandRunner = run_command,
) -> list[DeploymentStage]:
    project_root = _project_root(root, plan.project_id)
    _write_environment(plan, project_root)
    stages: list[DeploymentStage] = []
    clone_logs: list[str] = []
    for name, repo, branch in (
        ("frontend", plan.frontend.repo, plan.frontend.branch),
        ("backend", plan.backend.repo, plan.backend.branch),
    ):
        ok, logs = await _clone(repo, branch, project_root / name, runner)
        clone_logs.extend([f"{name}: {line}" for line in logs])
        if not ok:
            stages.append(DeploymentStage("Clone Repositories", "failed", clone_logs))
            return stages
    stages.append(DeploymentStage("Clone Repositories", "passed", clone_logs))

    systemd_dir.mkdir(parents=True, exist_ok=True)
    for unit_name, content in render_systemd_units(plan).items():
        (systemd_dir / unit_name).write_text(content, encoding="utf-8")

    build_argv = shlex.split(plan.frontend.build_command)
    ok, logs = await runner(build_argv, project_root / "frontend")
    stages.append(DeploymentStage("Build Frontend", "passed" if ok else "failed", logs))
    if not ok:
        return stages

    ok, logs = await runner(["sudo", "systemctl", "daemon-reload"], project_root)
    if not ok:
        stages.append(DeploymentStage("Reload Services", "failed", logs))
        return stages
    ok, restart_logs = await runner(
        ["sudo", "systemctl", "enable", "--now", f"{plan.project_id}-backend.service", f"{plan.project_id}-frontend.service"],
        project_root,
    )
    stages.append(DeploymentStage("Reload Services", "passed" if ok else "failed", logs + restart_logs))
    return stages
