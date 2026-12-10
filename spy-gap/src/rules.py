"""
Tiny rule engine for the SPY gap bot. Pure Python, no AWS, no network.

A rule is plain JSON (stored in DynamoDB, edited from ivarsolutions.net/spy):

  {
    "id": "open-gap-1pct",                 # a-z 0-9 and dashes; made from the name if left out
    "name": "SPY opens up or down 1%+",
    "enabled": true,
    "when": "open",                        # "open": judged on the session's opening numbers
                                           # "any":  judged on every check during the day
    "match": "all",                        # "all" conditions must hold, or "any" one of them
    "conditions": [
      {"field": "abs_gap_pct", "op": ">=", "value": 1}
    ]
  }

A condition's value is a number, true/false, or the name of another field
(e.g. {"field": "current", "op": ">=", "value": "yesterday_high"}).
Nothing is ever eval'd: only the fields and operators listed below exist.
"""

import re

FIELDS = {
    "gap_pct": "Gap at the open, % vs yesterday's close (negative = gap down)",
    "abs_gap_pct": "Size of the opening gap in %, up or down",
    "gap_usd": "Gap at the open in $",
    "change_pct": "Price now vs yesterday's close, %",
    "abs_change_pct": "Size of the move vs yesterday's close in %, up or down",
    "from_open_pct": "Price now vs today's open, %",
    "day_range_pct": "Today's high-low range as % of yesterday's close",
    "current": "Price now",
    "today_open": "Today's open",
    "today_high": "Today's high so far",
    "today_low": "Today's low so far",
    "yesterday_close": "Yesterday's close",
    "yesterday_high": "Yesterday's high",
    "yesterday_low": "Yesterday's low",
    "close_filled": "Price has touched yesterday's close (true/false)",
    "high_reached": "Today's high has reached yesterday's high (true/false)",
    "low_reached": "Today's low has reached yesterday's low (true/false)",
}
OPS = {
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}
MAX_RULES = 50
MAX_CONDITIONS = 10

DEFAULT_RULES = [
    {
        "id": "open-gap-1pct",
        "name": "SPY opens up or down 1%+",
        "enabled": True,
        "when": "open",
        "match": "all",
        "conditions": [{"field": "abs_gap_pct", "op": ">=", "value": 1}],
    }
]


def facts(prev, day, current, high, low):
    """All rule fields for one moment. prev/day are bars {open, high, low, close}."""
    pc, o = prev["close"], day["open"]
    r = lambda x: round(x, 4)
    gap_pct = (o - pc) / pc * 100
    change_pct = (current - pc) / pc * 100
    return {
        "gap_pct": r(gap_pct),
        "abs_gap_pct": r(abs(gap_pct)),
        "gap_usd": r(o - pc),
        "change_pct": r(change_pct),
        "abs_change_pct": r(abs(change_pct)),
        "from_open_pct": r((current - o) / o * 100),
        "day_range_pct": r((high - low) / pc * 100),
        "current": r(current),
        "today_open": r(o),
        "today_high": r(high),
        "today_low": r(low),
        "yesterday_close": r(pc),
        "yesterday_high": r(prev["high"]),
        "yesterday_low": r(prev["low"]),
        # gap up fills when the low comes back to the close; gap down when the high does
        "close_filled": (low <= pc) if o >= pc else (high >= pc),
        "high_reached": high >= prev["high"],
        "low_reached": low <= prev["low"],
    }


def open_facts(prev, day):
    """The session as it stood at the opening print."""
    o = day["open"]
    return facts(prev, day, o, o, o)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:40]


def validate(rule):
    """Return a clean rule dict or raise ValueError with a readable message."""
    if not isinstance(rule, dict):
        raise ValueError("Rule must be a JSON object")
    name = str(rule.get("name") or "").strip()
    if not 1 <= len(name) <= 80:
        raise ValueError("Name is required (up to 80 characters)")
    rid = slug(rule.get("id") or name)
    if not rid:
        raise ValueError("Rule id must contain letters or numbers")
    when = rule.get("when", "open")
    if when not in ("open", "any"):
        raise ValueError('"when" must be "open" or "any"')
    match = rule.get("match", "all")
    if match not in ("all", "any"):
        raise ValueError('"match" must be "all" or "any"')
    conds = rule.get("conditions")
    if not isinstance(conds, list) or not 1 <= len(conds) <= MAX_CONDITIONS:
        raise ValueError(f"Give 1 to {MAX_CONDITIONS} conditions")
    clean = []
    for i, c in enumerate(conds, 1):
        if not isinstance(c, dict):
            raise ValueError(f"Condition {i} must be an object")
        f, op, v = c.get("field"), c.get("op"), c.get("value")
        if f not in FIELDS:
            raise ValueError(f"Condition {i}: unknown field {f!r}")
        if op not in OPS:
            raise ValueError(f"Condition {i}: unknown operator {op!r}")
        if isinstance(v, bool):
            pass
        elif isinstance(v, (int, float)):
            v = float(v)
            if v != v or v in (float("inf"), float("-inf")):
                raise ValueError(f"Condition {i}: value must be a real number")
        elif isinstance(v, str) and v in FIELDS:
            pass
        elif isinstance(v, str):
            try:
                v = float(v)
            except ValueError:
                raise ValueError(f"Condition {i}: value must be a number, true/false or a field name")
        else:
            raise ValueError(f"Condition {i}: value is missing")
        clean.append({"field": f, "op": op, "value": v})
    return {"id": rid, "name": name, "enabled": bool(rule.get("enabled", True)),
            "when": when, "match": match, "conditions": clean}


def check(rule, f):
    """True if the rule matches the facts dict f."""
    results = []
    for c in rule["conditions"]:
        a = f[c["field"]]
        b = f[c["value"]] if isinstance(c["value"], str) else c["value"]
        if isinstance(a, bool) != isinstance(b, bool):
            results.append(False)  # don't compare true/false with numbers
            continue
        results.append(OPS[c["op"]](a, b))
    return all(results) if rule.get("match", "all") == "all" else any(results)


def describe(rule):
    joiner = " and " if rule.get("match", "all") == "all" else " or "
    def show(v):
        if isinstance(v, bool):
            return str(v).lower()
        return f"{v:g}" if isinstance(v, float) else str(v)

    parts = [f"{c['field']} {c['op']} {show(c['value'])}" for c in rule["conditions"]]
    return ("At the open: " if rule.get("when") == "open" else "Any check: ") + joiner.join(parts)
