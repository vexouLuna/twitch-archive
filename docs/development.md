# Development

[← README](../README.md)

```
packages/common/archive_common/   settings, DB models, Twitch Helix/GQL clients, http helper
services/api/archive_api/         FastAPI app, Feathers query parser, serializers, comments port
services/worker/archive_worker/   monitor, job runner, steps/, hls, ffmpeg, youtube, admin API
migrations/                       Alembic (0000 legacy baseline, 0001 jobs/app_state/log indexes, 0002 jobs.not_before, 0003 manual step control, … 0007 VOD merges and splits, 0008 bot chat, 0009 admin sessions, 0010 hidden VODs, 0011 runtime settings, 0012 vex-platform jobs schema + audit_log, 0013 job_runs ids, 0014 admin_audit copied into audit_log, 0015 job_runs.scope, 0016 synthetic VODs, 0017 job_runs.parent_id, 0018 site tags, 0019 censor ranges, 0020 tag types, 0021 cut reason, 0022 the tag model of ADR 0005, 0023 media leases, 0026 bot_logs FK)
tests/api_contract/               recorded API responses (golden.json) + replay tests
tests/worker/                     HLS parsing, planning, capture (respx), ffmpeg, DB-backed steps/runner
deploy/                           roles.sql, which compose's roles step runs
secrets.example/                  the secrets files compose mounts
Dockerfile                        both images, as targets: --target api, --target worker
docs/                             the manual (README links each page)
docs/adr/                         architecture decisions
```

```bash
uv run pytest                     # all tests; DB tests skip without Postgres, ffmpeg tests skip without ffmpeg
uv run pytest tests/worker -q
uv run ruff check && uv run ruff format --check && uv run mypy   # what CI's lint job runs
```

mypy runs in strict mode. The code written before it was turned on still has inline
`# type: ignore[...]` comments for each error it found then; remove one when you touch that code.

The DB-backed tests use `ARCHIVE_DATABASE_URL`. The default is the `compose.dev.yaml` database. They expect `alembic upgrade head` to have been run, and no other queued jobs in that database. An empty, migrated database is enough for all of them except `tests/api_contract`, which replays responses captured from the live data and skips unless a matching dump is restored; CI runs them that way (`ci.yml`).

**Re-capturing the golden API responses**, when a response changes on purpose, the sites use new queries, or the dump they came from is lost (they only replay against that dump: the live data moves on). Restore a dump as in [Quick start (local development)](../README.md#quick-start-local-development), keep it with the date in its name (`backups/` is ignored by git), then record from the API running on it:

```bash
uv run archive-api
uv run python tests/api_contract/capture_golden.py http://127.0.0.1:3030
```

Read the diff before committing: a field that is gone or changed its type breaks the sites. The current file is from `backups/api-contract-2026-12-30.dump`, which holds no sessions, settings, jobs or audit rows.

**Conventions:**
- The runner saves `ctx.payload` after each step returns, so a finished step is never re-run. A step interrupted part-way is re-run, so long steps save their own progress in `ctx.payload` with `ctx.save()` and skip work already done.
- Every ffmpeg output is written to `*.part` and renamed on success.
- Pure logic lives in `planning.py` and `hls.py`, so it can be tested without I/O.
