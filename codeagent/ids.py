import secrets
from datetime import datetime


def new_id(prefix: str) -> str:
    """A sortable id such as `r20261127-203000-1a2b3c`: prefix, local time, random suffix."""
    return f"{prefix}{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
