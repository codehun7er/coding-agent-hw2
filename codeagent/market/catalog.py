import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CATALOG_FILE = "marketplace.json"
_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_VERSION = re.compile(r"\d+(\.\d+){0,3}([-+][0-9A-Za-z.-]+)?")
_GIT_TIMEOUT = 60


class MarketError(Exception):
    """A marketplace that cannot be read or an entry that cannot be trusted; installed skills stay as they are."""


@dataclass(frozen=True)
class Listing:
    """One skill offered by a marketplace: where its folder is inside the source and which version it claims."""

    name: str
    version: str
    description: str
    path: str
    sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "path": self.path,
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class Snapshot:
    """A marketplace as read at one moment: its revision and listings, plus the local folder holding its files."""

    source: str
    revision: str
    root: Path
    listings: tuple[Listing, ...]

    def get(self, name: str) -> Listing | None:
        return next((listing for listing in self.listings if listing.name == name), None)

    def folder(self, listing: Listing) -> Path:
        folder = (self.root / listing.path).resolve()
        if not folder.is_relative_to(self.root.resolve()):
            raise MarketError(f"{listing.name}: path {listing.path!r} leaves the marketplace")
        return folder


def read_snapshot(source: str, location: str, cache: Path) -> Snapshot:
    """Read a marketplace from a local directory or a git repository; git is cloned or fetched into `cache`.

    Catalog values are only data: paths are confined to the source, and nothing from the catalog is executed.
    """
    if _is_git(location):
        root, revision = _sync_git(location, cache / source)
    else:
        root = Path(location).resolve()
        if not root.is_dir():
            raise MarketError(f"marketplace {source} not found at {location}")
        revision = _git(["rev-parse", "HEAD"], root).strip() if (root / ".git").exists() else ""
    catalog_path = root / CATALOG_FILE
    if catalog_path.is_symlink() or (catalog_path.exists() and not catalog_path.is_file()):
        raise MarketError(f"marketplace {source}: {CATALOG_FILE} must be a regular file")
    try:
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise MarketError(f"marketplace {source} has no readable {CATALOG_FILE}: {error.strerror or error}") from None
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise MarketError(f"marketplace {source}: {CATALOG_FILE} is not valid UTF-8 JSON: {error}") from None
    listings = tuple(_listing(source, item) for item in _items(source, raw))
    revision = revision or "sha256:" + hashlib.sha256(catalog_path.read_bytes()).hexdigest()[:16]
    return Snapshot(source, str(raw.get("revision") or revision), root, listings)


def _items(source: str, raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, dict) or not isinstance(raw.get("skills"), list):
        raise MarketError(f"marketplace {source}: {CATALOG_FILE} needs a 'skills' list")
    return raw["skills"]


def _listing(source: str, item: Any) -> Listing:
    if not isinstance(item, dict):
        raise MarketError(f"marketplace {source}: every skills entry must be an object")
    name, version = str(item.get("name", "")), str(item.get("version", ""))
    if not _NAME.fullmatch(name):
        raise MarketError(f"marketplace {source}: bad skill name {name!r}")
    if not _VERSION.fullmatch(version):
        raise MarketError(f"marketplace {source}: {name} has a bad version {version!r}")
    path = str(item.get("path", ""))
    if not path or Path(path).is_absolute() or ".." in Path(path).parts:
        raise MarketError(f"marketplace {source}: {name} needs a relative path inside the marketplace")
    return Listing(name, version, " ".join(str(item.get("description", "")).split()), path, str(item.get("sha256", "")))


def _is_git(location: str) -> bool:
    return location.startswith(("https://", "git@", "ssh://", "file://")) or location.endswith(".git")


def _sync_git(url: str, checkout: Path) -> tuple[Path, str]:
    """Clone or fast-forward a repository with fixed git arguments; the URL is passed as one argument, never a shell."""
    if (checkout / ".git").is_dir():
        _git(["fetch", "--depth", "1", "origin", "HEAD"], checkout)
        _git(["reset", "--hard", "FETCH_HEAD"], checkout)
    else:
        shutil.rmtree(checkout, ignore_errors=True)
        checkout.parent.mkdir(parents=True, exist_ok=True)
        _git(["clone", "--depth", "1", "--", url, str(checkout)], checkout.parent)
    return checkout, _git(["rev-parse", "HEAD"], checkout).strip()


def _git(arguments: list[str], cwd: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
            check=False,
            env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MarketError(f"git {arguments[0]} failed: {error}") from None
    if completed.returncode != 0:
        raise MarketError(f"git {arguments[0]} failed: {completed.stderr.strip()[:300]}")
    return completed.stdout
