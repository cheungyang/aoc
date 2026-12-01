"""Recurrence rule extraction and next-occurrence date calculation for tasks.

Supports the Obsidian Tasks `🔁` grammar used across the vault:
    every [N] day(s)|week(s)|month(s)|year(s) [on <weekday>]

Rules outside this grammar raise `UnsupportedRecurrenceError` so callers never
silently close a recurring series without creating its successor.
"""
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional, Tuple

from dateutil.relativedelta import relativedelta

RECURRENCE_EMOJI = "🔁"

_COMMENT_REGEX = re.compile(r"%%.*?%%", re.DOTALL)
# Stops at the next task metadata emoji, tag, comment, link, or end of line.
_RECURRENCE_SPAN_REGEX = re.compile(
    r"🔁\s*([^📅⏳🛫✅❌➕🔺⏫🔼🔽⏬🆔⛔🏁#%\[\]\r\n]*)"
)

_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

_UNIT_CANONICAL = {
    "day": "day",
    "days": "day",
    "week": "week",
    "weeks": "week",
    "month": "month",
    "months": "month",
    "year": "year",
    "years": "year",
}

_RULE_GRAMMAR = re.compile(
    r"^every\s+(?:(\d+)\s+)?(days?|weeks?|months?|years?)"
    r"(?:\s+on\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday))?$",
    re.IGNORECASE,
)


class UnsupportedRecurrenceError(ValueError):
    """Raised when a task has a 🔁 marker whose rule this parser does not understand."""


@dataclass(frozen=True)
class RecurrenceRule:
    interval: int
    unit: str  # "day", "week", "month", "year"
    weekday: Optional[int]  # 0=Monday .. 6=Sunday, only with unit="week"
    raw: str  # normalized lowercase rule string


@dataclass(frozen=True)
class ShiftedDates:
    due: Optional[date]
    scheduled: Optional[date]
    start: Optional[date]
    skipped: int


def has_recurrence_marker(text: str) -> bool:
    """Whether `text` contains a `🔁` marker outside `%% ... %%` comments."""
    if not text:
        return False
    return RECURRENCE_EMOJI in _COMMENT_REGEX.sub("", text)


def extract_recurrence(text: str) -> Optional[str]:
    """Extracts the normalized `🔁` rule text (e.g. `'every 3 months'`), or None.

    Strips `%% ... %%` comments first so comment text never leaks into the rule.
    Returns None when no `🔁` marker is present or when `🔁` has no rule text after it.
    """
    if not text:
        return None
    cleaned = _COMMENT_REGEX.sub("", text)
    m = _RECURRENCE_SPAN_REGEX.search(cleaned)
    if not m:
        return None
    normalized = " ".join(m.group(1).split()).lower()
    return normalized or None


def parse_recurrence(rule_text: Optional[str]) -> RecurrenceRule:
    """Parses a recurrence rule string into a `RecurrenceRule`.

    Raises `UnsupportedRecurrenceError` for empty or unrecognized rules.
    """
    normalized = " ".join((rule_text or "").split()).lower()
    if not normalized:
        raise UnsupportedRecurrenceError("Recurrence rule is empty after '🔁'.")

    m = _RULE_GRAMMAR.match(normalized)
    if not m:
        raise UnsupportedRecurrenceError(
            f"Unsupported recurrence rule '{normalized}'. "
            "Supported: 'every [N] day|week|month|year [on <weekday>]'."
        )

    interval = int(m.group(1)) if m.group(1) else 1
    if interval < 1:
        raise UnsupportedRecurrenceError(
            f"Unsupported recurrence rule '{normalized}': interval must be at least 1."
        )

    unit = _UNIT_CANONICAL[m.group(2).lower()]
    weekday_name = m.group(3).lower() if m.group(3) else None
    if weekday_name is not None and unit != "week":
        raise UnsupportedRecurrenceError(
            f"Unsupported recurrence rule '{normalized}': 'on {weekday_name}' is only supported with weekly rules."
        )

    weekday = _WEEKDAYS[weekday_name] if weekday_name is not None else None
    return RecurrenceRule(interval=interval, unit=unit, weekday=weekday, raw=normalized)


def step_date(anchor: date, rule: RecurrenceRule, steps: int = 1) -> date:
    """Computes the `steps`-th occurrence strictly after `anchor` (anchor-based, no month-end drift)."""
    if steps < 1:
        raise ValueError("steps must be >= 1")

    if rule.unit == "day":
        return anchor + timedelta(days=rule.interval * steps)

    if rule.unit == "week":
        if rule.weekday is None:
            return anchor + timedelta(weeks=rule.interval * steps)
        week_monday = anchor - timedelta(days=anchor.weekday())
        in_anchor_week = week_monday + timedelta(days=rule.weekday)
        if in_anchor_week > anchor:
            return in_anchor_week + timedelta(weeks=rule.interval * (steps - 1))
        return in_anchor_week + timedelta(weeks=rule.interval * steps)

    if rule.unit == "month":
        return anchor + relativedelta(months=rule.interval * steps)

    if rule.unit == "year":
        return anchor + relativedelta(years=rule.interval * steps)

    raise UnsupportedRecurrenceError(f"Unsupported recurrence unit '{rule.unit}'.")


def next_occurrence_date(anchor: date, rule: RecurrenceRule, today: date) -> Tuple[date, int]:
    """Advances `anchor` by `rule` at least once, skipping missed occurrences (< `today`).

    Returns `(next_date, skipped_count)`.
    """
    step = 1
    candidate = step_date(anchor, rule, step)
    while candidate < today:
        step += 1
        candidate = step_date(anchor, rule, step)
    return candidate, step - 1


def next_task_dates(
    *,
    due: Optional[date],
    scheduled: Optional[date],
    start: Optional[date],
    rule: RecurrenceRule,
    today: date,
) -> ShiftedDates:
    """Computes the next occurrence's dates.

    Reference date priority: due (📅), else scheduled (⏳), else start (🛫).
    Other present dates shift by the same day delta (`next_ref - old_ref`).
    A dateless recurring task returns all None dates and 0 skipped.
    """
    ref = due or scheduled or start
    if ref is None:
        return ShiftedDates(due=None, scheduled=None, start=None, skipped=0)

    next_ref, skipped = next_occurrence_date(ref, rule, today)
    delta = next_ref - ref
    return ShiftedDates(
        due=(due + delta) if due is not None else None,
        scheduled=(scheduled + delta) if scheduled is not None else None,
        start=(start + delta) if start is not None else None,
        skipped=skipped,
    )
