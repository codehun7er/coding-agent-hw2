import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from ..config import AgentConfig
from ..model import Model
from .agent_toml import AgentToml
from .eval_jobs import EvalJobs
from .host import Host
from .stream import Broadcaster


@dataclass(frozen=True)
class UiContext:
    """Everything the routes share: the worker host, the stream, the settings file and the eval jobs."""

    host: Host
    broadcaster: Broadcaster
    toml: AgentToml
    evals: EvalJobs
    doctor_model: Callable[[AgentConfig], Model]

    @property
    def config(self) -> AgentConfig:
        return self.host.config


def ui(request: Request) -> UiContext:
    return request.app.state.ui


def openai_key_set() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY"))


Ui = Annotated[UiContext, Depends(ui)]
