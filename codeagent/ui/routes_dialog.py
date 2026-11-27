import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..records import Mode
from ..runtime import Resolution
from . import readers
from .context import Ui, openai_key_set
from .stream import masked

router = APIRouter(prefix="/api")

_KEEPALIVE_SECONDS = 10.0
_ACCEPTED = {"accepted": True}


class NewSession(BaseModel):
    mode: Mode | None = None
    skills_enabled: bool | None = None


class UserMessage(BaseModel):
    text: str = Field(min_length=1)


class ApprovalDecision(BaseModel):
    approve: bool
    reason: str = ""


class InterruptionResolution(BaseModel):
    resolution: Resolution
    adopt: bool | None = None


class AbortRequest(BaseModel):
    reason: str = "stopped from the UI"


@router.get("/status")
def status(context: Ui) -> dict[str, Any]:
    config = context.config
    job = context.evals.job
    return {
        **context.host.status.to_dict(),
        "config": str(config.path),
        "model": config.model,
        "default_mode": config.mode.value,
        "skills_enabled": config.skills_enabled,
        "mcp": context.host.mcp_running,
        "market": context.host.market is not None,
        "openai_api_key_set": openai_key_set(),
        "eval": job.to_dict() if job else None,
    }


@router.get("/sessions")
def sessions(context: Ui) -> list[dict[str, Any]]:
    return readers.list_sessions(context.config)


@router.post("/sessions", status_code=201)
def new_session(body: NewSession, context: Ui) -> dict[str, Any]:
    return readers.create_session(context.config, body.mode, body.skills_enabled)


@router.get("/sessions/{session_id}")
def session(session_id: str, context: Ui) -> dict[str, Any]:
    return readers.session_detail(context.config, session_id, context.host.status)


@router.get("/sessions/{session_id}/events")
def events(session_id: str, context: Ui) -> list[dict[str, Any]]:
    return readers.session_events(context.config, session_id)


@router.get("/sessions/{session_id}/tools")
def tools(session_id: str, context: Ui) -> dict[str, Any]:
    readers.events_path(context.config, session_id)
    return {"tools": context.host.offered_tools(session_id)}


@router.post("/sessions/{session_id}/messages", status_code=202)
def send(session_id: str, body: UserMessage, context: Ui) -> dict[str, Any]:
    readers.events_path(context.config, session_id)
    context.host.send(session_id, body.text)
    return _ACCEPTED


@router.post("/sessions/{session_id}/runs/{run_id}/decision", status_code=202)
def decide(session_id: str, run_id: str, body: ApprovalDecision, context: Ui) -> dict[str, Any]:
    context.host.decide(session_id, run_id, approve=body.approve, reason=body.reason)
    return _ACCEPTED


@router.get("/sessions/{session_id}/runs/{run_id}/interruption")
def interruption(session_id: str, run_id: str, context: Ui) -> dict[str, Any]:
    return masked(context.host.interruption(session_id, run_id))


@router.post("/sessions/{session_id}/runs/{run_id}/resolution", status_code=202)
def resolve(session_id: str, run_id: str, body: InterruptionResolution, context: Ui) -> dict[str, Any]:
    context.host.resolve(session_id, run_id, body.resolution, body.adopt)
    return _ACCEPTED


@router.post("/sessions/{session_id}/runs/{run_id}/resume", status_code=202)
def resume(session_id: str, run_id: str, context: Ui) -> dict[str, Any]:
    context.host.resume(session_id, run_id)
    return _ACCEPTED


@router.post("/sessions/{session_id}/runs/{run_id}/abort", status_code=202)
def abort(session_id: str, run_id: str, body: AbortRequest, context: Ui) -> dict[str, Any]:
    context.host.abort(session_id, run_id, body.reason)
    return _ACCEPTED


@router.get("/stream")
async def stream(request: Request, context: Ui) -> StreamingResponse:
    """Server-Sent Events: journal events of open sessions, run outcomes, worker activity and market notices."""
    listener = context.broadcaster.listen()
    greeting = masked(context.host.status.to_dict())

    async def body() -> AsyncIterator[str]:
        try:
            yield f"event: hello\ndata: {json.dumps(greeting, ensure_ascii=False)}\n\n"
            while not await request.is_disconnected():
                message = await asyncio.to_thread(listener.next, _KEEPALIVE_SECONDS)
                yield message.sse() if message is not None else ": keepalive\n\n"
        finally:
            listener.close()

    return StreamingResponse(
        body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )
