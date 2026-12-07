"""Date capability: strict proleptic Gregorian YYYY-MM-DD / YYYYMMDD parsing and closed intervals.

Never consults the machine clock – callers always pass the task ``review_date``.
"""
import datetime as _dt
import re

VERSION = "dates-1.0"


class DateResult:
    __slots__ = ("raw", "date", "status")

    def __init__(self, raw, date, status):
        self.raw, self.date, self.status = raw, date, status  # status: valid|invalid|missing

    @property
    def valid(self):
        return self.status == "valid"

    def __repr__(self):
        return f"DateResult({self.raw!r},{self.status})"


def parse(raw, compact=False):
    if raw is None:
        return DateResult(None, None, "missing")
    s = str(raw).strip()
    if not s:
        return DateResult(raw, None, "missing")
    pat = r"^(\d{4})(\d{2})(\d{2})$" if compact else r"^(\d{4})-(\d{2})-(\d{2})$"
    m = re.match(pat, s)
    if not m:
        return DateResult(raw, None, "invalid")
    try:
        return DateResult(raw, _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))), "valid")
    except ValueError:
        return DateResult(raw, None, "invalid")


def in_closed(day, start, end):
    return start <= day <= end


def add_days(day, n):
    return day + _dt.timedelta(days=n)
