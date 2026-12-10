# Deployd deployment modes

Deployd supports Compose and native systemd deployments for projects with separate frontend and backend repositories.

Compose mode clones both repositories into `/opt/apps/<project>`, writes `compose.yml`, validates it, and runs `docker compose up -d --build`. The generated stack expects an external Docker network named `npm_proxy`, shared with Nginx Proxy Manager. Configure NPM to route the frontend domain to `frontend:80` and the backend domain to `backend:<port>`.

Systemd mode clones both repositories, runs the configured frontend build command, writes backend and frontend units, reloads systemd, and enables both services. The frontend serves its build output on `127.0.0.1:8080`; the backend uses the configured port. Configure NPM to route to those loopback targets.

Review `ops/deployd-deployer-sudoers.example` before granting permissions. Deployd must run as a dedicated deployment user with access only to `/opt/apps`, approved systemd operations, Docker Compose operations, and relevant logs. Never expose arbitrary shell commands through the UI.

For safe project deletion, install the cleanup helper alongside the other Deployd helpers:

```bash
sudo install -m 0755 ops/deployd-delete-project /usr/local/sbin/deployd-delete-project
```

The Delete Project action stops the project's managed services or Compose stack, removes its deployment directory, and then deletes Deployd records. It does not delete GitHub repositories or Nginx Proxy Manager entries.

Environment variables entered in the New Project form are written to the project `.env` file during deployment and are excluded from generated previews and build logs.
