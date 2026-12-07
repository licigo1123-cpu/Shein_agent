"""Unit capability: exact decimal parsing and only the conversions a rule explicitly allows.

The operator is rule-agnostic: callers pass the allowed unit table from their spec, e.g.
``{"g": 1, "kg": 1000}`` or ``{"mL": 1, "L": 1000}``.
"""
import re
from decimal import Decimal, InvalidOperation

VERSION = "units-1.0"
NUM = r"[-+]?\d+(?:\.\d+)?"


def parse_quantity(text):
    """'0.75 kg' -> (Decimal('0.75'), 'kg'); returns (None, None) when not parseable."""
    if text is None:
        return None, None
    m = re.match(rf"^\s*({NUM})\s*([A-Za-zμ%]+)?\s*$", str(text))
    if not m:
        return None, None
    try:
        return Decimal(m.group(1)), m.group(2)
    except InvalidOperation:
        return None, None


def unit_lookup(unit, table):
    """Case-sensitive first, then case-insensitive for unambiguous unit names."""
    if unit is None:
        return None
    if unit in table:
        return table[unit]
    low = {k.lower(): v for k, v in table.items()}
    return low.get(unit.lower())


def to_base(text, table):
    """Return (value_in_base, status). status: ok|bad_unit|unparseable."""
    v, u = parse_quantity(text)
    if v is None:
        return None, "unparseable"
    f = unit_lookup(u, table)
    if f is None:
        return None, "bad_unit"
    return v * Decimal(str(f)), "ok"


def parse_range(text, table):
    """'20-35 cm' / '200～350 mm' / '20 cm-35 cm' -> (lo, hi, status) in base units."""
    if text is None:
        return None, None, "unparseable"
    t = str(text).replace("～", "-").replace("~", "-").replace("—", "-").replace("–", "-").replace("至", "-")
    m = re.match(rf"^\s*({NUM})\s*([A-Za-z]+)?\s*-\s*({NUM})\s*([A-Za-z]+)?\s*$", t)
    if not m:
        return None, None, "unparseable"
    u1, u2 = m.group(2), m.group(4)
    unit = u2 or u1
    if u1 and u2 and unit_lookup(u1, table) != unit_lookup(u2, table):
        lo, s1 = to_base(m.group(1) + (u1 or ""), table)
        hi, s2 = to_base(m.group(3) + (u2 or ""), table)
        if s1 != "ok" or s2 != "ok":
            return None, None, "bad_unit"
        return lo, hi, "ok"
    f = unit_lookup(unit, table)
    if f is None:
        return None, None, "bad_unit"
    f = Decimal(str(f))
    return Decimal(m.group(1)) * f, Decimal(m.group(3)) * f, "ok"


def percent(text):
    m = re.match(rf"^\s*({NUM})\s*%\s*$", str(text or ""))
    return Decimal(m.group(1)) if m else None
