# Safe Project Deletion

## Intent

Give Deployd users a confirmed way to remove a project and its deployed
resources without leaving systemd services, Compose containers, files, or
database history behind.

## Design

The backend exposes an authenticated `DELETE /api/projects/{project_id}`
operation. It validates the project id, stops only resources belonging to that
project, removes the project deployment directory under `DEPLOY_ROOT`, and
deletes the project graph from SQLite. Database records are retained if
resource cleanup fails, so the user can retry instead of losing the inventory.

Systemd cleanup uses a privileged, allowlisted helper that accepts only a valid
project id and removes only that project's generated units. Compose cleanup
runs `docker compose down --remove-orphans` in that project's directory. Nginx
Proxy Manager configuration is not changed because Deployd does not own its API
integration yet.

The frontend requires typing the project name before enabling the destructive
action, displays the cleanup result, and returns to the project list only after
the backend confirms deletion.

## Non-goals

- Deleting repositories from GitHub.
- Deleting Nginx Proxy Manager entries.
- Deleting arbitrary paths outside the configured deployment root.
