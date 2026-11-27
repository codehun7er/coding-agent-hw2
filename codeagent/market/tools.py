import json
from typing import Any

from ..policy import Action, Effect
from ..schema import object_schema
from ..tools import Outcome, Tool, ToolFailure
from .catalog import MarketError
from .updater import Market

SEARCH_SKILLS = "search_skills"
INSTALL_SKILL = "install_skill"


def market_tools(market: Market) -> list[Tool]:
    """Tools that let the model find and install marketplace skills; both must be granted by the policy."""

    def search(arguments: dict[str, Any], limit: int) -> Outcome:
        found = market.search(arguments.get("query", ""))
        return Outcome(True, {"count": len(found)}, {"skills": json.dumps(found, ensure_ascii=False)}).clip(limit)

    def install(arguments: dict[str, Any], limit: int) -> Outcome:
        try:
            record = market.install(arguments["name"], arguments.get("source"), actor="agent")
        except MarketError as error:
            raise ToolFailure(str(error)) from None
        fields = {
            "name": record.name,
            "version": record.version,
            "source": record.source,
            "next": "the skill is in the catalog from the next message on",
        }
        return Outcome(True, fields)

    return [
        Tool(
            name=SEARCH_SKILLS,
            description="Search the configured skill marketplaces for skills that are not installed yet.",
            parameters=object_schema({"query": {"type": "string", "description": "Words to look for"}}, ("query",)),
            effect=Effect.READ,
            retryable=True,
            metered=True,
            execute=search,
            act=lambda arguments: Action(Effect.READ, tool=SEARCH_SKILLS),
        ),
        Tool(
            name=INSTALL_SKILL,
            description="Install one skill from a marketplace by name; it is validated and pinned by content hash.",
            parameters=object_schema(
                {"name": {"type": "string", "minLength": 1}, "source": {"type": "string", "minLength": 1}}, ("name",)
            ),
            effect=Effect.WRITE,
            retryable=False,
            metered=False,
            execute=install,
            act=lambda arguments: Action(Effect.WRITE, tool=INSTALL_SKILL),
        ),
    ]
