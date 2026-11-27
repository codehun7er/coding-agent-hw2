import argparse

LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def loopback_host(value: str) -> str:
    """argparse type for `--host`: the UI serves privileged endpoints, so it binds to loopback only."""
    if value.strip("[]").lower() not in LOOPBACK_NAMES:
        raise argparse.ArgumentTypeError(
            f"{value} is not a loopback address; the UI only binds to {', '.join(sorted(LOOPBACK_NAMES))}"
        )
    return value.strip("[]")


def host_name(authority: str) -> str | None:
    """The host part of a Host header or URL authority, or None when it is malformed."""
    authority = authority.strip().lower()
    if authority.startswith("["):
        name, bracket, rest = authority[1:].partition("]")
        if not bracket or (rest and not _port(rest)):
            return None
        return name
    name, colon, port = authority.partition(":")
    if colon and not port.isdigit():
        return None
    return name or None


def _port(rest: str) -> bool:
    return rest.startswith(":") and rest[1:].isdigit()
