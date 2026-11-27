import argparse
from pathlib import Path

from .loopback import loopback_host


def register(commands: argparse._SubParsersAction) -> None:
    """Add `codeagent ui`: the local web UI over the agent configured in agent.toml."""
    ui = commands.add_parser("ui", help="open the local web UI: dialog, approvals, skills, MCP, stats, doctor, evals")
    ui.add_argument("--config", type=Path, default=Path("agent.toml"), help="agent configuration file")
    ui.add_argument(
        "--host", type=loopback_host, default="127.0.0.1", help="loopback address to bind (default 127.0.0.1)"
    )
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-mcp", dest="mcp", action="store_false", default=True, help="do not start MCP servers")
    ui.set_defaults(handler=_serve, standalone=True)


def _serve(arguments: argparse.Namespace) -> int:
    import uvicorn

    from .server import create_app

    app = create_app(arguments.config, mcp=arguments.mcp)
    print(f"codeagent UI on http://{arguments.host}:{arguments.port}  (config {arguments.config.resolve()})")
    uvicorn.run(app, host=arguments.host, port=arguments.port, log_level="warning")
    return 0
