"""Only dedicated mounted secrets can authorise a metered provider.

Do not pick up an arbitrary key from the caller's environment or a project .env.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat

_DIRECTORY = Path("/run/nexus-secrets")
_ALLOWED = frozenset({
    "BROWSERBASE_API_KEY", "BROWSERBASE_FREE_ONLY", "FIRECRAWL_API_KEY", "FIRECRAWL_FREE_ONLY",
})


def setting(name: str) -> str:
    """Fail closed on missing, oversized, writable-by-others or symlinked keys."""
    if name not in _ALLOWED:
        return ""
    try:
        fd = os.open(_DIRECTORY / name.lower(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            record = os.fstat(stream.fileno())
            if (not stat.S_ISREG(record.st_mode) or record.st_uid != os.geteuid()
                    or record.st_mode & 0o077 or record.st_size > 4096):
                return ""
            data = stream.read(4097).strip()
            if len(data) > 4096 or not data or not all(33 <= b <= 126 for b in data):
                return ""
            return data.decode("ascii")
    except OSError:
        return ""
