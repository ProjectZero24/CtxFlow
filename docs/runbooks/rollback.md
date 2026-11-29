# Rollback runbook

Use this when a deploy, migration or bad import leaves ResearchOS in a broken state.

## State inventory

| State | Location | Backup method |
|---|---|---|
| Memory and project graph tables (`memory_*`, `run_events`, `project_graph_*`) | PostgreSQL | `scripts/backup_restore.py` |
| Project files (`meta.json`, `graph.json`, `activity/`, `uploads/`, datasets, artifacts) | `<data_dir>/projects/<id>/` | Filesystem snapshot or project export |
| Run records | `<data_dir>/runs/<run_id>.json` | Filesystem snapshot or project export |
| Secrets and configuration | `.env` (never committed) | Secret store; not in any archive |

## Before every deploy

1. `python scripts/backup_restore.py backup --output backups/pre-deploy.dump`
2. `python scripts/rehearse_restore.py --archive backups/pre-deploy.dump` (validates the archive; changes nothing)
3. Snapshot `<data_dir>` (copy or volume snapshot) while the API is stopped or idle.
4. Record the deployed git commit and the last applied file under `migrations/`.

## Rolling back

1. Stop the API so nothing writes during the restore.
2. Redeploy the previous git commit (or container image).
3. If the release ran a migration, restore the database:
   - Rehearse first against staging: `python scripts/rehearse_restore.py --archive backups/pre-deploy.dump --execute-restore --restore-dotenv .env.rehearsal`. The target must differ from the source database.
   - After staging checks pass: `python scripts/backup_restore.py restore --input backups/pre-deploy.dump`.
4. Restore the `<data_dir>` snapshot if project files were changed.
5. Start the API and check `/health`, project list, one project overview and one run.

## Restoring a single project

- Export: `GET /api/projects/{id}/export` returns a zip with a checksummed manifest, the project directory and its runs.
- Import: `POST /api/projects/import` with the zip. Import is restore-only: it refuses an existing project id or run id (409), rejects unsafe or tampered archives (400) and oversized archives (413).
- To replace a damaged project, move its directory aside first, then import.

## Retention

`python scripts/retention.py --run-events-days 90` prunes old run events. Do not run it between taking a backup and completing a rollback.
