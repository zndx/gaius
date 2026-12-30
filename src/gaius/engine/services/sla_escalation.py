"""How far a surface has missed its SLA.

Age is measured from the last surface that met the SLA. A calendar
boundary — Monday, a new publish slot — does not zero that age.
Hours use the supervision Fibonacci ladder. Past 34 hours the ladder
continues in Fibonacci days, so a multi-week breach keeps climbing.
"""

from __future__ import annotations

FIB_HOURS: tuple[int, ...] = (0, 1, 1, 2, 3, 5, 8, 13, 21, 34)
# Continues after the hour ladder. 1 day is the first day-step, not a reset.
FIB_DAYS: tuple[int, ...] = (2, 3, 5, 8, 13, 21, 34, 55, 89, 144)

_LEVELS: dict[str, int] = {}


def escalation_level(age_hours: float) -> int:
    """Deepest Fibonacci step ``age_hours`` has crossed. 0 is on time."""
    if age_hours <= 0:
        return 0
    if age_hours <= FIB_HOURS[-1]:
        level = 0
        for i, bound in enumerate(FIB_HOURS):
            if age_hours >= bound:
                level = i
        return level
    age_days = age_hours / 24.0
    level = len(FIB_HOURS) - 1
    for bound in FIB_DAYS:
        if age_days >= bound:
            level += 1
    return level


def priority_boost(level: int) -> int:
    """Extra priority per step so a long breach outranks a trivial flow."""
    return max(0, int(level)) * 10


def note_breach(name: str, level: int) -> None:
    """Remember the live escalation for ``name`` until the next observation."""
    _LEVELS[str(name)] = max(0, int(level))


def level_for(name: str) -> int:
    return _LEVELS.get(str(name), 0)
