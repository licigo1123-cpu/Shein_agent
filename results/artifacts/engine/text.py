"""Text normalisation capability (总则 §3).

* nfkc(): Unicode NFKC + strip, keeps internal characters/case.
* model_key(): model comparison key – NFKC, ignore Latin case, ASCII space and ASCII hyphen.
  O/0 and I/1 are *not* merged.
* code_equal(): identifier comparison – NFKC + strip only.
"""
import re
import unicodedata

VERSION = "text-1.0"
COLONS = ("：", ":")


def nfkc(s):
    if s is None:
        return None
    return unicodedata.normalize("NFKC", str(s)).strip()


def model_key(s):
    if s is None:
        return None
    t = nfkc(s)
    t = t.replace(" ", "").replace("-", "")
    return "".join(ch.lower() if "A" <= ch <= "Z" or "a" <= ch <= "z" else ch for ch in t)


def model_equal(a, b):
    if a is None or b is None:
        return None
    return model_key(a) == model_key(b)


def code_equal(a, b):
    if a is None or b is None:
        return None
    return nfkc(a) == nfkc(b)


def squash(s):
    """Remove every whitespace character (used for fixed phrases that may wrap)."""
    return re.sub(r"\s+", "", nfkc(s) or "")


def split_field(line):
    """Split ``key：value`` (full or half width colon). Returns (key, value) or (None, line)."""
    t = nfkc(line)
    m = re.match(r"^([^:]{1,24}?)\s*:\s*(.*)$", t)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return None, t


WILDCARD = re.compile(r"[*?＊]|系列|全部|所有|等型号|全系")


def split_list(value):
    if value is None:
        return []
    parts = re.split(r"[,，、;；/|]|\s{2,}|\s+和\s+|\s+及\s+", nfkc(value))
    return [p.strip() for p in parts if p.strip()]


def is_wildcard_model(token):
    return bool(WILDCARD.search(token or ""))


def similar_char_variants(a, b):
    """True when a and b differ only by O/0 or I/1 (after model normalisation)."""
    ka, kb = model_key(a), model_key(b)
    if ka is None or kb is None or len(ka) != len(kb) or ka == kb:
        return False
    pairs = {("o", "0"), ("0", "o"), ("i", "1"), ("1", "i"), ("l", "1"), ("1", "l")}
    return all(x == y or (x, y) in pairs for x, y in zip(ka, kb))
