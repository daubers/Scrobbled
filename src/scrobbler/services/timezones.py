"""IANA timezone names: validating user input, and resolving a stored one safely."""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def is_valid(name: str) -> bool:
    """For validating user input, where a bad name is an error to report."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def resolve(name: str) -> ZoneInfo:
    """A stored timezone setting, or UTC for anything that isn't a valid IANA name, so a
    stale or bad value on one account can never crash a task that covers every user."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")
