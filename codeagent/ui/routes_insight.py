from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from .. import doctor
from ..events import EventLog
from . import readers
from .context import Ui
from .eval_jobs import result_detail, results_index, suite_view
from .market_views import updates_view
from .stream import masked

router = APIRouter(prefix="/api")


class EvalRequest(BaseModel):
    cases: list[str] = []
    trials: int | None = Field(default=None, ge=1, le=20)
    fresh: bool = False


@router.get("/sessions/{session_id}/stats")
def session_stats(session_id: str, context: Ui) -> dict[str, Any]:
    return readers.session_stats(context.config, session_id)


@router.get("/sessions/{session_id}/doctor")
def session_doctor(session_id: str, context: Ui) -> dict[str, Any]:
    """Rule findings for the session's journal; reading them never calls a model."""
    return _doctor(session_id, context, review=False)


@router.post("/sessions/{session_id}/doctor/review")
def session_doctor_review(session_id: str, context: Ui) -> dict[str, Any]:
    """Rule findings reviewed by the model; a guarded write, since it spends tokens and appends to the journal."""
    return _doctor(session_id, context, review=True)


def _doctor(session_id: str, context: Ui, *, review: bool) -> dict[str, Any]:
    config = context.config
    path = readers.events_path(config, session_id)
    events = readers.journal(config, session_id)
    model = context.doctor_model(config) if review and events else None
    log = None
    if model is not None:
        log = context.host.journal_for(session_id) or EventLog(path, session_id)
    report = doctor.examine(events, model=model, log=log)
    return masked({"report": report.to_dict(), "text": doctor.render(report)})


@router.get("/doctor/updates")
def doctor_updates(context: Ui) -> dict[str, Any]:
    return masked(updates_view(context.config))


@router.get("/evals")
def evals(context: Ui) -> dict[str, Any]:
    suite_path = context.config.gate_suite
    job = context.evals.job
    return {
        "suite": suite_view(suite_path) if suite_path.exists() else None,
        "results": results_index(suite_path),
        "job": job.to_dict() if job else None,
    }


@router.get("/evals/results/{name}")
def eval_result(name: str, context: Ui) -> dict[str, Any]:
    return result_detail(context.config.gate_suite, name)


@router.post("/evals/run", status_code=202)
def run_eval(body: EvalRequest, context: Ui) -> dict[str, Any]:
    return context.evals.start_suite(context.config.gate_suite, body.cases, body.trials, fresh=body.fresh).to_dict()


@router.get("/evals/job")
def eval_job(context: Ui) -> dict[str, Any]:
    job = context.evals.job
    return {"job": job.to_dict() if job else None}
