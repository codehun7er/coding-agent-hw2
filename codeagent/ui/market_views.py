import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..config import AgentConfig
from ..events import read_events
from ..market.library import Library
from ..market.service import gates_root, market_journal
from ..skills import discover

_UPDATE_EVENTS = ("update_candidate", "update_decided", "skill_updated", "skill_rolled_back", "skill_installed")
_HISTORY_LIMIT = 200


def skills_view(config: AgentConfig) -> dict[str, Any]:
    """Every skill on disk, market-installed first, with its enabled state and the library's version history."""
    sources = [(config.installed_skills / "active", "market")]
    sources += [(directory, "local") for directory in config.skill_dirs]
    found = discover(sources)
    disabled = set(config.disabled_skills)
    library = Library(config.installed_skills)
    skills = [
        {
            "name": skill.name,
            "version": skill.version,
            "source": skill.source,
            "description": skill.description,
            "enabled": skill.name not in disabled,
            "installed": _installed(library, skill.name),
        }
        for skill in found.skills
    ]
    seen = {skill.name for skill in found.skills}
    skills += [
        {"name": name, "version": None, "source": "unknown", "description": "", "enabled": False, "installed": None}
        for name in sorted(disabled - seen)
    ]
    return {
        "skills": skills,
        "problems": [{"path": str(problem.path), "error": problem.message} for problem in found.problems],
    }


def market_view(config: AgentConfig) -> dict[str, Any]:
    markets = Library(config.installed_skills).lock().markets
    return {
        "gate_suite": str(config.gate_suite),
        "gate_max_token_increase": config.gate_max_token_increase,
        "sources": [
            {
                "name": source.name,
                "location": source.location,
                "check": source.check,
                "auto_update": source.auto_update,
                "gate": source.gate,
                "interval_minutes": source.interval_minutes,
                "revision": markets.get(source.name, {}).get("revision"),
                "checked_at": markets.get(source.name, {}).get("checked_at"),
                "listings": len(markets.get(source.name, {}).get("listings", [])),
                "rejected": markets.get(source.name, {}).get("rejected", {}),
            }
            for source in config.markets
        ],
    }


def updates_view(config: AgentConfig) -> dict[str, Any]:
    """Update candidates and their gate decisions from the market journal, plus every gate run on disk."""
    path = market_journal(config).path
    events = read_events(path) if path is not None and path.exists() else []
    history = [
        {"time": event.time, "type": event.type, **event.data} for event in events if event.type in _UPDATE_EVENTS
    ]
    return {"history": history[-_HISTORY_LIMIT:][::-1], "gates": gate_runs(config)}


def gate_runs(config: AgentConfig) -> list[dict[str, Any]]:
    root = gates_root(config)
    if not root.is_dir():
        return []
    runs = [_gate_run(directory) for directory in sorted(root.iterdir(), reverse=True) if directory.is_dir()]
    return [run for run in runs if run is not None]


def _gate_run(directory: Path) -> dict[str, Any] | None:
    decision = read_json(directory / "decision.json")
    summary = read_json(directory / "summary.json")
    if decision is None and summary is None:
        return None
    return {
        "label": directory.name,
        "decision": decision,
        "decision_md": read_text(directory / "decision.md"),
        "summary": summary,
        "summary_md": read_text(directory / "summary.md"),
    }


def _installed(library: Library, name: str) -> dict[str, Any] | None:
    current = library.get(name)
    if current is None:
        return None
    return {
        "current": asdict(current),
        "history": [asdict(record) for record in library.history(name)],
        "versions": [asdict(record) for record in library.versions(name)],
    }


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None
