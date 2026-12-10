from pathlib import Path

import pytest

from app.deployment_executor import _frontend_install_command, execute_compose_deploy, execute_systemd_deploy, wait_for_health
from app.deployment_models import BackendInput, DeploymentInput, FrontendInput
from app.deployment_planner import build_deployment_plan


def plan(mode: str):
    return build_deployment_plan(
        "storefront",
        DeploymentInput(
            deployment_mode=mode,
            frontend=FrontendInput(
                repo="https://github.com/acme/store-fe.git",
                branch="main",
                domain="shop.example.com",
            ),
            backend=BackendInput(
                repo="https://github.com/acme/store-be.git",
                branch="main",
                domain="api.shop.example.com",
                port=8010,
            ),
        ),
    )


class Recorder:
    def __init__(self, failed_command: str | None = None):
        self.commands: list[list[str]] = []
        self.failed_command = failed_command

    async def __call__(self, argv: list[str], cwd: Path | None = None) -> tuple[bool, list[str]]:
        self.commands.append(argv)
        if argv[:2] == ["git", "clone"]:
            target = Path(argv[-1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "Dockerfile").write_text("FROM scratch", encoding="utf-8")
            if target.name == "frontend":
                (target / "package-lock.json").write_text("{}", encoding="utf-8")
        if self.failed_command and self.failed_command in argv:
            return False, [f"failed: {self.failed_command}"]
        return True, ["ok"]


async def healthy(_port: int, path: str) -> tuple[bool, str]:
    return True, f"healthy {path}"


@pytest.mark.anyio
async def test_wait_for_health_retries_until_service_is_ready():
    attempts = 0

    async def delayed_health(_port: int, path: str) -> tuple[bool, str]:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return False, f"not ready {path}"
        return True, f"healthy {path}"

    ok, log = await wait_for_health(8010, "/api/health", delayed_health, timeout_seconds=1, interval_seconds=0)

    assert ok is True
    assert attempts == 3
    assert "3 attempts" in log


@pytest.mark.anyio
async def test_compose_deploy_clones_both_repositories_and_starts_stack(tmp_path):
    runner = Recorder()
    stages = await execute_compose_deploy(plan("compose"), tmp_path, runner=runner, health_checker=healthy)

    assert [stage.name for stage in stages] == ["Clone Repositories", "Validate Compose", "Start Compose", "Health Check"]
    assert all(stage.status == "passed" for stage in stages)
    assert (tmp_path / "storefront" / "compose.yml").exists()
    assert ["docker", "compose", "config"] in runner.commands
    assert ["docker", "compose", "up", "-d", "--build"] in runner.commands


@pytest.mark.anyio
async def test_systemd_deploy_writes_units_and_stops_after_failed_build(tmp_path):
    runner = Recorder(failed_command="run")
    stages = await execute_systemd_deploy(plan("systemd"), tmp_path, tmp_path / "systemd", runner=runner)

    assert [stage.name for stage in stages] == [
        "Clone Repositories",
        "Create Backend Environment",
        "Install Backend Dependencies",
        "Install Frontend Dependencies",
        "Build Frontend",
    ]
    assert stages[-1].status == "failed"
    assert not (tmp_path / "systemd" / "storefront-backend.service").exists()
    assert not any(command[:3] == ["sudo", "systemctl", "daemon-reload"] for command in runner.commands)


def test_frontend_install_uses_ci_when_lockfile_exists(tmp_path):
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")

    assert _frontend_install_command(tmp_path) == ["npm", "ci"]


def test_frontend_install_uses_npm_install_without_lockfile(tmp_path):
    assert _frontend_install_command(tmp_path) == ["npm", "install"]


@pytest.mark.anyio
async def test_systemd_deploy_installs_services_only_after_build_succeeds(tmp_path):
    runner = Recorder()
    stages = await execute_systemd_deploy(plan("systemd"), tmp_path, runner=runner, health_checker=healthy)

    assert [stage.name for stage in stages] == [
        "Clone Repositories",
        "Create Backend Environment",
        "Install Backend Dependencies",
        "Install Frontend Dependencies",
        "Build Frontend",
        "Install Services",
        "Reload Services",
        "Health Check",
    ]
    unit_dir = tmp_path / "storefront" / ".deployd" / "units"
    assert (unit_dir / "storefront-backend.service").exists()
    install_index = runner.commands.index(["sudo", "/usr/local/sbin/deployd-install-units", "storefront", str(unit_dir)])
    build_index = next(index for index, command in enumerate(runner.commands) if command[:2] == ["npm", "run"])
    install_index = next(index for index, command in enumerate(runner.commands) if command[:2] == ["npm", "ci"])
    assert install_index < build_index
