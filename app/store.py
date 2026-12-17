from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
BASE_DIR = Path(__file__).resolve().parent.parent


def normalize_date(value: str) -> str:
    """Normalize YYYY-MM-DD or DD/MM/YYYY date strings to YYYY-MM-DD."""
    s = value.strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        datetime.strptime(s, "%Y-%m-%d")
        return s
    if len(s) == 10 and s[2] == "/" and s[5] == "/":
        dt = datetime.strptime(s, "%d/%m/%Y")
        return dt.strftime("%Y-%m-%d")
    raise ValueError(f"Unrecognized date format: {value!r}")


def parse_iso_datetime(value: str) -> datetime:
    """Parse an ISO-8601 datetime string into a timezone-aware datetime."""
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt


class DataStore:
    """In-memory store backed by the JSON files in data/ and actions_log.jsonl."""

    def __init__(
        self,
        data_dir: Path | str | None = None,
        log_path: Path | str | None = None,
    ) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else BASE_DIR / "data"
        self.log_path = Path(log_path) if log_path is not None else BASE_DIR / "actions_log.jsonl"
        self.now: datetime = datetime.now(IST)
        self.students: dict[str, dict[str, Any]] = {}
        self.parents: dict[str, dict[str, Any]] = {}
        self.coaches: dict[str, dict[str, Any]] = {}
        self.roadmaps: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.progress_logs: list[dict[str, Any]] = []
        self.faqs: list[dict[str, Any]] = []
        self.reschedule_counts: dict[tuple[str, int, int], int] = {}
        self._task_counter = 0
        self._feedback_counter = 0
        self.reset()

    def _read_json(self, filename: str) -> Any:
        with open(self.data_dir / filename, "r", encoding="utf-8") as f:
            return json.load(f)

    def reset(self) -> None:
        """Reload all datasets from disk and clear the action log."""
        meta = self._read_json("meta.json")
        self.now = parse_iso_datetime(meta["now"])

        self.students = {}
        for row in self._read_json("students.json"):
            sid = row["student_id"].strip().upper()
            cleaned = copy.deepcopy(row)
            cleaned["student_id"] = sid
            cleaned["name"] = row["name"].strip()
            cleaned["coach_id"] = row["coach_id"].strip().upper()
            cleaned["parent_ids"] = [p.strip().upper() for p in row.get("parent_ids", [])]
            self.students[sid] = cleaned

        self.parents = {}
        for row in self._read_json("parents.json"):
            pid = row["parent_id"].strip().upper()
            cleaned = copy.deepcopy(row)
            cleaned["parent_id"] = pid
            cleaned["name"] = row["name"].strip()
            cleaned["student_ids"] = [s.strip().upper() for s in row.get("student_ids", [])]
            self.parents[pid] = cleaned

        self.coaches = {}
        for row in self._read_json("coaches.json"):
            cid = row["coach_id"].strip().upper()
            cleaned = copy.deepcopy(row)
            cleaned["coach_id"] = cid
            cleaned["name"] = row["name"].strip()
            cleaned["student_ids"] = [s.strip().upper() for s in row.get("student_ids", [])]
            self.coaches[cid] = cleaned

        self.roadmaps = {}
        for row in self._read_json("roadmaps.json"):
            sid = row["student_id"].strip().upper()
            cleaned = copy.deepcopy(row)
            cleaned["student_id"] = sid
            self.roadmaps[sid] = cleaned

        self.sessions = {}
        for row in self._read_json("sessions.json"):
            sess_id = row["session_id"].strip().upper()
            cleaned = copy.deepcopy(row)
            cleaned["session_id"] = sess_id
            cleaned["student_id"] = row["student_id"].strip().upper()
            self.sessions[sess_id] = cleaned

        self.progress_logs = []
        for row in self._read_json("progress_logs.json"):
            cleaned = copy.deepcopy(row)
            cleaned["student_id"] = row["student_id"].strip().upper()
            cleaned["date"] = normalize_date(row["date"])
            self.progress_logs.append(cleaned)

        # Deduplicate FAQs by normalized question, keeping the most recently updated entry.
        deduped: dict[str, dict[str, Any]] = {}
        for row in self._read_json("faqs.json"):
            key = " ".join(row["question"].strip().lower().split())
            existing = deduped.get(key)
            if existing is None or row["updated_at"] > existing["updated_at"]:
                deduped[key] = copy.deepcopy(row)
        self.faqs = list(deduped.values())

        self.reschedule_counts = {}
        self._task_counter = 0
        self._feedback_counter = 0
        self.log_path.write_text("", encoding="utf-8")

    def next_task_id(self) -> str:
        self._task_counter += 1
        return f"T-{self._task_counter:04d}"

    def next_feedback_id(self) -> str:
        self._feedback_counter += 1
        return f"FB-{self._feedback_counter:04d}"

    def append_action(self, record: dict[str, Any]) -> None:
        """Append a single JSON line to actions_log.jsonl."""
        entry = {"timestamp": self.now.isoformat(), **record}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
