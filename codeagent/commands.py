import argparse
import json
from collections.abc import Callable
from pathlib import Path

from . import doctor, stats
from .agent import model_name
from .chat import run_chat
from .console import ConsolePrinter
from .evals import cli as eval_cli
from .events import EventLog, read_events
from .market import cli as market_cli
from .market.service import build_market
from .model import OpenAIModel
from .records import Mode, RunStatus
from .sessions import UnknownSession, describe
from .ui import cli as ui_cli
from .workbench import Workbench

Handler = Callable[[argparse.Namespace], int]


def register(commands: argparse._SubParsersAction) -> None:
    """Add the commands that work from agent.toml: chat, ask, stats, sessions, doctor, eval and market."""
    chat = _command(commands, "chat", "talk to the agent in the terminal", _chat)
    chat.add_argument("--session", help="continue a saved session")
    _session_options(chat)

    ask = _command(commands, "ask", "send one message non-interactively and print the outcome", _ask)
    ask.add_argument("message")
    ask.add_argument("--session", help="continue a saved session")
    ask.add_argument(
        "--approve",
        choices=["deny", "all"],
        default="deny",
        help="how to answer approval requests without a person: deny (default) or approve all",
    )
    _session_options(ask)

    report = _command(commands, "stats", "token and call statistics of a session or an events.jsonl file", _stats)
    report.add_argument("target", help="session id or path to events.jsonl")
    report.add_argument("--run", help="only this run")
    report.add_argument("--json", action="store_true")

    _command(commands, "sessions", "list saved sessions", _sessions)
    doctor = _command(commands, "doctor", "analyse a saved session and suggest changes backed by its events", _doctor)
    doctor.add_argument("target", help="session id or path to events.jsonl")
    doctor.add_argument("--llm", action="store_true", help="also ask the model to review the rule findings")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--out", type=Path, help="also save the report to this file")
    eval_cli.register(commands)
    market_cli.register(commands)
    ui_cli.register(commands)


def config_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=Path("agent.toml"), help="agent configuration file")


def events_path(bench: Workbench, target: str) -> Path:
    path = Path(target)
    return path if path.suffix == ".jsonl" else bench.sessions.get(target).events_path


def _owns_journal(bench: Workbench, path: Path, session_id: str) -> bool:
    """Whether `path` is the journal of a session saved in this workbench; only such journals get the doctor's usage."""
    try:
        return bench.sessions.get(session_id).events_path.resolve() == path.resolve()
    except UnknownSession:
        return False


def _command(
    commands: argparse._SubParsersAction, name: str, help_text: str, handler: Handler
) -> argparse.ArgumentParser:
    parser = commands.add_parser(name, help=help_text)
    config_option(parser)
    parser.set_defaults(handler=handler, standalone=True)
    return parser


def _session_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--mode", choices=[mode.value for mode in Mode], help="approval mode for a new session")
    parser.add_argument(
        "--no-skills",
        dest="skills",
        action="store_false",
        default=None,
        help="start the session without the skill catalog and loader",
    )
    parser.add_argument("--no-mcp", dest="mcp", action="store_false", default=True, help="do not start MCP servers")


def _chat(arguments: argparse.Namespace) -> int:
    bench = Workbench.open(arguments.config, mcp=arguments.mcp)
    try:
        if bench.config.markets:
            bench.attach_market(build_market(bench.config, relay=bench.relay))
        mode = Mode(arguments.mode) if arguments.mode else None
        return run_chat(bench, session_id=arguments.session, mode=mode, skills=arguments.skills)
    finally:
        bench.close()


def _ask(arguments: argparse.Namespace) -> int:
    bench = Workbench.open(arguments.config, mcp=arguments.mcp)
    try:
        mode = Mode(arguments.mode) if arguments.mode else None
        session = bench.session(arguments.session, mode=mode, skills_enabled=arguments.skills)
        agent = bench.agent(session, subscribers=[ConsolePrinter()])
        print(f"session {session.id}")
        turn = agent.send(arguments.message)
        while turn.pending is not None:
            turn = agent.decide(turn.run.id, approve=arguments.approve == "all", reason="non-interactive run")
        print(f"run {turn.run.id}: {turn.run.status}")
        print(f"events: {session.events_path}")
        return 0 if turn.run.status is RunStatus.COMPLETED else 1
    finally:
        bench.close()


def _stats(arguments: argparse.Namespace) -> int:
    bench = Workbench.open(arguments.config, mcp=False)
    try:
        computed = stats.compute(read_events(events_path(bench, arguments.target)), run_id=arguments.run)
    finally:
        bench.close()
    print(json.dumps(computed.to_dict(), ensure_ascii=False, indent=2) if arguments.json else stats.render(computed))
    return 0


def _sessions(arguments: argparse.Namespace) -> int:
    bench = Workbench.open(arguments.config, mcp=False)
    try:
        for session in bench.sessions.recent():
            print(describe(session, len(bench.sessions.run_ids(session.id))))
    finally:
        bench.close()
    return 0


def _doctor(arguments: argparse.Namespace) -> int:
    bench = Workbench.open(arguments.config, mcp=False)
    try:
        path = events_path(bench, arguments.target)
        events = read_events(path)
        model = OpenAIModel(model_name(bench.config)) if arguments.llm else None
        owned = bool(events) and _owns_journal(bench, path, events[0].session_id)
        log = EventLog(path, events[0].session_id) if model and owned else None
        report = doctor.examine(events, model=model, log=log)
    finally:
        bench.close()
    text = json.dumps(report.to_dict(), ensure_ascii=False, indent=2) if arguments.json else doctor.render(report)
    if arguments.out:
        arguments.out.parent.mkdir(parents=True, exist_ok=True)
        arguments.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0
