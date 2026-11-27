import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..agent import model_name
from ..config import AgentConfig
from ..market.catalog import MarketError
from ..model import Model, OpenAIModel
from ..policy import ConfigError
from ..runtime import InvalidRequest
from .agent_toml import AgentToml
from .context import UiContext
from .eval_jobs import EvalJobs, ModelFactory
from .guard import LocalOnly, install_validation_handler
from .host import Busy, Host, OpenBench, opener
from .routes_dialog import router as dialog_router
from .routes_insight import router as insight_router
from .routes_manage import router as manage_router
from .stream import Broadcaster, masked

STATIC = Path(__file__).resolve().parent / "static"

DoctorModel = Callable[[AgentConfig], Model]


def create_app(
    config_path: Path,
    *,
    open_bench: OpenBench | None = None,
    mcp: bool = True,
    doctor_model: DoctorModel | None = None,
    eval_model_factory: ModelFactory | None = None,
) -> FastAPI:
    """The UI application over the agent configured by `config_path`.

    `open_bench` builds the Workbench on the worker thread (tests pass one with a scripted model);
    `doctor_model` and `eval_model_factory` replace the OpenAI model for the doctor review and for evaluations.
    """
    broadcaster = Broadcaster()
    host = Host(config_path, open_bench or opener(mcp=mcp), broadcaster)
    context = UiContext(
        host=host,
        broadcaster=broadcaster,
        toml=AgentToml(config_path),
        evals=EvalJobs(broadcaster, eval_model_factory),
        doctor_model=doctor_model or (lambda config: OpenAIModel(model_name(config))),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await asyncio.to_thread(host.start)
        try:
            yield
        finally:
            await asyncio.to_thread(host.close)

    app = FastAPI(title="codeagent", lifespan=lifespan, docs_url="/api/docs", redoc_url=None)
    app.state.ui = context
    app.include_router(dialog_router)
    app.include_router(manage_router)
    app.include_router(insight_router)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.add_middleware(LocalOnly)
    _error_handlers(app)
    install_validation_handler(app)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def _error_handlers(app: FastAPI) -> None:
    def respond(status: int) -> Callable[[Request, Exception], JSONResponse]:
        def handler(_: Request, error: Exception) -> JSONResponse:
            return JSONResponse(masked({"error": str(error) or type(error).__name__}), status_code=status)

        return handler

    app.add_exception_handler(Busy, respond(409))
    app.add_exception_handler(LookupError, respond(404))
    for error in (ConfigError, InvalidRequest, MarketError, ValueError, FileNotFoundError):
        app.add_exception_handler(error, respond(400))
    app.add_exception_handler(TimeoutError, respond(504))
