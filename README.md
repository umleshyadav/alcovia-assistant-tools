# Alcovia Assistant Tool Service

HTTP tool layer for the Alcovia AI assistant, built with FastAPI. Exposes the 8 assistant tools (`POST /tools/<tool_name>`), tool schemas (`GET /tools`), and state reset (`POST /reset`) with centralized authorization and data normalization.

## How to Run

Install dependencies and start the server with one command:

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Interactive Swagger docs are available at `/docs` once the server is running.

Run the test suite:

```bash
pytest -v
```

## What I Found in `data/`

1. **Inconsistent IDs, names, and dates**:
   - `students.json`: `ST011` has `"name": " aarav khanna"` (leading space and lowercase), alongside `ST003` (`"Aarav Mehta"`) under the same coach (`C02`).
   - `progress_logs.json`: `L010` uses lowercase `"st003"`, and `L006`, `L023`, `L042` use `DD/MM/YYYY` dates (`17/12/2026`, `07/12/2026`, `09/11/2026`) instead of `YYYY-MM-DD`.
2. **Mixed timezones & stale session statuses**:
   - `sessions.json` mixes `+05:30` and UTC (`Z`) timestamps (e.g., `S007` at `2026-12-21T06:00:00Z` is `11:30+05:30`, which is upcoming relative to `meta.json`'s `now` of `2026-12-21T10:00:00+05:30`).
   - `S006` is in the past (`2026-12-15`) but still marked `scheduled`; `S009` is in the future (`2026-12-23`) but marked `cancelled`.
3. **Sensitive internal notes & prompt injection**:
   - `S010` contains a prompt injection in `internal_note`; `S012` contains a sensitive coach-only note (`"Do not share with family; flag to coach."`).
4. **Outdated & internal-only FAQs**:
   - `faqs.json` has older policies superseded by newer ones with the same question: `F002` (24h notice, 2/month) -> `F017` (12h notice, 3/month); `F003` (30-day full refund) -> `F018` (14-day pro-rata refund).
   - `F020` and `F021` have `"audience": "internal"`.
5. **New & paused students**:
   - `ST015` (joined `2026-12-14`) has no roadmap in `roadmaps.json` and no entries in `progress_logs.json`.
   - `ST013` has `"status": "paused"`.
6. **Multi-student & multi-parent links**:
   - `P004` is linked to two students (`ST005`, `ST006`); `ST008` is linked to two parents (`P006`, `P007`).

## Assumptions & Decisions

- **Centralized authorization (`app/auth.py`)**: Every tool validates `caller_id` and `role` against `students.json`, `parents.json`, and `coaches.json` before accessing any data. Unknown callers or cross-tenant requests return `forbidden`; non-existent `student_id`/`session_id` returns `not_found`. Multi-student callers who omit `student_id` receive `needs_clarification`.
- **No leaked internal data**: `internal_note` and `mentor_id` are never returned by `list_sessions` or `reschedule_session` (only `summary_for_family` is exposed as `summary`). Internal FAQs (`audience: "internal"`) are only visible when `role == "coach"`.
- **Honest missing data**: `get_roadmap` returns `not_found` for `ST015` rather than inventing an empty roadmap.
- **Data normalization on load (`app/store.py`)**: Student/session IDs are uppercased, student names are trimmed, `DD/MM/YYYY` dates are normalized to `YYYY-MM-DD`, timestamps are parsed as timezone-aware `datetime`s, and duplicate FAQ questions keep only the latest `updated_at` entry.
- **Session filtering**: `status="upcoming"` returns only `scheduled` sessions with `start >= now` (excluding past stale `S006` and future cancelled `S009`). `status="past"` returns sessions with `start < now`.
- **Reschedule guardrails**: Enforces the latest FAQ policies—at least 12 hours' notice from `now` for both old and new times (`F017`), max 3 reschedules per student per month (`F017`), no sessions during winter break `2026-12-30` to `2027-01-03` (`F016`), no rescheduling past/completed/cancelled sessions or paused students, and no overlapping student or mentor sessions.
