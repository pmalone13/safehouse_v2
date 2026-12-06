"""Hand-rolled standard 5-field cron expression parser + matcher --
ported verbatim from bayhouse's own rules/cron.py (fully self-contained,
no bayhouse-specific dependencies, already proven in production there).
minute hour day-of-month month day-of-week, supporting *, comma-lists
(1,15,30), ranges (1-5), and steps (*/15, 1-30/5).

Day-of-month and day-of-week use the STANDARD cron quirk: if BOTH fields
are restricted (not '*'), a date matching EITHER one is due -- kept
intentionally for familiarity, not "fixed."
"""
from datetime import datetime, timedelta

FIELD_ORDER = ("minute", "hour", "day_of_month", "month", "day_of_week")
FIELD_RANGES = {
    "minute": (0, 59),
    "hour": (0, 23),
    "day_of_month": (1, 31),
    "month": (1, 12),
    "day_of_week": (0, 6),  # 0 = Sunday, standard cron convention
}


class CronParseError(ValueError):
    """Raised for any malformed cron_expression -- validated at entry
    draft time, never silently accepted and then failing to match (or
    matching everything) at fire time."""


def _parse_field(token: str, field_name: str) -> set:
    lo, hi = FIELD_RANGES[field_name]
    values = set()
    for part in token.split(","):
        part = part.strip()
        if not part:
            raise CronParseError(f"{field_name}: empty value in {token!r}")
        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            try:
                step = int(step_str)
            except ValueError:
                raise CronParseError(f"{field_name}: invalid step {step_str!r} in {part!r}")
            if step <= 0:
                raise CronParseError(f"{field_name}: step must be positive, got {step!r} in {part!r}")
        else:
            base = part
        if base == "*":
            range_lo, range_hi = lo, hi
        elif "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2:
                raise CronParseError(f"{field_name}: invalid range {base!r}")
            try:
                range_lo, range_hi = int(bounds[0]), int(bounds[1])
            except ValueError:
                raise CronParseError(f"{field_name}: invalid range {base!r}")
            if range_lo > range_hi:
                raise CronParseError(f"{field_name}: range start > end in {base!r}")
        else:
            try:
                range_lo = range_hi = int(base)
            except ValueError:
                raise CronParseError(f"{field_name}: invalid value {base!r}")
        if range_lo < lo or range_hi > hi:
            raise CronParseError(f"{field_name}: value out of range [{lo},{hi}] in {part!r}")
        values.update(range(range_lo, range_hi + 1, step))
    return values


def parse_cron(expr: str) -> dict:
    """expr -> {'minute': set[int], 'hour': set[int], 'day_of_month': set[int],
    'month': set[int], 'day_of_week': set[int]}. Raises CronParseError with a
    specific field name + reason on anything malformed."""
    if not expr or not expr.strip():
        raise CronParseError("cron expression is empty")
    tokens = expr.strip().split()
    if len(tokens) != 5:
        raise CronParseError(
            f"expected 5 fields (minute hour day-of-month month day-of-week), got {len(tokens)} in {expr!r}"
        )
    parsed = {}
    for field_name, token in zip(FIELD_ORDER, tokens):
        parsed[field_name] = _parse_field(token, field_name)
    parsed["_dom_restricted"] = tokens[2] != "*"
    parsed["_dow_restricted"] = tokens[4] != "*"
    return parsed


def is_due(parsed: dict, when: datetime) -> bool:
    """True iff `when` (local time, matching this app's other schedulers)
    matches the parsed cron expression. day-of-month and day-of-week are
    OR'd together when both are restricted (standard cron quirk)."""
    if when.minute not in parsed["minute"]:
        return False
    if when.hour not in parsed["hour"]:
        return False
    if when.month not in parsed["month"]:
        return False
    cron_weekday = (when.weekday() + 1) % 7
    dom_ok = when.day in parsed["day_of_month"]
    dow_ok = cron_weekday in parsed["day_of_week"]
    if parsed["_dom_restricted"] and parsed["_dow_restricted"]:
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def is_due_now(parsed: dict, now: datetime, last_fired_at: str = None) -> bool:
    """The only function the scheduler needs. Truncates both `now` and
    `last_fired_at` to the minute and requires the last fire to be
    strictly before now's minute -- directly answers "does this minute
    match AND have we not already fired in it." Deliberately does NOT
    catch up on missed fires: due during downtime is silently skipped,
    not deferred."""
    if not is_due(parsed, now):
        return False
    if last_fired_at is None:
        return True
    last = datetime.fromisoformat(last_fired_at)
    if last.tzinfo is not None and now.tzinfo is None:
        now = now.replace(tzinfo=last.tzinfo)
    elif last.tzinfo is None and now.tzinfo is not None:
        last = last.replace(tzinfo=now.tzinfo)
    return last.replace(second=0, microsecond=0) < now.replace(second=0, microsecond=0)


def next_due_after(parsed: dict, after: datetime, max_minutes: int = 366 * 24 * 60) -> datetime:
    """Smallest matching minute strictly after `after`. Preview-only --
    never used by the scheduler itself, which only ever needs is_due_now()."""
    candidate = (after + timedelta(minutes=1)).replace(second=0, microsecond=0)
    for _ in range(max_minutes):
        if is_due(parsed, candidate):
            return candidate
        candidate += timedelta(minutes=1)
    raise CronParseError("no matching time found within the search window -- expression may be unsatisfiable")
