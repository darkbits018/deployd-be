# Safe Project Deletion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a confirmed project deletion workflow that cleans deployed resources before deleting Deployd records.

**Architecture:** A backend cleanup service performs mode-specific resource shutdown and validated filesystem removal before a transactional SQLite delete. A privileged systemd helper is narrowly allowlisted; the frontend exposes a typed-name confirmation dialog and refreshes the project list after success.

**Tech Stack:** FastAPI, SQLite, Python subprocess runner, React, TypeScript, Vite.

**Spec:** `docs/superpowers/specs/2026-12-10-safe-project-deletion-design.md`

## Global Constraints

- Delete only resources belonging to the requested project.
- Never delete outside the configured deployment root.
- Keep database records when resource cleanup fails.
- Require explicit project-name confirmation in the UI.
- Do not modify GitHub repositories or Nginx Proxy Manager configuration.

## Review Focus

- Invalid or traversal project ids must be rejected before any command or filesystem operation.
- A systemd cleanup failure must preserve database records.
- Compose cleanup must run in the project directory before removal.
- A typed confirmation mismatch must not call the delete API.

### Task 1: Backend cleanup and API

**Files:**
- Create: `app/project_cleanup.py`
- Modify: `app/routers/projects.py`
- Modify: `ops/deployd-systemctl`
- Modify: `ops/deployd-deployer-sudoers.example`
- Test: `tests/test_project_cleanup.py`
- Test: `tests/test_api.py`

- [ ] Write failing tests for systemd cleanup, Compose cleanup, invalid ids, and API deletion protection.
- [ ] Run the focused tests and observe the expected failures.
- [ ] Implement validated cleanup and the authenticated DELETE endpoint.
- [ ] Run focused backend tests and the full backend suite.

### Task 2: Frontend confirmation UI

**Files:**
- Modify: `src/api.ts`
- Modify: `src/store.tsx`
- Modify: `src/pages/ProjectServicesPage.tsx`

- [ ] Add a delete API method and store action.
- [ ] Add a project-name confirmation dialog with a disabled Delete button until the name matches.
- [ ] Add error handling and navigate to `/projects` only after successful deletion.
- [ ] Run the frontend production build.

### Task 3: Final verification

- [ ] Review the diff for destructive-command scope.
- [ ] Run backend tests and frontend build again.
- [ ] Verify working-tree status and document deployment steps.
