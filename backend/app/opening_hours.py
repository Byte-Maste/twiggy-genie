# Opening hours in Indian time (IST), including late-night windows that cross midnight (18:00-02:00).

from datetime import datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving


# The current time in India.
def now_ist() -> datetime:
    return datetime.now(IST)


# "10:00-23:00" -> (10:00, 23:00)
def parse_hours(open_hours: str) -> tuple[time, time]:
    start, end = open_hours.split("-")
    return time.fromisoformat(start.strip()), time.fromisoformat(end.strip())


# Is `when` inside the window? A window like 18:00-02:00 wraps past midnight.
def within_hours(open_hours: str, when: datetime) -> bool:
    start, end = parse_hours(open_hours)
    t = when.astimezone(IST).time()
    if start <= end:
        return start <= t < end
    return t >= start or t < end


# The next time the restaurant opens, at or after `when`.
def next_opening(open_hours: str, when: datetime) -> datetime:
    start, _ = parse_hours(open_hours)
    local = when.astimezone(IST)
    candidate = local.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
    if candidate < local:
        candidate += timedelta(days=1)
    return candidate


# is_open=false always means closed. The hours are checked only when ENFORCE_HOURS is on.
def is_open_now(is_open: bool, open_hours: str, when: datetime, enforce_hours: bool) -> bool:
    if not is_open:
        return False
    return within_hours(open_hours, when) if enforce_hours else True
