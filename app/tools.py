from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Callable

from app.auth import (
    ToolError,
    allowed_student_ids,
    authenticate_caller,
    authorize_student,
    can_view_internal_faqs,
)
from app.store import IST, DataStore, normalize_date, parse_iso_datetime

WINTER_BREAK_START = date(2026, 12, 30)
WINTER_BREAK_END = date(2027, 1, 3)
MAX_RESCHEDULES_PER_MONTH = 3
MIN_NOTICE_HOURS = 12

STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does",
    "for", "from", "how", "i", "in", "is", "it", "my", "of", "on", "or",
    "the", "there", "to", "was", "what", "when", "where", "which", "who",
    "will", "with", "you", "your",
}


def _format_student(student: dict[str, Any]) -> dict[str, Any]:
    return {
        "student_id": student["student_id"],
        "name": student["name"],
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def _format_session(session: dict[str, Any]) -> dict[str, Any]:
    # Never expose internal_note or mentor_id to callers; summary is family-safe only.
    summary = session.get("summary_for_family") or None
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start"],
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": summary,
    }


def _require_non_empty_str(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolError("invalid_request", f"{key} must be a non-empty string.")
    return val.strip()


def list_students(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    allowed = allowed_student_ids(store, caller_id, role)
    name_filter = args.get("name")
    if name_filter is not None:
        if not isinstance(name_filter, str):
            raise ToolError("invalid_request", "name must be a string.")
        needle = " ".join(name_filter.strip().lower().split())
    else:
        needle = ""

    results = []
    for sid in allowed:
        student = store.students.get(sid)
        if student is None:
            continue
        if needle and needle not in " ".join(student["name"].lower().split()):
            continue
        results.append(_format_student(student))

    return {"students": results}


def get_roadmap(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student = authorize_student(store, caller_id, role, args.get("student_id"))
    roadmap = store.roadmaps.get(student["student_id"])
    if roadmap is None:
        raise ToolError("not_found", f"No roadmap found for student {student['student_id']}.")
    return {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": roadmap["goals"],
    }


def list_sessions(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student = authorize_student(store, caller_id, role, args.get("student_id"))
    status_filter = args.get("status")
    if status_filter is not None:
        if status_filter not in {"upcoming", "past"}:
            raise ToolError("invalid_request", "status must be 'upcoming', 'past', or omitted.")

    matched: list[tuple[datetime, dict[str, Any]]] = []
    for session in store.sessions.values():
        if session["student_id"] != student["student_id"]:
            continue
        start_dt = parse_iso_datetime(session["start"])
        if status_filter == "upcoming":
            if start_dt < store.now or session["status"] != "scheduled":
                continue
        elif status_filter == "past":
            if start_dt >= store.now:
                continue
        matched.append((start_dt, session))

    matched.sort(key=lambda item: item[0])
    return {"sessions": [_format_session(s) for _, s in matched]}


def get_progress(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student = authorize_student(store, caller_id, role, args.get("student_id"))
    from_raw = args.get("from")
    to_raw = args.get("to")

    try:
        from_date = normalize_date(from_raw) if from_raw is not None else None
        to_date = normalize_date(to_raw) if to_raw is not None else None
    except (ValueError, TypeError) as exc:
        raise ToolError("invalid_request", f"Invalid date filter: {exc}") from exc

    if from_date and to_date and from_date > to_date:
        raise ToolError("invalid_request", "'from' date cannot be after 'to' date.")

    entries = []
    for entry in store.progress_logs:
        if entry["student_id"] != student["student_id"]:
            continue
        if from_date and entry["date"] < from_date:
            continue
        if to_date and entry["date"] > to_date:
            continue
        entries.append(
            {
                "log_id": entry["log_id"],
                "student_id": entry["student_id"],
                "date": entry["date"],
                "text": entry["text"],
            }
        )

    entries.sort(key=lambda item: item["date"])
    return {"entries": entries}


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return [t for t in tokens if t not in STOP_WORDS]


def search_faqs(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    query = _require_non_empty_str(args, "query")
    q_tokens = _tokenize(query)
    if not q_tokens:
        q_tokens = re.findall(r"[a-z0-9]+", query.lower())
    q_lower = " ".join(query.lower().split())

    allow_internal = can_view_internal_faqs(role)
    scored: list[tuple[float, str, dict[str, Any]]] = []

    for faq in store.faqs:
        if faq.get("audience") == "internal" and not allow_internal:
            continue

        question_l = faq["question"].lower()
        answer_l = faq["answer"].lower()
        category_l = faq.get("category", "").lower()

        q_words = set(_tokenize(question_l))
        a_words = set(_tokenize(answer_l))
        c_words = set(_tokenize(category_l))

        score = 0.0
        for tok in q_tokens:
            if tok in q_words:
                score += 3.0
            elif tok in question_l:
                score += 1.5
            if tok in c_words:
                score += 1.5
            if tok in a_words:
                score += 1.0
            elif tok in answer_l:
                score += 0.5

        if q_lower in question_l:
            score += 5.0

        if score > 0:
            scored.append((score, faq["updated_at"], faq))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    results = [
        {
            "faq_id": faq["faq_id"],
            "question": faq["question"],
            "answer": faq["answer"],
            "updated_at": faq["updated_at"],
        }
        for _, _, faq in scored
    ]
    return {"results": results}


def _find_schedule_conflict(
    store: DataStore,
    session: dict[str, Any],
    new_start: datetime,
) -> str | None:
    new_end = new_start + timedelta(minutes=session["duration_min"])
    for other in store.sessions.values():
        if other["session_id"] == session["session_id"] or other["status"] != "scheduled":
            continue
        if other["student_id"] != session["student_id"] and other.get("mentor_id") != session.get("mentor_id"):
            continue
        other_start = parse_iso_datetime(other["start"])
        other_end = other_start + timedelta(minutes=other["duration_min"])
        if new_start < other_end and other_start < new_end:
            return other["session_id"]
    return None


def _validate_reschedule(
    store: DataStore,
    student: dict[str, Any],
    session: dict[str, Any],
    new_dt_raw: str,
) -> tuple[datetime, tuple[str, int, int]]:
    if student["status"] == "paused":
        raise ToolError("invalid_request", f"Cannot reschedule sessions while student {student['student_id']} is paused.")
    if session["status"] != "scheduled":
        raise ToolError(
            "invalid_request",
            f"Only scheduled sessions can be rescheduled (session {session['session_id']} is {session['status']}).",
        )

    old_dt = parse_iso_datetime(session["start"])
    if old_dt < store.now:
        raise ToolError("invalid_request", f"Cannot reschedule session {session['session_id']} because its start time is in the past.")

    try:
        new_dt = parse_iso_datetime(new_dt_raw)
    except ValueError as exc:
        raise ToolError("invalid_request", f"Invalid new_datetime format: {exc}") from exc

    if new_dt <= store.now:
        raise ToolError("invalid_request", "new_datetime must be in the future.")

    min_notice = timedelta(hours=MIN_NOTICE_HOURS)
    if old_dt - store.now < min_notice:
        raise ToolError("invalid_request", f"Sessions require at least {MIN_NOTICE_HOURS} hours' notice to reschedule.")
    if new_dt - store.now < min_notice:
        raise ToolError("invalid_request", f"new_datetime must be at least {MIN_NOTICE_HOURS} hours from now.")

    new_date_ist = new_dt.astimezone(IST).date()
    if WINTER_BREAK_START <= new_date_ist <= WINTER_BREAK_END:
        raise ToolError("invalid_request", "No sessions can be scheduled during the winter break (30 December to 3 January).")

    now_ist = store.now.astimezone(IST)
    month_key = (student["student_id"], now_ist.year, now_ist.month)
    if store.reschedule_counts.get(month_key, 0) >= MAX_RESCHEDULES_PER_MONTH:
        raise ToolError(
            "invalid_request",
            f"Student {student['student_id']} has reached the limit of {MAX_RESCHEDULES_PER_MONTH} reschedules this month.",
        )

    conflict_id = _find_schedule_conflict(store, session, new_dt)
    if conflict_id is not None:
        raise ToolError("invalid_request", f"Requested time conflicts with existing session {conflict_id}.")

    return new_dt, month_key


def reschedule_session(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    session_id = _require_non_empty_str(args, "session_id").upper()
    new_dt_raw = _require_non_empty_str(args, "new_datetime")

    session = store.sessions.get(session_id)
    if session is None:
        raise ToolError("not_found", f"Session {session_id!r} was not found.")

    student = authorize_student(store, caller_id, role, session["student_id"])
    new_dt, month_key = _validate_reschedule(store, student, session, new_dt_raw)

    old_start_str = session["start"]
    new_start_str = new_dt.astimezone(IST).isoformat()
    session["start"] = new_start_str
    store.reschedule_counts[month_key] = store.reschedule_counts.get(month_key, 0) + 1

    store.append_action(
        {
            "tool": "reschedule_session",
            "caller_id": caller_id.strip().upper(),
            "role": role,
            "session_id": session_id,
            "student_id": student["student_id"],
            "old_start": old_start_str,
            "new_start": new_start_str,
        }
    )

    return {"session": _format_session(session)}


def escalate_to_coach(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student = authorize_student(store, caller_id, role, args.get("student_id"))
    reason = _require_non_empty_str(args, "reason")
    summary = _require_non_empty_str(args, "summary")

    task_id = store.next_task_id()
    task = {
        "task_id": task_id,
        "student_id": student["student_id"],
        "coach_id": student["coach_id"],
        "reason": reason,
    }
    store.append_action(
        {
            "tool": "escalate_to_coach",
            "caller_id": caller_id.strip().upper(),
            "role": role,
            **task,
            "summary": summary,
        }
    )
    return {"task": task}


def log_feedback(store: DataStore, caller_id: str, role: str, args: dict[str, Any]) -> dict[str, Any]:
    student = authorize_student(store, caller_id, role, args.get("student_id"))
    text = _require_non_empty_str(args, "text")

    feedback_id = store.next_feedback_id()
    feedback = {
        "feedback_id": feedback_id,
        "student_id": student["student_id"],
    }
    store.append_action(
        {
            "tool": "log_feedback",
            "caller_id": caller_id.strip().upper(),
            "role": role,
            **feedback,
            "text": text,
        }
    )
    return {"feedback": feedback}


TOOL_HANDLERS: dict[str, Callable[[DataStore, str, str, dict[str, Any]], dict[str, Any]]] = {
    "list_students": list_students,
    "get_roadmap": get_roadmap,
    "list_sessions": list_sessions,
    "get_progress": get_progress,
    "search_faqs": search_faqs,
    "reschedule_session": reschedule_session,
    "escalate_to_coach": escalate_to_coach,
    "log_feedback": log_feedback,
}

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "list_students",
        "description": (
            "Return the students the caller is authorized to act for (the teen themselves, a parent's linked children, "
            "or a coach's assigned students). Call this first when you need a student_id or want to resolve a student's name. "
            "Optionally filter by case-insensitive name substring. Returns an empty list if no authorized student matches."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional full or partial student name to filter by (case-insensitive).",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Fetch a student's personal roadmap of yearly goals and milestones with statuses (done, in_progress, not_started) "
            "and due dates. Returns 'not_found' if the student does not exist or has no roadmap yet, 'forbidden' if the caller "
            "cannot access this student, and 'needs_clarification' if student_id is omitted for a multi-student caller."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's ID (e.g. 'ST001').",
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List mentor sessions for a student, sorted earliest first. Use status='upcoming' for future scheduled sessions, "
            "status='past' for sessions before the current time, or omit status for all sessions. Returns family-safe summaries "
            "only (internal coach notes are never exposed). Returns 'forbidden' if unauthorized or 'invalid_request' for an unknown status."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's ID (e.g. 'ST001').",
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional filter: 'upcoming', 'past', or omit for all sessions.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Retrieve dated coach progress log entries for a student, sorted earliest first. Optional 'from' and 'to' "
            "YYYY-MM-DD dates are inclusive. Returns 'forbidden' if unauthorized or 'invalid_request' if dates are malformed or inverted."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's ID (e.g. 'ST012').",
                },
                "from": {
                    "type": "string",
                    "description": "Optional inclusive start date in YYYY-MM-DD format.",
                },
                "to": {
                    "type": "string",
                    "description": "Optional inclusive end date in YYYY-MM-DD format.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search Alcovia program FAQs using a natural-language query. Automatically returns the most up-to-date policy "
            "when older FAQs exist, and hides internal-only policies from teens and parents (only coaches see internal FAQs)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The question or keywords to search for.",
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move an upcoming scheduled session to a new ISO-8601 datetime (e.g. '2026-12-28T17:30:00+05:30'). "
            "Refuses ('invalid_request') if the session is past, completed, or cancelled; if the student is paused; "
            "if either the current or new time is within 12 hours of now; if the new date falls in winter break (Dec 30 to Jan 3); "
            "if the student has already rescheduled 3 times this month; or if the student/mentor has an overlapping session."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "The session ID to reschedule (e.g. 'S005').",
                },
                "new_datetime": {
                    "type": "string",
                    "description": "New start time in ISO-8601 format with timezone offset (e.g. '2026-12-28T17:30:00+05:30').",
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "Create a follow-up task for the student's assigned coach when an issue needs human intervention "
            "(e.g., mentor change request, programme pause, billing/refund question, or wellbeing concern). "
            "Returns the created task with task_id and assigned coach_id."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's ID (e.g. 'ST009').",
                },
                "reason": {
                    "type": "string",
                    "description": "Short category or reason slug (e.g. 'mentor_change', 'pause_request').",
                },
                "summary": {
                    "type": "string",
                    "description": "Concise context for the coach explaining what the caller asked for.",
                },
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": (
            "Record feedback or a complaint about a session, workshop, or the programme on behalf of a student. "
            "Returns a unique feedback_id."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "The student's ID (e.g. 'ST010').",
                },
                "text": {
                    "type": "string",
                    "description": "The feedback or complaint text.",
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]


def dispatch_tool(store: DataStore, tool_name: str, caller_id: str, role: str, args: dict[str, Any] | None) -> dict[str, Any]:
    handler = TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise ToolError("not_found", f"Unknown tool: {tool_name!r}.")
    authenticate_caller(store, caller_id, role)
    safe_args = args if isinstance(args, dict) else {}
    return handler(store, caller_id, role, safe_args)
