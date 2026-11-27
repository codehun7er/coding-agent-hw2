from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Coverage(StrEnum):
    """How much of the token usage the provider reported: all of it, some of it, or none."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Usage:
    """Tokens of one model response as the usage API reported them; None means the provider did not say.

    `cached_input_tokens` is the part of `input_tokens` served from the prompt cache, never added on top of it.
    """

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None

    @classmethod
    def from_api(cls, raw: Any) -> "Usage":
        if raw is None:
            return cls()
        details = getattr(raw, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", None) if details is not None else None
        return cls(getattr(raw, "prompt_tokens", None), getattr(raw, "completion_tokens", None), cached)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "Usage":
        raw = raw or {}
        return cls(raw.get("input_tokens"), raw.get("output_tokens"), raw.get("cached_input_tokens"))

    @property
    def coverage(self) -> Coverage:
        known = [value is not None for value in (self.input_tokens, self.output_tokens)]
        if all(known):
            return Coverage.COMPLETE
        return Coverage.PARTIAL if any(known) else Coverage.UNKNOWN

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "coverage": self.coverage.value,
        }


@dataclass(frozen=True)
class Tally:
    """Usage summed over many requests, remembering how many reported nothing or only part.

    A failed request counts as a response with unknown usage. With anything unknown the sums are lower bounds.
    """

    responses: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    unknown: int = 0
    partial: int = 0
    cached_reported: int = 0
    input_reported: int = 0
    output_reported: int = 0

    @classmethod
    def of(cls, usages: Iterable[Usage]) -> "Tally":
        tally = cls()
        for usage in usages:
            tally = tally.add(usage)
        return tally

    def add(self, usage: Usage) -> "Tally":
        coverage = usage.coverage
        return Tally(
            responses=self.responses + 1,
            input_tokens=self.input_tokens + (usage.input_tokens or 0),
            output_tokens=self.output_tokens + (usage.output_tokens or 0),
            cached_input_tokens=self.cached_input_tokens + (usage.cached_input_tokens or 0),
            unknown=self.unknown + (coverage is Coverage.UNKNOWN),
            partial=self.partial + (coverage is Coverage.PARTIAL),
            cached_reported=self.cached_reported + (usage.cached_input_tokens is not None),
            input_reported=self.input_reported + (usage.input_tokens is not None),
            output_reported=self.output_reported + (usage.output_tokens is not None),
        )

    @property
    def coverage(self) -> Coverage:
        if self.responses == 0 or self.unknown == self.responses:
            return Coverage.UNKNOWN
        return Coverage.COMPLETE if self.unknown == 0 and self.partial == 0 else Coverage.PARTIAL

    def describe(self) -> str:
        if self.coverage is Coverage.UNKNOWN:
            return f"requests: {self.responses}; tokens: unknown"
        if not self.cached_reported:
            cached = " (cached unknown)"
        elif self.cached_reported < self.responses:
            cached = f" (cached at least {self.cached_input_tokens}, not reported by every request)"
        else:
            cached = f" (cached {self.cached_input_tokens})"
        output = self.output_tokens if self.output_reported else "unknown"
        text = f"requests: {self.responses}; input tokens: {self.input_tokens if self.input_reported else 'unknown'}"
        text += f"{cached}; output tokens: {output}"
        if self.coverage is Coverage.PARTIAL:
            text += (
                f"; incomplete: {self.unknown + self.partial} of {self.responses} requests lack usage, "
                "totals are lower bounds"
            )
        return text

    def to_dict(self) -> dict[str, Any]:
        return {
            "responses": self.responses,
            "input_tokens": self.input_tokens if self.input_reported else None,
            "output_tokens": self.output_tokens if self.output_reported else None,
            "cached_input_tokens": self.cached_input_tokens if self.cached_reported else None,
            "cached_complete": self.cached_reported == self.responses,
            "coverage": self.coverage.value,
            "lower_bound": self.coverage is Coverage.PARTIAL,
        }


def estimate_tokens(text: str) -> int:
    """A rough tokenizer-free estimate, about four characters per token, kept apart from reported usage."""
    return (len(text) + 3) // 4
