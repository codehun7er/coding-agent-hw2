import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from codeagent.config import load_config
from codeagent.ui import create_app
from codeagent.ui.stream import Listener, Message
from codeagent.workbench import Workbench

from .bench import make_bench
from .support import ROOT

API_KEY = "sk-uitest-0123456789abcdefghij"
WAIT_SECONDS = 20
LOCAL = "127.0.0.1:8765"
STATIC = ROOT / "codeagent" / "ui" / "static"


def local_client(app: FastAPI) -> TestClient:
    """A client that addresses the UI the way its own page does: a loopback Host and the intent header."""
    return TestClient(app, base_url=f"http://{LOCAL}", headers={"X-Codeagent": "1"})


def run_js(imports: dict[str, str], body: str) -> Any:
    """Run an ES module snippet with node against the UI's static modules; `result` is returned as JSON."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    lines = [f"import {{ {names} }} from {json.dumps((STATIC / file).as_uri())};" for file, names in imports.items()]
    script = "\n".join([*lines, body, "console.log(JSON.stringify(result));"])
    done = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


class Recorded:
    """A TestClient wrapper that keeps every response body, so the test can check none of them leaks a secret."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.bodies: list[str] = []

    def request(self, method: str, url: str, **options):
        response = self.client.request(method, url, **options)
        self.bodies.append(response.text)
        return response

    def get(self, url: str, **options):
        return self.request("GET", url, **options)

    def post(self, url: str, **options):
        return self.request("POST", url, **options)

    def put(self, url: str, **options):
        return self.request("PUT", url, **options)


def scripted_app(root: Path, steps: list[dict], *, mcp: bool = False) -> tuple:
    bench, model = make_bench(root, steps, mcp=False)
    bench.close()

    def open_bench(path: Path) -> Workbench:
        return Workbench(load_config(path), mcp=mcp, model=model)

    return create_app(root / "agent.toml", open_bench=open_bench, doctor_model=lambda config: model), model


def wait_for(listener: Listener, kind: str, seen: list[Message]) -> Message:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        message = listener.next(0.5)
        if message is None:
            continue
        seen.append(message)
        if message.kind == kind:
            return message
    raise AssertionError(f"no {kind} message within {WAIT_SECONDS} s; saw {[m.kind for m in seen]}")


def event_types(messages: list[Message]) -> list[str]:
    return [message.data["type"] for message in messages if message.kind == "event"]
