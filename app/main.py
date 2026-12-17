from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.auth import ToolError
from app.store import DataStore
from app.tools import TOOL_SPECS, dispatch_tool

store = DataStore()
app = FastAPI(title="Alcovia Assistant Tool Service", version="1.0.0")


def _error_response(code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=200, content={"ok": False, "error": {"code": code, "message": message}})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return _error_response("invalid_request", f"Malformed request body: {exc.errors()}")


@app.get("/tools")
def get_tools() -> dict[str, Any]:
    return {"tools": TOOL_SPECS}


@app.post("/reset")
def reset_state() -> dict[str, Any]:
    store.reset()
    return {"ok": True, "data": {"reset": True}}


@app.post("/tools/{tool_name}")
async def call_tool(tool_name: str, request: Request) -> JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return _error_response("invalid_request", "Request body must be valid JSON.")

    if not isinstance(payload, dict):
        return _error_response("invalid_request", "Request body must be a JSON object.")

    caller_id = payload.get("caller_id", "")
    role = payload.get("role", "")
    args = payload.get("args")
    if args is not None and not isinstance(args, dict):
        return _error_response("invalid_request", "'args' must be a JSON object.")

    try:
        data = dispatch_tool(store, tool_name, caller_id, role, args)
        return JSONResponse(status_code=200, content={"ok": True, "data": data})
    except ToolError as exc:
        return _error_response(exc.code, exc.message)
