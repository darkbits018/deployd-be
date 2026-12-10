from pathlib import Path

import pytest

from app.project_cleanup import ProjectCleanupError, cleanup_project


class Recorder:
    def __init__(self, result: bool = True):
        self.commands: list[tuple[list[str], Path | None]] = []
        self.result = result

    async def __call__(self, argv: list[str], cwd: Path | None = None) -> tuple[bool, list[str]]:
        self.commands.append((argv, cwd))
        return self.result, ["cleanup result"]


@pytest.mark.anyio
async def test_systemd_cleanup_stops_project_units_before_removing_directory(tmp_path):
    project_root = tmp_path / "tracrag"
    project_root.mkdir()
    (project_root / "backend").mkdir()
    runner = Recorder()

    await cleanup_project("tracrag", "systemd", tmp_path, runner=runner)

    assert runner.commands == [
        (["sudo", "/usr/local/sbin/deployd-delete-project", "tracrag"], project_root)
    ]
    assert not project_root.exists()


@pytest.mark.anyio
async def test_compose_cleanup_brings_stack_down_before_removing_directory(tmp_path):
    project_root = tmp_path / "tracrag"
    project_root.mkdir()
    (project_root / "compose.yml").write_text("services: {}", encoding="utf-8")
    runner = Recorder()

    await cleanup_project("tracrag", "compose", tmp_path, runner=runner)

    assert runner.commands == [
        (["docker", "compose", "down", "--remove-orphans"], project_root)
    ]
    assert not project_root.exists()


@pytest.mark.anyio
async def test_cleanup_rejects_path_traversal_without_running_commands(tmp_path):
    runner = Recorder()

    with pytest.raises(ValueError, match="invalid project id"):
        await cleanup_project("../tracrag", "systemd", tmp_path, runner=runner)

    assert runner.commands == []


@pytest.mark.anyio
async def test_cleanup_failure_preserves_project_directory(tmp_path):
    project_root = tmp_path / "tracrag"
    project_root.mkdir()
    runner = Recorder(result=False)

    with pytest.raises(ProjectCleanupError, match="cleanup result"):
        await cleanup_project("tracrag", "systemd", tmp_path, runner=runner)

    assert project_root.exists()
