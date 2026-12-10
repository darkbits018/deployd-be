import asyncio
import shutil
import subprocess
from typing import AsyncIterator

import psutil


def is_systemd_available() -> bool:
    return shutil.which("systemctl") is not None


def get_service_metrics(unit: str, fallback_status: str = "running") -> dict:
    if unit.startswith("compose:"):
        return {
            "status": fallback_status,
            "cpu": "0.0%",
            "ram": "container",
            "uptime": "managed by Docker Compose",
        }
    if not is_systemd_available():
        return {
            "status": fallback_status,
            "cpu": "1.2%" if fallback_status == "running" else "0.0%",
            "ram": "140 MB" if fallback_status == "running" else "0 MB",
            "uptime": "6d 14h" if fallback_status == "running" else "0m (down)",
        }

    res = subprocess.run(
        ["systemctl", "show", unit, "--property=ActiveState,MainPID,ActiveEnterTimestamp", "--value"],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = res.stdout.strip().splitlines()
    active_state = lines[0] if len(lines) > 0 else "unknown"
    main_pid = int(lines[1]) if len(lines) > 1 and lines[1].isdigit() else 0

    status = "running" if active_state == "active" else "failed"
    cpu_str = "0.0%"
    ram_str = "0 MB"
    if main_pid > 0:
        try:
            proc = psutil.Process(main_pid)
            cpu_str = f"{proc.cpu_percent(interval=0.05):.1f}%"
            ram_mb = proc.memory_info().rss / (1024 * 1024)
            ram_str = f"{ram_mb:.0f} MB"
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    return {
        "status": status,
        "cpu": cpu_str,
        "ram": ram_str,
        "uptime": active_state,
    }


def restart_systemd_unit(unit: str) -> tuple[bool, str]:
    if not is_systemd_available():
        return True, f"[dev] simulated restart of {unit}"

    res = subprocess.run(
        ["sudo", "/usr/local/sbin/deployd-systemctl", "restart", unit],
        capture_output=True,
        text=True,
        check=False,
    )
    ok = res.returncode == 0
    msg = res.stdout.strip() or res.stderr.strip() or f"restarted {unit}"
    return ok, msg


async def stream_journald(unit: str) -> AsyncIterator[str]:
    if shutil.which("journalctl") is None:
        # Local dev fallback when running on Windows/macOS
        sample = [
            f"INFO  [{unit}] Service ready (local dev stream)",
            f"INFO  [{unit}] GET /api/health 200 OK (3ms)",
        ]
        for line in sample:
            yield line
        while True:
            await asyncio.sleep(3.5)
            yield f"INFO  [{unit}] GET /api/health 200 OK (4ms)"

    proc = await asyncio.create_subprocess_exec(
        "journalctl",
        "-u",
        unit,
        "-f",
        "-n",
        "100",
        "-o",
        "short-iso",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            yield raw.decode("utf-8", errors="replace").rstrip()
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


def get_journald_logs_by_date(unit: str, date_str: str) -> list[str]:
    if shutil.which("journalctl") is None:
        return [
            f"{date_str}T09:12:04+0000  INFO   [{unit}] Service started",
            f"{date_str}T12:30:18+0000  INFO   [{unit}] GET /api/health 200 OK (3ms)",
            f"{date_str}T18:45:02+0000  INFO   [{unit}] Scheduled check completed",
        ]

    res = subprocess.run(
        [
            "journalctl",
            "-u",
            unit,
            "--since",
            f"{date_str} 00:00:00",
            "--until",
            f"{date_str} 23:59:59",
            "-o",
            "short-iso",
            "--no-pager",
            "-n",
            "2000",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in res.stdout.splitlines() if line.strip()]
    return lines
