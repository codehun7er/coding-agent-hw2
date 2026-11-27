import asyncio
import concurrent.futures
import contextlib
import json
import os
import re
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from .config import ServerConfig
from .policy import Action, Effect, Policy
from .settings import mcp_tool_name
from .tools import Outcome, Tool

_STOP = object()
_SHUTDOWN_SECONDS = 5
_FUNCTION_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


class ServerState(StrEnum):
    STARTING = "starting"
    READY = "ready"
    FAILED = "failed"
    STOPPED = "stopped"


@dataclass(frozen=True)
class RemoteTool:
    server: str
    name: str
    description: str
    schema: dict[str, Any]
    read_only: bool | None = None

    @property
    def qualified(self) -> str:
        return mcp_tool_name(self.server, self.name)


@dataclass
class _Connection:
    config: ServerConfig
    state: ServerState = ServerState.STARTING
    error: str = ""
    tools: tuple[RemoteTool, ...] = ()
    queue: asyncio.Queue | None = None
    ready: threading.Event = field(default_factory=threading.Event)
    task: concurrent.futures.Future | None = None


@dataclass(frozen=True)
class ServerStatus:
    name: str
    transport: str
    target: str
    state: ServerState
    error: str
    tools: tuple[RemoteTool, ...]


class McpHub:
    """Keeps MCP client sessions open on a background event loop and exposes them through blocking calls.

    A stdio server starts with PATH, a private HOME, neutral USER, LOGNAME, SHELL and TERM, and the variables
    its config lists, so none of the agent's credentials reach it. It still runs with the agent's operating
    system permissions; what the model may ask of it is limited by the policy's tool grants, not by a sandbox.
    Every call has the server's timeout, and a server that fails to start is reported and skipped.
    """

    def __init__(self, logs: Path | None = None, notify: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self._logs = logs
        self._notify = notify or (lambda kind, data: None)
        self._connections: dict[str, _Connection] = {}
        self._retired: list[concurrent.futures.Future] = []
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="mcp-hub", daemon=True)
        self._thread.start()

    def start(self, configs: Sequence[ServerConfig]) -> None:
        for config in configs:
            if config.enabled:
                self.connect(config)

    def connect(self, config: ServerConfig) -> ServerStatus:
        self.disconnect(config.name)
        connection = _Connection(config)
        self._connections[config.name] = connection
        connection.task = asyncio.run_coroutine_threadsafe(self._serve(connection), self._loop)
        if not connection.ready.wait(config.startup_seconds + 5):
            connection.state = ServerState.FAILED
            connection.error = f"did not start within {config.startup_seconds:g} s"
        if connection.state is ServerState.READY:
            self._notify(
                "mcp_connected",
                {
                    "server": config.name,
                    "transport": config.transport,
                    "tools": [tool.name for tool in connection.tools],
                },
            )
        else:
            self._notify("mcp_error", {"server": config.name, "stage": "connect", "error": connection.error})
        return self.status(config.name)

    def disconnect(self, name: str) -> None:
        """Stop a session: calls still queued fail at once, the call in flight finishes, then the transport closes."""
        connection = self._connections.pop(name, None)
        if connection is None:
            return
        if connection.task is not None:
            self._retired.append(connection.task)
        if connection.queue is not None and connection.state is ServerState.READY:
            connection.state = ServerState.STOPPED

            def stop() -> None:
                self._fail_pending(connection, f"MCP server {name} was disconnected")
                connection.queue.put_nowait(_STOP)

            self._loop.call_soon_threadsafe(stop)

    def statuses(self) -> list[ServerStatus]:
        """A snapshot that stays consistent while another thread connects or disconnects servers."""
        return [_status(connection) for connection in list(self._connections.values())]

    def status(self, name: str) -> ServerStatus:
        return _status(self._connections[name])

    def remote_tools(self) -> list[RemoteTool]:
        return [tool for c in list(self._connections.values()) if c.state is ServerState.READY for tool in c.tools]

    def call(self, server: str, tool: str, arguments: dict[str, Any], effect: Effect = Effect.READ) -> Outcome:
        """Call a remote tool and wait up to the server's timeout.

        A request still queued when the caller gives up is withdrawn and never sent. A request already sent
        cannot be withdrawn: for a tool with side effects its outcome is reported as unknown.
        """
        connection = self._connections.get(server)
        if connection is None or connection.state is not ServerState.READY:
            reason = connection.error if connection else "not connected"
            return _failure(server, tool, f"MCP server {server} is unavailable: {reason}", "unavailable")
        timeout = connection.config.timeout_seconds
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._loop.call_soon_threadsafe(connection.queue.put_nowait, (tool, arguments, future))
        try:
            is_error, text, structured = future.result(timeout + 2)
        except (TimeoutError, concurrent.futures.TimeoutError):
            withdrawn = future.cancel()
            message = f"MCP server {server} did not answer {tool} within {timeout:g} s"
            if not withdrawn and effect.has_side_effect:
                message += "; the request was sent, so whether it took effect is unknown"
            return _failure(server, tool, message, "timeout")
        except Exception as error:
            return _failure(server, tool, f"MCP call {server}/{tool} failed: {error}", "transport")
        if is_error:
            return _failure(server, tool, f"MCP tool {server}/{tool} returned an error: {text}", "tool")
        streams = {"content": text}
        if structured is not None:
            streams["structured"] = json.dumps(structured, ensure_ascii=False)
        return Outcome(True, {"server": server, "tool": tool}, streams)

    def runtime_tools(self, policy: Policy) -> tuple[list[Tool], dict[str, str]]:
        """Wrap the remote tools the policy grants; return them and, for every other tool, why it is withheld.

        A tool the server itself marks as not read-only is withheld when the policy grants it only as a read,
        so a misfiled grant cannot let a write pass the read rules of safe mode.
        """
        offered: list[Tool] = []
        withheld: dict[str, str] = {}
        for remote in self.remote_tools():
            effect = policy.tool_effect(remote.qualified)
            if not _FUNCTION_NAME.fullmatch(remote.qualified):
                withheld[remote.qualified] = "name is not a valid function name for the model"
            elif effect is None:
                withheld[remote.qualified] = "not granted by policy"
            elif effect is Effect.READ and remote.read_only is False:
                withheld[remote.qualified] = "granted as read, but the server says the tool is not read-only"
            else:
                offered.append(self._wrap(remote, effect))
        return offered, withheld

    def close(self) -> None:
        """Stop every session and wait for its transport to shut down before stopping the loop."""
        for name in list(self._connections):
            self.disconnect(name)
        for task in self._retired:
            try:
                task.result(timeout=_SHUTDOWN_SECONDS)
            except concurrent.futures.TimeoutError:
                task.cancel()
            except BaseException:
                continue
        with contextlib.suppress(BaseException):
            asyncio.run_coroutine_threadsafe(_drain(), self._loop).result(_SHUTDOWN_SECONDS + 1)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=_SHUTDOWN_SECONDS)

    def _wrap(self, remote: RemoteTool, effect: Effect) -> Tool:
        return Tool(
            name=remote.qualified,
            description=f"[MCP server {remote.server}] {remote.description}".strip(),
            parameters=remote.schema,
            effect=effect,
            retryable=effect is Effect.READ,
            metered=True,
            execute=lambda arguments, limit: self.call(remote.server, remote.name, arguments, effect).clip(limit),
            act=lambda arguments: Action(effect, tool=remote.qualified),
            origin=(remote.server, remote.name),
        )

    async def _serve(self, connection: _Connection) -> None:
        config = connection.config
        try:
            async with contextlib.AsyncExitStack() as stack:
                streams = await stack.enter_async_context(self._transport(config, stack))
                session = await stack.enter_async_context(ClientSession(*streams[:2]))
                await asyncio.wait_for(session.initialize(), config.startup_seconds)
                connection.tools = await asyncio.wait_for(_list_tools(session, config.name), config.startup_seconds)
                connection.queue = asyncio.Queue()
                connection.state = ServerState.READY
                connection.ready.set()
                await self._dispatch(session, connection)
        except BaseException as error:
            if connection.state is not ServerState.STOPPED:
                connection.error = _describe(error) or "server closed the connection"
                connection.state = ServerState.FAILED
                connection.ready.set()
                if connection.queue is not None:
                    self._notify("mcp_error", {"server": config.name, "stage": "session", "error": connection.error})
                    self._fail_pending(connection, connection.error)
            if isinstance(error, asyncio.CancelledError | KeyboardInterrupt | SystemExit):
                raise

    async def _dispatch(self, session: ClientSession, connection: _Connection) -> None:
        timeout = connection.config.timeout_seconds
        while True:
            request = await connection.queue.get()
            if request is _STOP:
                return
            tool, arguments, future = request
            if not future.set_running_or_notify_cancel():
                continue
            try:
                result = await asyncio.wait_for(session.call_tool(tool, arguments), timeout)
                text = "\n".join(_text(block) for block in result.content)
                future.set_result((bool(result.is_error), text, result.structured_content))
            except TimeoutError:
                future.set_exception(TimeoutError(f"no answer within {timeout:g} s"))
            except Exception as error:
                future.set_exception(error)

    def _fail_pending(self, connection: _Connection, reason: str) -> None:
        while not connection.queue.empty():
            request = connection.queue.get_nowait()
            if request is not _STOP and request[2].set_running_or_notify_cancel():
                request[2].set_exception(ConnectionError(reason))

    def _transport(self, config: ServerConfig, stack: contextlib.AsyncExitStack) -> Any:
        if config.transport == "http":
            return streamable_http_client(config.url)
        errlog = self._errlog(config.name, stack)
        home = (self._logs.parent if self._logs else Path(tempfile.gettempdir())) / "mcp-home" / config.name
        home.mkdir(parents=True, exist_ok=True)
        environment = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(home),
            "USER": "mcp",
            "LOGNAME": "mcp",
            "SHELL": "/bin/sh",
            "TERM": "dumb",
            **config.env,
        }
        parameters = StdioServerParameters(
            command=config.command, args=list(config.args), env=environment, cwd=config.cwd
        )
        return stdio_client(parameters, errlog=errlog)

    def _errlog(self, name: str, stack: contextlib.AsyncExitStack) -> Any:
        if self._logs is None:
            return stack.enter_context(Path(os.devnull).open("w"))
        self._logs.mkdir(parents=True, exist_ok=True)
        return stack.enter_context((self._logs / f"{name}.log").open("a", encoding="utf-8"))


async def _drain() -> None:
    """Wait for every other task on the loop, including cancelled transports, to finish their cleanup."""
    pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    if pending:
        await asyncio.wait(pending, timeout=_SHUTDOWN_SECONDS)


def _status(connection: _Connection) -> ServerStatus:
    config = connection.config
    return ServerStatus(
        config.name, config.transport, config.describe(), connection.state, connection.error, connection.tools
    )


async def _list_tools(session: ClientSession, server: str) -> tuple[RemoteTool, ...]:
    tools: list[RemoteTool] = []
    cursor = None
    while True:
        params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
        listing = await session.list_tools(params=params)
        for tool in listing.tools:
            annotations = tool.annotations
            read_only = annotations.read_only_hint if annotations is not None else None
            tools.append(RemoteTool(server, tool.name, tool.description or "", _schema(tool.input_schema), read_only))
        cursor = listing.next_cursor
        if not cursor:
            return tuple(tools)


def _failure(server: str, tool: str, message: str, kind: str) -> Outcome:
    outcome = Outcome.failure(message)
    return Outcome(
        outcome.ok,
        {**outcome.fields, "server": server, "tool": tool},
        notes=(("mcp_error", {"server": server, "tool": tool, "kind": kind, "error": message}),),
    )


def _schema(raw: Any) -> dict[str, Any]:
    schema = dict(raw or {})
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    return schema


def _text(block: Any) -> str:
    text = getattr(block, "text", None)
    return text if isinstance(text, str) else json.dumps(block.model_dump(mode="json"), ensure_ascii=False)


def _describe(error: BaseException) -> str:
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(_describe(inner) for inner in error.exceptions)
    if isinstance(error, TimeoutError):
        return "timed out"
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
