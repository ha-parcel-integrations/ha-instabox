"""One-shot WARNINGs that ask the user to report what this integration has not seen.

WARNING and not INFO/DEBUG on purpose: Home Assistant's default log level hides
those, and nobody reports what they never see. Everything logged through here is
a key, a status or a type, never a value: the payloads carry addresses, and the
account carries tokens.
"""

from __future__ import annotations

import logging
from typing import Any

from .const import NEW_ISSUE_URL

_LOGGER = logging.getLogger(__package__)

# Everything already reported this Home Assistant session.
_warned: set[str] = set()


def warn_once(key: str, message: str, *args: Any) -> bool:
    """Log ``message`` as a WARNING the first time ``key`` comes up.

    Returns whether it was logged, so a caller can skip building a costly
    argument the second time.
    """
    if key in _warned:
        return False
    _warned.add(key)
    # ``message`` is itself the format string; its placeholders take ``args``.
    _LOGGER.warning(message + "\n  Please report it: %s", *args, NEW_ISSUE_URL)  # noqa: G003
    return True


def reset() -> None:
    """Forget what was reported (tests only)."""
    _warned.clear()


# How deep the structure report walks. The deepest known nesting is four; the
# cap stops a self-referential or absurdly nested payload from hanging a log line.
_MAX_STRUCTURE_DEPTH = 6


def describe_structure(value: Any, path: str = "", depth: int = 0) -> list[str]:
    """Return a payload's shape as ``path: type`` lines, **values omitted**.

    A list is described by its first element (the shape is the point, not the
    count), and only the *types* of leaves are reported, so an address, a name
    or a token can never end up in a log a user pastes publicly.
    """
    if depth >= _MAX_STRUCTURE_DEPTH:
        return [f"{path}: … (nested deeper than {_MAX_STRUCTURE_DEPTH})"]
    if isinstance(value, dict):
        if not value:
            return [f"{path}: empty object"]
        lines: list[str] = []
        for key in sorted(value):
            child = f"{path}.{key}" if path else str(key)
            lines += describe_structure(value[key], child, depth + 1)
        return lines
    if isinstance(value, list):
        if not value:
            return [f"{path}[]: empty list"]
        return describe_structure(value[0], f"{path}[]", depth + 1)
    return [f"{path}: {type(value).__name__}"]
