"""
SPY gap-fill checker + rule engine - AWS Lambda function (Python 3.12)

Gap rules:
  Gap up   (open above yesterday's close) -> target = yesterday's close (gap fill)
  Gap down (open below yesterday's close) -> target = yesterday's high
                                             (yesterday's close reported as gap-fill level)

Custom rules (see rules.py) are stored in DynamoDB and edited from the page. Every
scheduled run evaluates the enabled rules; a match is recorded once per rule per session.

How this function is called:
  * EventBridge schedule (every 10 min in market hours): fetch SPY, save the check, evaluate rules.
  * {"action": "seed_defaults"} (direct invoke only): add the default rules if none exist.
  * Function URL (the ivarsolutions.net/spy page):
      GET    /                     last 7 days of checks + rule matches, and the rules
      GET    /check?from=&to=      run the saved rules over past sessions (daily bars, max 2 years)
      POST   /check                same, with {"from","to","rule"} to try an unsaved rule
      PUT    /rules                add or replace a rule        (header x-app-password)
      DELETE /rules/<id>           delete a rule                (header x-app-password)

Table: pk "SPY" (checks, sk ts ISO UTC) | "FIRE" (sk "<session date>#<rule id>") | "RULE" (sk rule id).
Checks and matches carry a TTL (expiresAt) so DynamoDB deletes them after RETENTION_DAYS.

Data: Yahoo Finance public chart endpoint (free, no API key, may be delayed).
For information only, not financial advice.
"""

import base64
import hmac
import json
import os
import urllib.request
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key

import rules as R

TICKER = "SPY"
CHART = f"https://query1.finance.yahoo.com/v8/finance/chart/{TICKER}"


def fetch_bars(query="range=10d"):
    """Return (bars, meta). bars = list of daily dicts for regular sessions, oldest first."""
    req = urllib.request.Request(f"{CHART}?{query}&interval=1d&includePrePost=false",
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.load(resp)

    res = data["chart"]["result"][0]
    meta = res["meta"]
    q = res["indicators"]["quote"][0]
    offset = timedelta(seconds=meta.get("gmtoffset", -18000))  # exchange time (ET)

    bars = []
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        day = (datetime.fromtimestamp(ts, tz=timezone.utc) + offset).date()
        bars.append({"date": day.isoformat(), "open": o, "high": h, "low": l, "close": c})
    return bars, meta


def analyze(prev, today, current, threshold_pct):
    """Pure calculation - no network. Returns a result dict."""
    r2 = lambda x: round(x, 2)
    gap = today["open"] - prev["close"]
    gap_pct = gap / prev["close"] * 100

    out = {
        "ticker": TICKER,
        "session_date": today["date"],
        "previous_session_date": prev["date"],
        "yesterday_high": r2(prev["high"]),
        "yesterday_close": r2(prev["close"]),
        "yesterday_low": r2(prev["low"]),
        "today_open": r2(today["open"]),
        "today_high": r2(today["high"]),
        "today_low": r2(today["low"]),
        "current": r2(current),
        "gap_usd": r2(gap),
        "gap_pct": r2(gap_pct),
        "threshold_pct": threshold_pct,
    }

    def level(name, price, hit):
        dist = price - current
        return {
            "level": name,
            "price": r2(price),
            "hit": hit,
            "distance_usd": r2(dist),
            "distance_pct": r2(dist / current * 100),
        }

    if gap_pct >= threshold_pct:
        out["gap_type"] = "GAP UP"
        out["full_gap"] = today["open"] > prev["high"]
        out["targets"] = [
            level("yesterday_close (gap fill)", prev["close"], today["low"] <= prev["close"])
        ]
    elif gap_pct <= -threshold_pct:
        out["gap_type"] = "GAP DOWN"
        out["full_gap"] = today["open"] < prev["low"]
        out["targets"] = [
            level("yesterday_close (gap fill)", prev["close"], today["high"] >= prev["close"]),
            level("yesterday_high (main target)", prev["high"], today["high"] >= prev["high"]),
        ]
    else:
        out["gap_type"] = "NO MEANINGFUL GAP"
        out["full_gap"] = False
        out["targets"] = []

    out["summary"] = make_summary(out)
    return out


def make_summary(r):
    lines = [
        f"SPY {r['session_date']}: {r['gap_type']} ({r['gap_pct']:+.2f}%, ${r['gap_usd']:+.2f})",
        f"Open {r['today_open']} | Yesterday close {r['yesterday_close']} | "
        f"Yesterday high {r['yesterday_high']} | Now {r['current']}",
    ]
    for t in r["targets"]:
        status = "HIT" if t["hit"] else f"not yet, ${abs(t['distance_usd']):.2f} ({abs(t['distance_pct']):.2f}%) away"
        lines.append(f"Target {t['level']} {t['price']}: {status}")
    lines.append("For information only, not financial advice.")
    return "\n".join(lines)


RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "7"))
MAX_RANGE_DAYS = 731
_table = None


class HttpError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _table


def to_plain(obj):
    """DynamoDB Decimals -> int/float so json.dumps works."""
    if isinstance(obj, list):
        return [to_plain(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_plain(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    return obj


def to_dynamo(obj):
    return json.loads(json.dumps(obj), parse_float=Decimal)


def query_all(**kwargs):
    rows = []
    while True:
        page = table().query(**kwargs)
        rows.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            return rows
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


# ---------- rules storage ----------

def load_rules():
    out = []
    for it in query_all(KeyConditionExpression=Key("pk").eq("RULE")):
        r = to_plain(it.get("rule") or {})
        if r:
            out.append(r)
    return sorted(out, key=lambda r: r["name"].lower())


def save_rule(rule):
    rule = R.validate(rule)
    existing = {r["id"] for r in load_rules()}
    if rule["id"] not in existing and len(existing) >= R.MAX_RULES:
        raise HttpError(400, f"At most {R.MAX_RULES} rules")
    table().put_item(Item={"pk": "RULE", "ts": rule["id"], "rule": to_dynamo(rule),
                           "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    return rule


def delete_rule(rid):
    table().delete_item(Key={"pk": "RULE", "ts": R.slug(rid)})


def seed_defaults():
    if load_rules():
        return {"seeded": 0}
    for r in R.DEFAULT_RULES:
        save_rule(r)
    return {"seeded": len(R.DEFAULT_RULES)}


# ---------- scheduled run ----------

def evaluate_rules(rule_list, prev, today, current, now):
    """Record each matching rule once per session. Returns the ids that fired this run."""
    at_open = R.open_facts(prev, today)
    live = R.facts(prev, today, current, max(today["high"], current), min(today["low"], current))
    fired = []
    for rule in rule_list:
        if not rule.get("enabled", True):
            continue
        f = at_open if rule.get("when") == "open" else live
        try:
            hit = R.check(rule, f)
        except Exception as e:  # a bad stored rule must not stop the others
            print(f"Rule {rule.get('id')} failed: {e}")
            continue
        if not hit:
            continue
        item = {
            "pk": "FIRE", "ts": f"{today['date']}#{rule['id']}",
            "session_date": today["date"], "rule_id": rule["id"], "rule_name": rule["name"],
            "rule_text": R.describe(rule), "when": rule.get("when", "open"),
            "fired_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "facts": f,
            "expiresAt": int((now + timedelta(days=RETENTION_DAYS)).timestamp()),
        }
        try:
            table().put_item(Item=to_dynamo(item), ConditionExpression="attribute_not_exists(ts)")
            fired.append(rule["id"])
            print(f"RULE MATCH {today['date']}: {rule['name']}")
        except table().meta.client.exceptions.ConditionalCheckFailedException:
            pass  # already recorded for this session
    return fired


def run_check():
    threshold = float(os.environ.get("GAP_THRESHOLD_PCT", "0.2"))
    bars, meta = fetch_bars()
    if len(bars) < 2:
        raise RuntimeError("Not enough price data from Yahoo")

    prev, today = bars[-2], bars[-1]
    current = meta.get("regularMarketPrice") or today["close"]
    result = analyze(prev, today, current, threshold)

    now = datetime.now(timezone.utc)
    now_et = now + timedelta(seconds=meta.get("gmtoffset", -18000))
    if today["date"] != now_et.date().isoformat():
        result["note"] = f"Market not open today; latest session is {today['date']}."
        print(result["note"], "Nothing saved.")
        return result, False, []

    result["ts"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    item = to_dynamo(result)
    item["pk"] = TICKER
    item["expiresAt"] = int((now + timedelta(days=RETENTION_DAYS)).timestamp())
    table().put_item(Item=item)
    print(result["summary"])  # shows in CloudWatch Logs
    fired = evaluate_rules(load_rules(), prev, today, current, now)
    return result, True, fired


# ---------- page API ----------

def since_days(n):
    return datetime.now(timezone.utc) - timedelta(days=n)


def recent_rows():
    since = since_days(RETENTION_DAYS).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = query_all(KeyConditionExpression=Key("pk").eq(TICKER) & Key("ts").gte(since), ScanIndexForward=False)
    for r in rows:
        r.pop("pk", None)
        r.pop("expiresAt", None)
    return to_plain(rows)


def recent_fires():
    since = since_days(RETENTION_DAYS).date().isoformat()
    rows = query_all(KeyConditionExpression=Key("pk").eq("FIRE") & Key("ts").gte(since), ScanIndexForward=False)
    for r in rows:
        r.pop("pk", None)
        r.pop("expiresAt", None)
    return to_plain(rows)


def parse_day(text, label):
    try:
        return date.fromisoformat(str(text))
    except (TypeError, ValueError):
        raise HttpError(400, f"{label} must be a date like 2026-11-25")


def history(start, end, rule_list):
    """Run rules over daily bars from start to end (inclusive)."""
    if end < start:
        start, end = end, start
    if (end - start).days > MAX_RANGE_DAYS:
        raise HttpError(400, "Pick a range of 2 years or less")
    if not rule_list:
        raise HttpError(400, "No rules to check. Add a rule first.")
    epoch = lambda d: int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())
    bars, _ = fetch_bars(f"period1={epoch(start - timedelta(days=10))}&period2={epoch(end + timedelta(days=1))}")
    days, counts = [], {r["id"]: 0 for r in rule_list}
    for prev, day in zip(bars, bars[1:]):
        if not (start.isoformat() <= day["date"] <= end.isoformat()):
            continue
        at_open = R.open_facts(prev, day)
        eod = R.facts(prev, day, day["close"], day["high"], day["low"])
        matched = [r["id"] for r in rule_list if R.check(r, at_open if r.get("when") == "open" else eod)]
        for rid in matched:
            counts[rid] += 1
        days.append({
            "date": day["date"], "prev_close": round(prev["close"], 2), "open": round(day["open"], 2),
            "high": round(day["high"], 2), "low": round(day["low"], 2), "close": round(day["close"], 2),
            "gap_pct": round(at_open["gap_pct"], 2), "change_pct": round(eod["change_pct"], 2),
            "close_filled": eod["close_filled"], "high_reached": eod["high_reached"], "matched": matched,
        })
    days.reverse()  # newest first
    return {"from": start.isoformat(), "to": end.isoformat(), "sessions": len(days),
            "rules": [{**r, "text": R.describe(r), "matches": counts[r["id"]]} for r in rule_list],
            "days": days}


def authorized(headers):
    expected = os.environ.get("APP_PASSWORD", "")
    given = headers.get("x-app-password", "")
    if not expected:
        raise HttpError(403, "Editing rules is turned off (no AppPassword set on the stack)")
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HttpError(401, "Wrong password")


def read_body(event):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    if len(raw) > 20_000:
        raise HttpError(413, "Request too large")
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        raise HttpError(400, "Body must be JSON")


def http_handler(event):
    method = event["requestContext"]["http"]["method"]
    path = (event.get("rawPath") or "/").rstrip("/") or "/"
    qs = event.get("queryStringParameters") or {}
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}

    if method == "GET" and path == "/":
        return 200, {"ticker": TICKER, "retention_days": RETENTION_DAYS, "rows": recent_rows(),
                     "fires": recent_fires(), "rules": [{**r, "text": R.describe(r)} for r in load_rules()],
                     "fields": R.FIELDS, "ops": list(R.OPS)}

    if path == "/check" and method in ("GET", "POST"):
        body = read_body(event) if method == "POST" else {}
        args = {**qs, **body}
        start = parse_day(args.get("from") or args.get("date"), "from")
        end = parse_day(args.get("to") or args.get("date") or args.get("from"), "to")
        if body.get("rule"):
            try:
                rule_list = [R.validate(body["rule"])]
            except ValueError as e:
                raise HttpError(400, str(e))
        else:
            rule_list = [r for r in load_rules() if r.get("enabled", True)]
            if args.get("rule"):
                rule_list = [r for r in load_rules() if r["id"] == args["rule"]]
        return 200, history(start, end, rule_list)

    if path == "/rules" and method == "PUT":
        authorized(headers)
        try:
            return 200, {"rule": save_rule(read_body(event))}
        except ValueError as e:
            raise HttpError(400, str(e))

    if path.startswith("/rules/") and method == "DELETE":
        authorized(headers)
        delete_rule(path[len("/rules/"):])
        return 200, {"deleted": True}

    raise HttpError(404, "Not found")


def lambda_handler(event, context):
    event = event or {}
    if (event.get("requestContext") or {}).get("http"):  # the web page, via the Function URL
        try:
            status, body = http_handler(event)
        except HttpError as e:
            status, body = e.status, {"error": str(e)}
        except Exception as e:
            print("ERROR", repr(e))
            status, body = 502, {"error": "Something went wrong fetching data. Try again."}
        return {"statusCode": status,
                "headers": {"content-type": "application/json", "cache-control": "no-store"},
                "body": json.dumps(body)}

    if event.get("action") == "seed_defaults":
        return seed_defaults()

    result, saved, fired = run_check()  # scheduled run
    return {"saved": saved, "fired": fired, "summary": result["summary"], "note": result.get("note")}
