import argparse
import json
from pathlib import Path

from ..config import load_config, load_environment
from ..console import ConsolePrinter
from .catalog import MarketError
from .service import build_market, gate_results


def register(commands: argparse._SubParsersAction) -> None:
    market = commands.add_parser("market", help="skill marketplaces: check, search, install, rollback")
    actions = market.add_subparsers(required=True, metavar="action")
    check = _action(actions, "check", "check marketplaces now, announce new skills and apply updates", _check)
    check.add_argument("--source", help="only this marketplace")
    _action(actions, "list", "installed skills, their versions and history", _list)
    search = _action(actions, "search", "skills offered by the last check that are not installed", _search)
    search.add_argument("query", nargs="?", default="")
    install = _action(actions, "install", "install a skill that is not installed yet", _install)
    install.add_argument("name")
    install.add_argument("--source")
    rollback = _action(actions, "rollback", "return a skill to the version before the current one", _rollback)
    rollback.add_argument("name")
    _action(actions, "gates", "decisions of the eval gate", _gates)


def _action(actions: argparse._SubParsersAction, name: str, help_text: str, handler) -> argparse.ArgumentParser:
    parser = actions.add_parser(name, help=help_text)
    parser.add_argument("--config", type=Path, default=Path("agent.toml"), help="agent configuration file")
    parser.set_defaults(handler=handler, standalone=True)
    return parser


def format_listing(item: dict) -> str:
    return f"{item['name']} {item['version']} [{item['source']}] {item['description']}"


def format_installed(record) -> str:
    return f"{record.name} {record.version} from {record.source} @ {record.revision[:12]}"


def _market(arguments: argparse.Namespace):
    load_environment(arguments.config)
    config = load_config(arguments.config)
    return config, build_market(config, subscribers=[ConsolePrinter()])


def _check(arguments: argparse.Namespace) -> int:
    _, market = _market(arguments)
    sources = [market.source(arguments.source)] if arguments.source else [s for s in market.sources() if s.check]
    for source in sources:
        result = market.check(source)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _list(arguments: argparse.Namespace) -> int:
    _, market = _market(arguments)
    lock = market.library.lock()
    for name, record in sorted(market.library.installed().items()):
        history = ", ".join(item.version for item in market.library.history(name)) or "-"
        print(f"{format_installed(record)} sha256 {record.sha256[:12]}; earlier: {history}")
    for source in market.sources():
        state = lock.markets.get(source.name, {})
        print(
            f"[{source.name}] check={source.check} auto_update={source.auto_update} gate={source.gate} "
            f"revision={str(state.get('revision', '-'))[:12]} checked_at={state.get('checked_at', 'never')}"
        )
    return 0


def _search(arguments: argparse.Namespace) -> int:
    _, market = _market(arguments)
    for item in market.search(arguments.query):
        print(format_listing(item))
    return 0


def _install(arguments: argparse.Namespace) -> int:
    _, market = _market(arguments)
    try:
        record = market.install(arguments.name, arguments.source)
    except MarketError as error:
        print(f"error: {error}")
        return 2
    print(f"installed {record.name} {record.version} from {record.source} (sha256 {record.sha256[:12]})")
    return 0


def _rollback(arguments: argparse.Namespace) -> int:
    _, market = _market(arguments)
    try:
        restored = market.rollback(arguments.name)
    except MarketError as error:
        print(f"error: {error}")
        return 2
    print(f"{restored.name} is back at {restored.version}")
    return 0


def _gates(arguments: argparse.Namespace) -> int:
    config, _ = _market(arguments)
    for path in gate_results(config):
        print(path.read_text(encoding="utf-8"))
    return 0
