from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..config import AgentConfig, GateMode, MarketSource
from ..policy import ConfigError
from .catalog import Listing, MarketError, Snapshot, read_snapshot
from .library import Installed, Library, now

Emit = Callable[[str, dict[str, Any]], None]


class UpdateOutcome(StrEnum):
    """What happened to a newer version of an installed skill, as recorded in the market journal."""

    ANNOUNCED = "announced"
    INVALID_PACKAGE = "invalid_package"
    UPDATED = "updated"
    PENDING_EVAL = "pending_eval"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    GATE_ERROR = "gate_error"
    STALE = "stale"
    CANCELLED = "cancelled"
    ROLLED_BACK = "rolled_back"


@dataclass(frozen=True)
class Candidate:
    name: str
    old: Installed
    new: Installed
    old_folder: Path
    new_folder: Path


@dataclass(frozen=True)
class GateDecision:
    accept: bool
    reason: str
    report: str = ""


Gate = Callable[[Candidate], GateDecision]


class Market:
    """Marketplace checks, installs, updates and rollbacks for the configured sources.

    A source with `check` off is never read. With `auto_update` off, a newer version of an installed skill is
    only announced. With `auto_update` on, gate `none` installs it at once and gate `eval` stages it and lets the
    gate accept or reject it; a market with an `eval` source cannot be built without a gate. A failing
    marketplace or package never touches the skills that are already installed.
    """

    def __init__(self, config: AgentConfig, emit: Emit, gate: Gate | None = None) -> None:
        gated = [source.name for source in config.markets if source.gate == GateMode.EVAL]
        if gated and gate is None:
            raise ConfigError(f"sources {', '.join(gated)} use gate = 'eval' but no eval gate was given")
        self.config = config
        self.library = Library(config.installed_skills)
        self._emit = emit
        self._gate = gate
        self._cache = config.state / "market-cache"
        self._stopped = False

    def stop(self) -> None:
        """Stop applying updates. Taken under the library lock, so once this returns no activation can follow."""
        with self.library.mutation():
            self._stopped = True

    def note(self, kind: str, data: dict[str, Any]) -> None:
        self._emit(kind, data)

    def sources(self) -> tuple[MarketSource, ...]:
        return self.config.markets

    def source(self, name: str) -> MarketSource:
        for source in self.config.markets:
            if source.name == name:
                return source
        raise MarketError(f"unknown marketplace {name}")

    def due(self, moment: datetime | None = None) -> list[MarketSource]:
        """Sources whose check is enabled and whose last check is older than their interval."""
        moment = moment or datetime.now(UTC)
        markets = self.library.lock().markets
        due = []
        for source in self.config.markets:
            checked = markets.get(source.name, {}).get("checked_at")
            interval = timedelta(minutes=source.interval_minutes)
            if source.check and (not checked or moment - datetime.fromisoformat(checked) >= interval):
                due.append(source)
        return due

    def check_all(self, *, only_due: bool = False) -> list[dict[str, Any]]:
        results = []
        for source in self.due() if only_due else [source for source in self.config.markets if source.check]:
            if self._stopped:
                break
            results.append(self.check(source))
        return results

    def check(self, source: MarketSource) -> dict[str, Any]:
        checked_at = now()
        previous = self.library.lock().markets.get(source.name, {})
        try:
            snapshot = read_snapshot(source.name, self._location(source), self._cache)
        except MarketError as error:
            result = {
                "source": source.name,
                "checked_at": checked_at,
                "result": "error",
                "error": str(error),
                "old_revision": previous.get("revision"),
                "new_revision": None,
            }
            self._emit("market_check", result)
            self._emit("market_error", {"source": source.name, "stage": "read", "error": str(error)})
            return result
        installed = self.library.installed()
        known = set(previous.get("known", []))
        fresh = [item for item in snapshot.listings if item.name not in known and item.name not in installed]
        for listing in fresh:
            self._emit(
                "market_notice",
                {
                    "kind": "new_skill",
                    "source": source.name,
                    "name": listing.name,
                    "version": listing.version,
                    "message": f"new skill in {source.name}: {listing.name} {listing.version} - {listing.description}",
                },
            )
        rejected = dict(previous.get("rejected", {}))
        updates = [
            (installed[listing.name], listing)
            for listing in snapshot.listings
            if listing.name in installed
            and installed[listing.name].source == source.name
            and _upgrade(installed[listing.name], listing)
            and not _matches(rejected.get(listing.name), listing)
            and not _matches(self.library.held(listing.name), listing)
        ]
        outcomes = [self._update(source, snapshot, current, listing, rejected) for current, listing in updates]
        self.library.update_market(
            source.name,
            {
                "revision": snapshot.revision,
                "checked_at": checked_at,
                "known": sorted(listing.name for listing in snapshot.listings),
                "listings": [listing.to_dict() for listing in snapshot.listings],
                "rejected": rejected,
            },
        )
        result = {
            "source": source.name,
            "checked_at": checked_at,
            "result": "ok",
            "old_revision": previous.get("revision"),
            "new_revision": snapshot.revision,
            "new_skills": [listing.name for listing in fresh],
            "updates": [
                {"name": current.name, "from": current.version, "to": listing.version, "outcome": outcome.value}
                for (current, listing), outcome in zip(updates, outcomes, strict=True)
            ],
        }
        self._emit("market_check", result)
        return result

    def search(self, query: str) -> list[dict[str, Any]]:
        """Catalog entries from the last checks that are not installed and match every word of the query."""
        words = query.lower().split()
        installed = self.library.installed()
        found = []
        for source, state in self.library.lock().markets.items():
            for item in state.get("listings", []):
                text = f"{item['name']} {item['description']}".lower()
                if item["name"] not in installed and all(word in text for word in words):
                    found.append({**item, "source": source})
        return found

    def install(self, name: str, source_name: str | None = None, *, actor: str = "user") -> Installed:
        """Install a skill that is not installed yet; newer versions of installed ones arrive only through `check`."""
        current = self.library.get(name)
        if current is not None:
            raise MarketError(
                f"{name} {current.version} is already installed; newer versions come through the market check "
                "and its update rules"
            )
        sources = [self.source(source_name)] if source_name else list(self.config.markets)
        for source in sources:
            snapshot = read_snapshot(source.name, self._location(source), self._cache)
            listing = snapshot.get(name)
            if listing is None:
                continue
            record = self.library.install(snapshot, listing)
            self._emit("skill_installed", {**asdict(record), "actor": actor})
            return record
        raise MarketError(f"no configured marketplace offers {name}")

    def rollback(self, name: str) -> Installed:
        restored, removed = self.library.rollback(name)
        self._emit(
            "skill_rolled_back",
            {
                "name": name,
                "from_version": removed.version,
                "from_sha256": removed.sha256,
                "to_version": restored.version,
                "to_sha256": restored.sha256,
                "outcome": UpdateOutcome.ROLLED_BACK.value,
            },
        )
        return restored

    def _update(
        self, source: MarketSource, snapshot: Snapshot, current: Installed, listing: Listing, rejected: dict[str, str]
    ) -> UpdateOutcome:
        if not source.auto_update:
            self._emit(
                "market_notice",
                {
                    "kind": "update_available",
                    "source": source.name,
                    "name": current.name,
                    "message": f"update available: {current.name} {current.version} -> "
                    f"{listing.version} (auto-update is off for {source.name})",
                },
            )
            return UpdateOutcome.ANNOUNCED
        try:
            record = self.library.stage(snapshot, listing)
        except MarketError as error:
            self._emit(
                "market_error",
                {
                    "source": source.name,
                    "stage": "package",
                    "name": listing.name,
                    "version": listing.version,
                    "error": str(error),
                },
            )
            return UpdateOutcome.INVALID_PACKAGE
        if source.gate == GateMode.EVAL:
            return self._gated(current, record, rejected)
        outcome, _ = self._activate(current, record)
        if outcome is not UpdateOutcome.ACCEPTED:
            return outcome
        self._emit(
            "skill_updated",
            {
                "name": record.name,
                "old_version": current.version,
                "new_version": record.version,
                "old_sha256": current.sha256,
                "new_sha256": record.sha256,
                "old_revision": current.revision,
                "new_revision": record.revision,
            },
        )
        return UpdateOutcome.UPDATED

    def _activate(self, current: Installed, record: Installed) -> tuple[UpdateOutcome, str]:
        """Apply an update both paths agreed on: cancelled once stopped, stale if the active version moved."""
        try:
            if not self.library.activate(record, expected=current, permitted=lambda: not self._stopped):
                return UpdateOutcome.CANCELLED, "the market was stopped before the update was applied"
        except MarketError as error:
            self._emit(
                "market_error", {"source": record.source, "stage": "activate", "name": record.name, "error": str(error)}
            )
            return UpdateOutcome.STALE, str(error)
        return UpdateOutcome.ACCEPTED, ""

    def _gated(self, current: Installed, record: Installed, rejected: dict[str, str]) -> UpdateOutcome:
        candidate = Candidate(
            record.name, current, record, current.folder(self.library.root), record.folder(self.library.root)
        )
        self._emit(
            "update_candidate",
            {
                "name": record.name,
                "old_version": current.version,
                "new_version": record.version,
                "outcome": UpdateOutcome.PENDING_EVAL.value,
            },
        )
        try:
            decision = self._gate(candidate)
        except Exception as error:
            decision, outcome = GateDecision(False, f"the gate failed: {error}"), UpdateOutcome.GATE_ERROR
        else:
            outcome = UpdateOutcome.ACCEPTED if decision.accept else UpdateOutcome.REJECTED
        if outcome is UpdateOutcome.ACCEPTED:
            outcome, problem = self._activate(current, record)
            if problem:
                decision = GateDecision(False, problem, decision.report)
        if outcome is UpdateOutcome.REJECTED:
            rejected[record.name] = record.identity
        self._emit(
            "update_decided",
            {
                "name": record.name,
                "old_version": current.version,
                "new_version": record.version,
                "outcome": outcome.value,
                "reason": decision.reason,
                "report": decision.report,
            },
        )
        return outcome

    def _location(self, source: MarketSource) -> str:
        if "://" in source.location or source.location.startswith("git@"):
            return source.location
        path = Path(source.location)
        return str(path if path.is_absolute() else self.config.root / path)


def _upgrade(current: Installed, listing: Listing) -> bool:
    """A listing replaces the installed copy when its version is higher, or the same version was republished."""
    new, old = _version_key(listing.version), _version_key(current.version)
    return new > old or (new == old and bool(listing.sha256) and listing.sha256 != current.sha256)


def _version_key(version: str) -> tuple[tuple[int, ...], int, tuple[tuple[int, int | str], ...]]:
    """Semantic-version order: numbers compare as numbers, 1.1.0-rc.2 < 1.1.0-rc.10 < 1.1.0, build metadata ignored."""
    version = version.split("+", 1)[0]
    core, _, prerelease = version.partition("-")
    identifiers = tuple((0, int(part)) if part.isdigit() else (1, part) for part in prerelease.split(".") if part)
    return tuple(int(part) for part in core.split(".")), 0 if prerelease else 1, identifiers


def _matches(identity: str | None, listing: Listing) -> bool:
    """Whether a recorded `version:sha256` names this listing; a catalog without a hash matches by version."""
    if not identity:
        return False
    version, _, digest = identity.partition(":")
    return version == listing.version and (not listing.sha256 or digest == listing.sha256)
