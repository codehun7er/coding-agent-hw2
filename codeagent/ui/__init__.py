"""Local web UI over the same runtime the console uses: a JSON API, one event stream and a static page."""

from .server import create_app

__all__ = ["create_app"]
