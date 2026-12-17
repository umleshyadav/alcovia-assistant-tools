from __future__ import annotations

from typing import Any

from app.store import DataStore

VALID_ROLES = {"teen", "parent", "coach"}


class ToolError(Exception):
    """Structured tool error mapped directly to the API error envelope."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def authenticate_caller(store: DataStore, caller_id: str, role: str) -> dict[str, Any]:
    """Verify caller_id and role exist in the directory; raise ToolError otherwise."""
    if not role or role not in VALID_ROLES:
        raise ToolError("invalid_request", f"Invalid role {role!r}. Must be one of: teen, parent, coach.")
    if not caller_id or not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolError("invalid_request", "caller_id is required.")

    cid = caller_id.strip().upper()
    if role == "teen":
        caller = store.students.get(cid)
    elif role == "parent":
        caller = store.parents.get(cid)
    else:
        caller = store.coaches.get(cid)

    if caller is None:
        raise ToolError("forbidden", f"Unknown {role} caller_id: {caller_id!r}.")
    return caller


def allowed_student_ids(store: DataStore, caller_id: str, role: str) -> list[str]:
    """Return the ordered list of student_ids this caller is permitted to access."""
    cid = caller_id.strip().upper()
    if role == "teen":
        return [cid] if cid in store.students else []
    if role == "parent":
        parent = store.parents.get(cid)
        return list(parent["student_ids"]) if parent else []
    if role == "coach":
        coach = store.coaches.get(cid)
        return list(coach["student_ids"]) if coach else []
    return []


def authorize_student(store: DataStore, caller_id: str, role: str, student_id: str | None) -> dict[str, Any]:
    """Validate student_id and enforce caller access; returns the student record."""
    allowed = allowed_student_ids(store, caller_id, role)
    if not student_id or not isinstance(student_id, str) or not student_id.strip():
        if len(allowed) > 1:
            raise ToolError(
                "needs_clarification",
                "Multiple students are linked to your account. Please specify student_id.",
            )
        raise ToolError("invalid_request", "student_id is required.")

    sid = student_id.strip().upper()
    student = store.students.get(sid)
    if student is None:
        raise ToolError("not_found", f"Student {student_id!r} was not found.")

    if sid not in allowed:
        raise ToolError("forbidden", f"Caller {caller_id} ({role}) is not authorized to access student {sid}.")

    return student


def can_view_internal_faqs(role: str) -> bool:
    """Only coaches may read internal-audience FAQs."""
    return role == "coach"
