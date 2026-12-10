import asyncio
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from app.deployment_planner import DeploymentPlan, render_compose_file, render_systemd_units

CommandRunner = Callable[[list[str], Path | None], Awaitable[tuple[bool, list[str]]]]
HealthChecker = Callable[[int, str], Awaitable[tuple[bool, str]]]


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


def _frontend_install_command(frontend_root: Path) -> list[str]:
    return ["npm", "ci"] if (frontend_root / "package-lock.json").is_file() else ["npm", "install"]


async def _clone(repo: str, branch: str, destination: Path, runner: CommandRunner) -> tuple[bool, list[str]]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if (destination / ".git").exists():
        ok, logs = await runner(["git", "fetch", "origin", branch], destination)
        if not ok:
            return ok, logs
        ok, checkout_logs = await runner(["git", "checkout", "-B", branch, f"origin/{branch}"], destination)
        if not ok:
            return ok, logs + checkout_logs
        ok, reset_logs = await runner(["git", "reset", "--hard", f"origin/{branch}"], destination)
        return ok, logs + checkout_logs + reset_logs
    return await runner(["git", "clone", "--branch", branch, repo, str(destination)], destination.parent)


async def check_health(port: int, path: str) -> tuple[bool, str]:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(f"http://127.0.0.1:{port}{path}")
        return response.status_code < 400, f"GET http://127.0.0.1:{port}{path} -> {response.status_code}"
    except Exception as exc:
        return False, f"health check failed on port {port}: {exc}"


async def wait_for_health(
    port: int,
    path: str,
    health_checker: HealthChecker = check_health,
    timeout_seconds: int = 30,
    interval_seconds: int = 1,
) -> tuple[bool, str]:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    attempts = 0
    last_log = "health check did not run"
    while True:
        attempts += 1
        ok, last_log = await health_checker(port, path)
        if ok:
            return True, f"{last_log} (ready after {attempts} attempts)"
        if asyncio.get_running_loop().time() >= deadline:
            return False, f"{last_log} (timed out after {attempts} attempts)"
        await asyncio.sleep(min(interval_seconds, max(0, deadline - asyncio.get_running_loop().time())))


async def _check_project_health(plan: DeploymentPlan, health_checker: HealthChecker) -> tuple[bool, list[str]]:
    (frontend_ok, frontend_log), (backend_ok, backend_log) = await asyncio.gather(
        wait_for_health(plan.frontend.port, "/", health_checker),
        wait_for_health(plan.backend.port, plan.backend.health_path, health_checker),
    )
    return frontend_ok and backend_ok, [frontend_log, backend_log]


async def execute_compose_deploy(
    plan: DeploymentPlan,
    root: Path = Path("/opt/apps"),
    runner: CommandRunner = run_command,
    health_checker: HealthChecker = check_health,
) -> list[DeploymentStage]:
    project_root = _project_root(root, plan.project_id)
    _write_environment(plan, project_root)
    stages: list[DeploymentStage] = []
    clone_logs: list[str] = []
    for name, repo, branch in (("frontend", plan.frontend.repo, plan.frontend.branch), ("backend", plan.backend.repo, plan.backend.branch)):
        ok, logs = await _clone(repo, branch, project_root / name, runner)
        clone_logs.extend([f"{name}: {line}" for line in logs])
        if not ok:
            stages.append(DeploymentStage("Clone Repositories", "failed", clone_logs))
            return stages
        if not (project_root / name / "Dockerfile").is_file():
            stages.append(DeploymentStage("Clone Repositories", "failed", clone_logs + [f"{name}: Dockerfile is required for Compose mode"]))
            return stages
    stages.append(DeploymentStage("Clone Repositories", "passed", clone_logs))

    (project_root / "compose.yml").write_text(render_compose_file(plan), encoding="utf-8")
    ok, logs = await runner(["docker", "compose", "config"], project_root)
    stages.append(DeploymentStage("Validate Compose", "passed" if ok else "failed", logs))
    if not ok:
        return stages
    ok, logs = await runner(["docker", "compose", "up", "-d", "--build"], project_root)
    stages.append(DeploymentStage("Start Compose", "passed" if ok else "failed", logs))
    if not ok:
        return stages
    health_ok, health_logs = await _check_project_health(plan, health_checker)
    stages.append(DeploymentStage("Health Check", "passed" if health_ok else "failed", health_logs))
    return stages


async def execute_systemd_deploy(
    plan: DeploymentPlan,
    root: Path = Path("/opt/apps"),
    systemd_dir: Path | None = None,
    runner: CommandRunner = run_command,
    health_checker: HealthChecker = check_health,
) -> list[DeploymentStage]:
    project_root = _project_root(root, plan.project_id)
    _write_environment(plan, project_root)
    stages: list[DeploymentStage] = []
    clone_logs: list[str] = []
    for name, repo, branch in (("frontend", plan.frontend.repo, plan.frontend.branch), ("backend", plan.backend.repo, plan.backend.branch)):
        ok, logs = await _clone(repo, branch, project_root / name, runner)
        clone_logs.extend([f"{name}: {line}" for line in logs])
        if not ok:
            stages.append(DeploymentStage("Clone Repositories", "failed", clone_logs))
            return stages
    stages.append(DeploymentStage("Clone Repositories", "passed", clone_logs))

    ok, logs = await runner(["python3.12", "-m", "venv", ".venv"], project_root / "backend")
    stages.append(DeploymentStage("Create Backend Environment", "passed" if ok else "failed", logs))
    if not ok:
        return stages
    ok, logs = await runner([".venv/bin/pip", "install", "-r", "requirements.txt"], project_root / "backend")
    stages.append(DeploymentStage("Install Backend Dependencies", "passed" if ok else "failed", logs))
    if not ok:
        return stages

    frontend_root = project_root / "frontend"
    ok, logs = await runner(_frontend_install_command(frontend_root), frontend_root)
    stages.append(DeploymentStage("Install Frontend Dependencies", "passed" if ok else "failed", logs))
    if not ok:
        return stages

    ok, logs = await runner(shlex.split(plan.frontend.build_command), frontend_root)
    stages.append(DeploymentStage("Build Frontend", "passed" if ok else "failed", logs))
    if not ok:
        return stages

    unit_dir = systemd_dir or (project_root / ".deployd" / "units")
    unit_dir.mkdir(parents=True, exist_ok=True)
    for unit_name, content in render_systemd_units(plan).items():
        (unit_dir / unit_name).write_text(content, encoding="utf-8")
    if systemd_dir is None:
        ok, logs = await runner(["sudo", "/usr/local/sbin/deployd-install-units", plan.project_id, str(unit_dir)], project_root)
        stages.append(DeploymentStage("Install Services", "passed" if ok else "failed", logs))
        if not ok:
            return stages

    ok, logs = await runner(["sudo", "systemctl", "daemon-reload"], project_root)
    if not ok:
        stages.append(DeploymentStage("Reload Services", "failed", logs))
        return stages
    ok, restart_logs = await runner(["sudo", "systemctl", "enable", "--now", f"{plan.project_id}-backend.service", f"{plan.project_id}-frontend.service"], project_root)
    stages.append(DeploymentStage("Reload Services", "passed" if ok else "failed", logs + restart_logs))
    if not ok:
        return stages
    health_ok, health_logs = await _check_project_health(plan, health_checker)
    stages.append(DeploymentStage("Health Check", "passed" if health_ok else "failed", health_logs))
    return stages
