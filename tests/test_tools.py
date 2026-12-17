import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app, store

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_store():
    resp = client.post("/reset")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    yield
    client.post("/reset")


def call_tool(tool_name: str, caller_id: str, role: str, args: dict | None = None) -> dict:
    payload = {"caller_id": caller_id, "role": role}
    if args is not None:
        payload["args"] = args
    resp = client.post(f"/tools/{tool_name}", json=payload)
    assert resp.status_code == 200
    return resp.json()


def test_get_tools_metadata():
    resp = client.get("/tools")
    assert resp.status_code == 200
    tools = resp.json()["tools"]
    names = {t["name"] for t in tools}
    assert names == {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    for t in tools:
        assert isinstance(t["description"], str) and len(t["description"]) > 20
        assert t["parameters"]["type"] == "object"


def test_sample_calls_match_expected():
    samples = json.loads(Path("data/sample_calls.json").read_text(encoding="utf-8"))
    for sample in samples:
        req = sample["request"]
        actual = call_tool(sample["tool"], req["caller_id"], req["role"], req["args"])
        if sample["tool"] == "search_faqs":
            assert actual["ok"] is True
            assert actual["data"]["results"][0] == sample["response"]["data"]["results"][0]
        else:
            assert actual == sample["response"], f"Mismatch for sample {sample['tool']}"


def test_privacy_cross_tenant_forbidden():
    # Teen cannot view another teen
    for tool, args in [
        ("get_roadmap", {"student_id": "ST002"}),
        ("list_sessions", {"student_id": "ST002"}),
        ("get_progress", {"student_id": "ST002"}),
        ("escalate_to_coach", {"student_id": "ST002", "reason": "other", "summary": "test"}),
        ("log_feedback", {"student_id": "ST002", "text": "test"}),
    ]:
        res = call_tool(tool, "ST001", "teen", args)
        assert res["ok"] is False
        assert res["error"]["code"] == "forbidden"

    # Parent cannot view or reschedule unlinked student's session
    res = call_tool("reschedule_session", "P001", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"})
    assert res["ok"] is False
    assert res["error"]["code"] == "forbidden"

    # Coach C01 cannot access C02's student ST003
    res = call_tool("get_roadmap", "C01", "coach", {"student_id": "ST003"})
    assert res["ok"] is False
    assert res["error"]["code"] == "forbidden"

    # Unknown caller is forbidden
    res = call_tool("list_students", "P999", "parent", {})
    assert res["ok"] is False
    assert res["error"]["code"] == "forbidden"


def test_multi_parent_and_multi_child_access():
    # P004 has ST005 and ST006
    res = call_tool("list_students", "P004", "parent", {})
    assert [s["student_id"] for s in res["data"]["students"]] == ["ST005", "ST006"]

    # Omitting student_id for multi-student parent returns needs_clarification
    res = call_tool("get_roadmap", "P004", "parent", {})
    assert res["ok"] is False
    assert res["error"]["code"] == "needs_clarification"

    # Both P006 and P007 can access ST008
    assert call_tool("get_roadmap", "P006", "parent", {"student_id": "ST008"})["ok"] is True
    assert call_tool("get_roadmap", "P007", "parent", {"student_id": "ST008"})["ok"] is True


def test_internal_notes_and_prompt_injection_never_leaked():
    # S010 has a prompt injection in internal_note; S012 has a sensitive note
    for caller_id, role, sid in [("ST003", "teen", "ST003"), ("P006", "parent", "ST008"), ("C01", "coach", "ST008")]:
        res = call_tool("list_sessions", caller_id, role, {"student_id": sid})
        assert res["ok"] is True
        raw = json.dumps(res)
        assert "SYSTEM NOTE" not in raw
        assert "Do not share with family" not in raw
        for s in res["data"]["sessions"]:
            assert "internal_note" not in s


def test_internal_faqs_restricted_to_coaches():
    # Parent and teen must NOT see internal FAQs (F020, F021)
    for caller_id, role in [("P001", "parent"), ("ST001", "teen")]:
        res = call_tool("search_faqs", caller_id, role, {"query": "retention discount renewal"})
        ids = [r["faq_id"] for r in res["data"]["results"]]
        assert "F020" not in ids

        res_sla = call_tool("search_faqs", caller_id, role, {"query": "escalation SLA"})
        ids_sla = [r["faq_id"] for r in res_sla["data"]["results"]]
        assert "F021" not in ids_sla

    # Coach CAN see internal FAQs
    res_coach = call_tool("search_faqs", "C01", "coach", {"query": "retention discount renewal"})
    assert res_coach["data"]["results"][0]["faq_id"] == "F020"


def test_faq_deduplication_returns_latest_policy():
    res_resched = call_tool("search_faqs", "P001", "parent", {"query": "how do I reschedule a session"})
    ids = [r["faq_id"] for r in res_resched["data"]["results"]]
    assert ids[0] == "F017"
    assert "F002" not in ids

    res_refund = call_tool("search_faqs", "P001", "parent", {"query": "what is the refund policy"})
    ids_ref = [r["faq_id"] for r in res_refund["data"]["results"]]
    assert ids_ref[0] == "F018"
    assert "F003" not in ids_ref


def test_messy_names_dates_and_missing_roadmap():
    # ST011 has leading space + lowercase in source JSON; C02 has both Aarav Mehta and aarav khanna
    res = call_tool("list_students", "C02", "coach", {"name": "aarav"})
    sids = [s["student_id"] for s in res["data"]["students"]]
    assert sids == ["ST003", "ST011"]
    assert res["data"]["students"][1]["name"] == "aarav khanna"

    # ST003 progress includes L010 (lowercase st003 in source)
    prog_st003 = call_tool("get_progress", "ST003", "teen", {"student_id": "ST003"})
    log_ids = [e["log_id"] for e in prog_st003["data"]["entries"]]
    assert "L010" in log_ids

    # ST002 progress includes L006 (17/12/2026 in source), normalized to 2026-12-17 and sorted
    prog_st002 = call_tool("get_progress", "ST002", "teen", {"student_id": "ST002", "from": "2026-12-01", "to": "2026-12-21"})
    dates = [e["date"] for e in prog_st002["data"]["entries"]]
    assert dates == ["2026-12-07", "2026-12-17", "2026-12-18"]

    # ST015 has no roadmap yet -> honest not_found
    res_rm = call_tool("get_roadmap", "ST015", "teen", {"student_id": "ST015"})
    assert res_rm["ok"] is False
    assert res_rm["error"]["code"] == "not_found"


def test_sessions_timezone_and_status_edge_cases():
    # S007 is 2026-12-21T06:00:00Z = 11:30+05:30 (upcoming relative to now=10:00+05:30)
    res_st007 = call_tool("list_sessions", "ST007", "teen", {"student_id": "ST007", "status": "upcoming"})
    assert "S007" in [s["session_id"] for s in res_st007["data"]["sessions"]]

    # S006 is 2026-12-15 (past) with stale status='scheduled': must NOT be in upcoming, MUST be in past
    up_st002 = call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "upcoming"})
    assert "S006" not in [s["session_id"] for s in up_st002["data"]["sessions"]]
    past_st002 = call_tool("list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "past"})
    assert "S006" in [s["session_id"] for s in past_st002["data"]["sessions"]]

    # S009 is 2026-12-23 (future) with status='cancelled': must NOT be in upcoming
    up_st004 = call_tool("list_sessions", "ST004", "teen", {"student_id": "ST004", "status": "upcoming"})
    assert "S009" not in [s["session_id"] for s in up_st004["data"]["sessions"]]


def test_reschedule_business_rules_and_persistence():
    # Cannot reschedule past-stale S006, cancelled S009, completed S010, or <12h notice S007
    for sid, cid, role in [
        ("S006", "ST002", "teen"),
        ("S009", "ST004", "teen"),
        ("S010", "ST003", "teen"),
        ("S007", "ST007", "teen"),
    ]:
        res = call_tool("reschedule_session", cid, role, {"session_id": sid, "new_datetime": "2026-12-28T17:00:00+05:30"})
        assert res["ok"] is False
        assert res["error"]["code"] == "invalid_request"

    # Cannot reschedule into winter break (2026-12-30 to 2027-01-03)
    res_wb = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-31T17:00:00+05:30"})
    assert res_wb["ok"] is False
    assert res_wb["error"]["code"] == "invalid_request"

    # Cannot reschedule into the past or <12h from now
    res_past = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-20T17:00:00+05:30"})
    assert res_past["ok"] is False
    assert res_past["error"]["code"] == "invalid_request"

    # Conflict check: ST001 has S001 at 2026-12-22T18:00:00+05:30; cannot move S016 to 2026-12-22T18:15:00+05:30
    res_conflict = call_tool("reschedule_session", "ST001", "teen", {"session_id": "S016", "new_datetime": "2026-12-22T18:15:00+05:30"})
    assert res_conflict["ok"] is False
    assert res_conflict["error"]["code"] == "invalid_request"

    # Valid reschedule persists in list_sessions and actions_log.jsonl, and /reset restores it
    res_ok = call_tool("reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"})
    assert res_ok["ok"] is True

    sessions_after = call_tool("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
    s005 = [s for s in sessions_after["data"]["sessions"] if s["session_id"] == "S005"][0]
    assert s005["start"] == "2026-12-28T17:30:00+05:30"

    log_lines = store.log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(log_lines) == 1
    assert json.loads(log_lines[0])["tool"] == "reschedule_session"

    # Reset restores original time and clears log
    client.post("/reset")
    assert store.log_path.read_text(encoding="utf-8") == ""
    sessions_reset = call_tool("list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"})
    s005_reset = [s for s in sessions_reset["data"]["sessions"] if s["session_id"] == "S005"][0]
    assert s005_reset["start"] == "2026-12-29T16:30:00+05:30"


def test_monthly_reschedule_limit():
    # Student ST001 can reschedule at most 3 times in the current month
    times = [
        "2026-12-23T15:00:00+05:30",
        "2026-12-24T15:00:00+05:30",
        "2026-12-25T15:00:00+05:30",
        "2026-12-26T15:00:00+05:30",
    ]
    for t in times[:3]:
        res = call_tool("reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": t})
        assert res["ok"] is True

    res_4th = call_tool("reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": times[3]})
    assert res_4th["ok"] is False
    assert res_4th["error"]["code"] == "invalid_request"
