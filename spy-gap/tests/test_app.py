"""Run: python -m pytest tests (needs boto3 + moto[dynamodb]). Uses a mock table; history test calls Yahoo."""
import json, os, sys
from datetime import datetime, timezone, timedelta
import boto3, pytest
from moto import mock_aws

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.update(AWS_DEFAULT_REGION="us-east-1", AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x",
                  TABLE_NAME="t", APP_PASSWORD="secret-pass")
import lambda_function as L
import rules as R

PREV = {"date": "2026-11-24", "open": 700, "high": 720.93, "low": 698, "close": 718.78}


@pytest.fixture
def db():
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="t", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "ts", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "ts", "KeyType": "RANGE"}])
        L._table = None
        yield
        L._table = None


def http(method, path, body=None, qs=None, pw=None):
    ev = {"requestContext": {"http": {"method": method}}, "rawPath": path, "queryStringParameters": qs,
          "headers": {"x-app-password": pw} if pw else {}, "body": json.dumps(body) if body is not None else None}
    r = L.lambda_handler(ev, None)
    return r["statusCode"], json.loads(r["body"])


def test_validate_and_check():
    r = R.validate({"name": "Big gap", "conditions": [{"field": "abs_gap_pct", "op": ">=", "value": "1"}]})
    assert r["id"] == "big-gap" and r["conditions"][0]["value"] == 1.0
    down = R.open_facts(PREV, {"open": 703.2, "high": 703.2, "low": 703.2, "close": 703.2})
    up = R.open_facts(PREV, {"open": 726.5, "high": 726.5, "low": 726.5, "close": 726.5})
    small = R.open_facts(PREV, {"open": 720, "high": 720, "low": 720, "close": 720})
    assert R.check(r, down) and R.check(r, up) and not R.check(r, small)
    ref = R.validate({"name": "x", "match": "any", "conditions": [{"field": "current", "op": ">=", "value": "yesterday_high"},
                                                                  {"field": "close_filled", "op": "==", "value": True}]})
    assert not R.check(ref, down)
    assert R.describe(r) == "At the open: abs_gap_pct >= 1"
    for bad in [{}, {"name": "x", "conditions": []}, {"name": "x", "conditions": [{"field": "__import__", "op": ">", "value": 1}]},
                {"name": "x", "conditions": [{"field": "gap_pct", "op": "in", "value": 1}]},
                {"name": "x", "conditions": [{"field": "gap_pct", "op": ">", "value": "os.system"}]}]:
        with pytest.raises(ValueError):
            R.validate(bad)


def test_rules_api_and_auth(db):
    assert L.lambda_handler({"action": "seed_defaults"}, None) == {"seeded": 1}
    assert L.lambda_handler({"action": "seed_defaults"}, None) == {"seeded": 0}
    rule = {"name": "Gap down 2%", "conditions": [{"field": "gap_pct", "op": "<=", "value": -2}]}
    assert http("PUT", "/rules", rule)[0] == 401
    assert http("PUT", "/rules", rule, pw="nope")[0] == 401
    s, b = http("PUT", "/rules", rule, pw="secret-pass"); assert s == 200 and b["rule"]["id"] == "gap-down-2"
    s, b = http("PUT", "/rules", {"name": "bad", "conditions": [{"field": "zzz", "op": ">", "value": 1}]}, pw="secret-pass")
    assert s == 400 and "unknown field" in b["error"]
    s, b = http("GET", "/"); assert s == 200 and [r["id"] for r in b["rules"]] == ["gap-down-2", "open-gap-1pct"]
    assert http("DELETE", "/rules/gap-down-2")[0] == 401
    assert http("DELETE", "/rules/gap-down-2", pw="secret-pass")[0] == 200
    assert [r["id"] for r in http("GET", "/")[1]["rules"]] == ["open-gap-1pct"]
    assert http("GET", "/nope")[0] == 404


def test_live_run_fires_once_per_session(db):
    L.seed_defaults()
    L.save_rule({"name": "Back above prev high", "when": "any",
                 "conditions": [{"field": "current", "op": ">=", "value": "yesterday_high"}]})
    now_et = datetime.now(timezone.utc) + timedelta(hours=-5)
    today = {"date": now_et.date().isoformat(), "open": 703.2, "high": 718.43, "low": 695.45, "close": 716.7}
    orig = L.fetch_bars
    L.fetch_bars = lambda q="range=10d": ([PREV, today], {"regularMarketPrice": 716.7, "gmtoffset": -18000})
    try:
        assert L.lambda_handler({}, None)["fired"] == ["open-gap-1pct"]
        assert L.lambda_handler({}, None)["fired"] == []          # same session: not recorded again
        today.update(high=721.5, close=721.5)
        L.fetch_bars = lambda q="range=10d": ([PREV, today], {"regularMarketPrice": 721.5, "gmtoffset": -18000})
        assert L.lambda_handler({}, None)["fired"] == ["back-above-prev-high"]
    finally:
        L.fetch_bars = orig
    b = http("GET", "/")[1]
    assert len(b["rows"]) >= 1 and sorted(f["rule_id"] for f in b["fires"]) == ["back-above-prev-high", "open-gap-1pct"]


def test_history_real_data(db):
    L.seed_defaults()
    s, b = http("GET", "/check", qs={"from": "2025-04-01", "to": "2025-04-30"})
    assert s == 200 and b["sessions"] >= 19
    big = {d["date"] for d in b["days"] if "open-gap-1pct" in d["matched"]}
    assert "2025-04-07" in big or "2025-04-09" in big     # tariff-week gaps
    assert all(abs(d["gap_pct"]) >= 1 for d in b["days"] if d["matched"])
    s, b = http("POST", "/check", {"date": "2025-04-09", "rule": {"name": "t", "when": "any", "conditions": [{"field": "change_pct", "op": ">=", "value": 5}]}})
    assert s == 200 and b["days"][0]["matched"] == ["t"]
    assert http("GET", "/check", qs={"from": "2020-01-01", "to": "2025-01-01"})[0] == 400
    assert http("GET", "/check", qs={"from": "nope"})[0] == 400
