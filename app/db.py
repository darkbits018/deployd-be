import json
import sqlite3
from contextlib import contextmanager
from typing import Iterator

from app.config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    domain TEXT NOT NULL,
    repo TEXT NOT NULL,
    db_name TEXT NOT NULL DEFAULT 'None'
    ,deployment_mode TEXT NOT NULL DEFAULT 'systemd'
    ,frontend_repo TEXT
    ,frontend_branch TEXT
    ,frontend_domain TEXT
    ,frontend_port INTEGER
    ,frontend_build_command TEXT
    ,frontend_output_dir TEXT
    ,backend_repo TEXT
    ,backend_branch TEXT
    ,backend_domain TEXT
    ,backend_port INTEGER
    ,backend_health_path TEXT
    ,environment_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS services (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    port INTEGER,
    unit TEXT NOT NULL,
    app_dir TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT 'main',
    status TEXT NOT NULL DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS build_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_id TEXT NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    branch TEXT NOT NULL,
    commit_msg TEXT NOT NULL,
    duration TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS build_stages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES build_runs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    duration TEXT NOT NULL,
    logs_json TEXT NOT NULL
);
"""


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(settings.database_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
        migrations = {
            "deployment_mode": "ALTER TABLE projects ADD COLUMN deployment_mode TEXT NOT NULL DEFAULT 'systemd'",
            "frontend_repo": "ALTER TABLE projects ADD COLUMN frontend_repo TEXT",
            "frontend_branch": "ALTER TABLE projects ADD COLUMN frontend_branch TEXT",
            "frontend_domain": "ALTER TABLE projects ADD COLUMN frontend_domain TEXT",
            "frontend_port": "ALTER TABLE projects ADD COLUMN frontend_port INTEGER",
            "frontend_build_command": "ALTER TABLE projects ADD COLUMN frontend_build_command TEXT",
            "frontend_output_dir": "ALTER TABLE projects ADD COLUMN frontend_output_dir TEXT",
            "backend_repo": "ALTER TABLE projects ADD COLUMN backend_repo TEXT",
            "backend_branch": "ALTER TABLE projects ADD COLUMN backend_branch TEXT",
            "backend_domain": "ALTER TABLE projects ADD COLUMN backend_domain TEXT",
            "backend_port": "ALTER TABLE projects ADD COLUMN backend_port INTEGER",
            "backend_health_path": "ALTER TABLE projects ADD COLUMN backend_health_path TEXT",
            "environment_json": "ALTER TABLE projects ADD COLUMN environment_json TEXT NOT NULL DEFAULT '{}'",
        }
        for name, statement in migrations.items():
            if name not in columns:
                conn.execute(statement)
        count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        if count == 0:
            _seed_demo_data(conn)


def _seed_demo_data(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO projects (id, name, domain, repo, db_name) VALUES (?, ?, ?, ?, ?)",
        ("billing-app", "billing-app", "billing.yourdomain.com", "darkbits018/billing-app", "billing_db"),
    )
    conn.execute(
        "INSERT INTO projects (id, name, domain, repo, db_name) VALUES (?, ?, ?, ?, ?)",
        ("ai-notes", "ai-notes", "notes.yourdomain.com", "darkbits018/ai-notes", "notes_db"),
    )

    services = [
        ("billing-api", "billing-app", "api (FastAPI)", "FastAPI", 8001, "billing-api.service", "/opt/apps/billing-api", "main", "running"),
        ("billing-worker", "billing-app", "worker (Celery)", "Worker", None, "billing-worker.service", "/opt/apps/billing-api", "main", "running"),
        ("billing-redis", "billing-app", "redis", "Redis", 6379, "redis.service", "/etc/redis", "main", "running"),
        ("notes-backend", "ai-notes", "backend (FastAPI)", "FastAPI", 8002, "notes-backend.service", "/opt/apps/notes-backend", "develop", "failed"),
        ("notes-ui", "ai-notes", "ui (React)", "React", None, "nginx.service", "/var/www/ai-notes", "main", "running"),
    ]
    conn.executemany(
        "INSERT INTO services (id, project_id, name, kind, port, unit, app_dir, branch, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        services,
    )

    cur = conn.execute(
        "INSERT INTO build_runs (service_id, status, branch, commit_msg, duration, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("billing-api", "passed", "main", "fix: invoice pdf rounding", "49s", "12m ago"),
    )
    run_id = cur.lastrowid
    stages = [
        (run_id, 0, "Pull Code", "passed", "3s", json.dumps(["git fetch origin main", "HEAD is now at 8f3a1c2"])),
        (run_id, 1, "Install Deps", "passed", "28s", json.dumps([".venv/bin/pip install -r requirements.txt", "42 packages ok"])),
        (run_id, 2, "Restart Service", "passed", "10s", json.dumps(["sudo systemctl restart billing-api.service", "Active: active (running)"])),
        (run_id, 3, "Health Check", "passed", "8s", json.dumps(["GET http://127.0.0.1:8001/api/health -> 200 OK"])),
    ]
    conn.executemany(
        "INSERT INTO build_stages (run_id, position, name, status, duration, logs_json) VALUES (?, ?, ?, ?, ?, ?)",
        stages,
    )
