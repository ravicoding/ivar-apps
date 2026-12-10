import base64
import json
import os
import sys
import unittest
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ["CLIENT_ID"] = "client123"
os.environ["AUTH_DOMAIN"] = "auth.example.com"
os.environ["POSTER_EMAILS"] = " Alice@Example.com , carol@example.com"

import app  # noqa: E402


class ConditionalCheckFailed(Exception):
    pass


class FakeTable:
    """Just enough of a DynamoDB Table for the handler: put, conditional delete, feed query with paging."""

    def __init__(self):
        self.items = {}

    def put_item(self, Item, ConditionExpression=None):
        assert Item["id"] not in self.items
        self.items[Item["id"]] = dict(Item)

    def delete_item(self, Key, ConditionExpression, ExpressionAttributeValues):
        item = self.items.get(Key["id"])
        if not item or item["author_sub"] != ExpressionAttributeValues[":s"]:
            from botocore.exceptions import ClientError
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "DeleteItem")
        del self.items[Key["id"]]

    def update_item(self, Key, UpdateExpression, ConditionExpression, ExpressionAttributeValues, ReturnValues, ExpressionAttributeNames=None):
        from botocore.exceptions import ClientError
        item = self.items.get(Key["id"])
        v = ExpressionAttributeValues
        ok = item is not None and item["author_sub"] == v[":s"]
        if ok and "attribute_not_exists(closed_at)" in ConditionExpression:
            ok = "closed_at" not in item
        if not ok:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        if UpdateExpression.startswith("SET"):
            item["closed_at"], item["close_price"] = v[":t"], v[":p"]
            if ":n" in v:
                item["close_note"] = v[":n"]
            else:
                item.pop("close_note", None)
        else:
            for k in ("closed_at", "close_price", "close_note"):
                item.pop(k, None)
        return {"Attributes": dict(item)}

    def query(self, IndexName, Limit, ExclusiveStartKey=None, **_):
        rows = sorted(self.items.values(), key=lambda i: (i["created_at"], i["id"]), reverse=True)
        if ExclusiveStartKey:
            k = (ExclusiveStartKey["created_at"], ExclusiveStartKey["id"])
            rows = [r for r in rows if (r["created_at"], r["id"]) < k]
        page = rows[:Limit]
        out = {"Items": [dict(r) for r in page]}
        if len(rows) > Limit:
            last = page[-1]
            out["LastEvaluatedKey"] = {"id": last["id"], "feed": "all", "created_at": last["created_at"]}
        return out


ALICE = {"sub": "sub-alice", "email": "alice@example.com", "email_verified": "true", "token_use": "id", "name": "Alice Smith"}
BOB = {"sub": "sub-bob", "email": "bob@example.com", "email_verified": "true", "token_use": "id", "name": "Bob"}  # not allowed to post
CAROL = {"sub": "sub-carol", "email": "carol@example.com", "email_verified": "true", "token_use": "id", "name": "Carol"}
GOOD = {"ticker": "aapl", "asset": "stock", "quantity": "100", "price": "187.25", "side": "buy", "comment": "Strong services growth."}


def call(method, path, body=None, claims=None, query=None):
    ctx = {"http": {"method": method}}
    if claims is not None:
        ctx["authorizer"] = {"jwt": {"claims": claims}}
    event = {"rawPath": path, "requestContext": ctx, "queryStringParameters": query,
             "body": json.dumps(body) if isinstance(body, (dict, list)) else body}
    r = app.handler(event, None)
    ctype = r["headers"]["Content-Type"]
    return r["statusCode"], (json.loads(r["body"]) if ctype == "application/json" else r["body"]), r["headers"]


class SocialTradeTests(unittest.TestCase):
    def setUp(self):
        self.table = FakeTable()
        app._table = self.table
        self.clock = 0

        def tick():
            self.clock += 1
            return f"2026-12-02T15:00:{self.clock:02d}.000Z"
        self._now, app.now_iso = app.now_iso, tick

    def tearDown(self):
        app.now_iso = self._now

    def test_pages_and_assets(self):
        for path in ("/", "/entry.html", "/app.css", "/common.js", "/posts.js", "/feed.js", "/entry.js"):
            status, body, headers = call("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(body)
        _, _, h = call("GET", "/")
        self.assertIn("script-src 'self'", h["Content-Security-Policy"])
        self.assertIn("https://auth.example.com", h["Content-Security-Policy"])
        status, body, _ = call("GET", "/config.js")
        self.assertIn('"clientId": "client123"', body)
        self.assertEqual(call("GET", "/../app.py")[0], 404)
        self.assertEqual(call("GET", "/app.py")[0], 404)

    def test_create_and_list_hides_email(self):
        status, post, _ = call("POST", "/api/posts", GOOD, ALICE)
        self.assertEqual(status, 201)
        self.assertEqual((post["ticker"], post["asset"], post["side"], post["quantity"], post["author"]), ("AAPL", "stock", "buy", 100, "Alice Smith"))
        stored = self.table.items[post["id"]]
        self.assertEqual(stored["author_email"], "alice@example.com")
        self.assertEqual(stored["quantity"], Decimal("100"))
        self.assertEqual(stored["price"], Decimal("187.25"))
        self.assertEqual(post["price"], 187.25)
        status, feed, _ = call("GET", "/api/posts")
        self.assertEqual(status, 200)
        self.assertEqual(len(feed["posts"]), 1)
        self.assertNotIn("alice@example.com", json.dumps(feed))
        self.assertIsNone(feed["cursor"])

    def test_feed_is_newest_first_and_pages(self):
        for i in range(app.PAGE_SIZE + 5):
            call("POST", "/api/posts", {**GOOD, "ticker": f"T{i}"}, ALICE)
        _, first, _ = call("GET", "/api/posts")
        self.assertEqual(len(first["posts"]), app.PAGE_SIZE)
        self.assertEqual(first["posts"][0]["ticker"], f"T{app.PAGE_SIZE + 4}")
        _, second, _ = call("GET", "/api/posts", query={"cursor": first["cursor"]})
        self.assertEqual([p["ticker"] for p in second["posts"]], ["T4", "T3", "T2", "T1", "T0"])
        self.assertIsNone(second["cursor"])
        bad = base64.urlsafe_b64encode(b'{"id":"x","feed":"other","created_at":"z"}').decode()
        self.assertEqual(call("GET", "/api/posts", query={"cursor": bad})[0], 400)
        self.assertEqual(call("GET", "/api/posts", query={"cursor": "%%%"})[0], 400)

    def test_posting_needs_verified_sign_in(self):
        self.assertEqual(call("POST", "/api/posts", GOOD)[0], 401)
        self.assertEqual(call("POST", "/api/posts", GOOD, {**ALICE, "email_verified": "false"})[0], 401)
        self.assertEqual(call("POST", "/api/posts", GOOD, {**ALICE, "token_use": "access"})[0], 401)
        self.assertEqual(self.table.items, {})

    def test_validation(self):
        status, body, _ = call("POST", "/api/posts", {"ticker": "toolongticker1", "asset": "bond", "quantity": "-1", "side": "hold", "comment": "x"}, ALICE)
        self.assertEqual(status, 400)
        self.assertEqual(sorted(body["fields"]), ["asset", "comment", "price", "quantity", "side", "ticker"])
        for bad in ("0", "-5", "abc", "NaN", "Infinity", "2000000", "1.23456"):
            self.assertIn("price", call("POST", "/api/posts", {**GOOD, "price": bad}, ALICE)[1]["fields"], bad)
        self.assertIn("whole", call("POST", "/api/posts", {**GOOD, "asset": "option", "quantity": "1.5"}, ALICE)[1]["fields"]["quantity"])
        self.assertIn("4 decimal", call("POST", "/api/posts", {**GOOD, "quantity": "1.23456"}, ALICE)[1]["fields"]["quantity"])
        self.assertIn("quantity", call("POST", "/api/posts", {**GOOD, "quantity": "NaN"}, ALICE)[1]["fields"])
        self.assertIn("quantity", call("POST", "/api/posts", {**GOOD, "quantity": "1e12"}, ALICE)[1]["fields"])
        self.assertIn("comment", call("POST", "/api/posts", {**GOOD, "comment": "x" * 1001}, ALICE)[1]["fields"])
        self.assertEqual(call("POST", "/api/posts", "[1,2]", ALICE)[0], 400)
        self.assertEqual(call("POST", "/api/posts", "{bad", ALICE)[0], 400)
        self.assertEqual(self.table.items, {})

    def test_accepts_fractional_shares_dollar_ticker_and_cleans_comment(self):
        status, post, _ = call("POST", "/api/posts", {**GOOD, "ticker": "$brk.b", "quantity": "2.5", "price": "$1,234.5", "side": "sell", "comment": " Taking profit\r\nafter run-up\x00 "}, ALICE)
        self.assertEqual(status, 201)
        self.assertEqual((post["ticker"], post["quantity"], post["side"], post["comment"]), ("BRK.B", 2.5, "sell", "Taking profit\nafter run-up"))
        self.assertEqual(post["price"], 1234.5)

    def test_only_author_can_delete(self):
        _, post, _ = call("POST", "/api/posts", GOOD, ALICE)
        path = f"/api/posts/{post['id']}"
        self.assertEqual(call("DELETE", path)[0], 401)
        self.assertEqual(call("DELETE", path, claims=BOB)[0], 403)
        self.assertIn(post["id"], self.table.items)
        self.assertEqual(call("DELETE", path, claims=ALICE)[0], 200)
        self.assertNotIn(post["id"], self.table.items)
        self.assertEqual(call("DELETE", "/api/posts/not-an-id", claims=ALICE)[0], 404)

    def test_display_name_falls_back_to_email_name(self):
        _, post, _ = call("POST", "/api/posts", GOOD, {**CAROL, "name": "  "})
        self.assertEqual(post["author"], "carol")

    def test_unknown_routes(self):
        self.assertEqual(call("PUT", "/api/posts", GOOD, ALICE)[0], 404)
        self.assertEqual(call("GET", "/nope")[0], 404)



class OlderPostsTests(unittest.TestCase):
    setUp = SocialTradeTests.setUp
    tearDown = SocialTradeTests.tearDown

    def test_post_without_price_still_lists(self):
        self.table.items["0123456789abcdef"] = {"id": "0123456789abcdef", "feed": "all", "created_at": "2026-12-01T10:00:00.000Z",
            "ticker": "IBM", "asset": "stock", "side": "buy", "quantity": Decimal("5"), "comment": "Old post",
            "author_sub": "s", "author_name": "A", "author_email": "a@example.com"}
        _, feed, _ = call("GET", "/api/posts")
        self.assertIsNone(feed["posts"][0]["price"])



class CloseTests(unittest.TestCase):
    setUp = SocialTradeTests.setUp
    tearDown = SocialTradeTests.tearDown

    def post(self, **extra):
        return call("POST", "/api/posts", {**GOOD, **extra}, ALICE)[1]

    def test_owner_closes_once_with_note(self):
        p = self.post()
        self.assertIsNone(p["closed_at"])
        status, closed, _ = call("POST", f"/api/posts/{p['id']}/close", {"close_price": "$195.10", "close_note": " Target hit\x00 "}, ALICE)
        self.assertEqual(status, 200)
        self.assertEqual((closed["close_price"], closed["close_note"]), (195.1, "Target hit"))
        self.assertTrue(closed["closed_at"].endswith("Z"))
        self.assertEqual(self.table.items[p["id"]]["close_price"], Decimal("195.10"))
        self.assertEqual(call("POST", f"/api/posts/{p['id']}/close", {"close_price": "200"}, ALICE)[0], 409)
        _, feed, _ = call("GET", "/api/posts")
        self.assertEqual(feed["posts"][0]["close_price"], 195.1)

    def test_only_owner_can_close_or_reopen(self):
        p = self.post()
        path = f"/api/posts/{p['id']}/close"
        self.assertEqual(call("POST", path, {"close_price": "190"})[0], 401)
        self.assertEqual(call("POST", path, {"close_price": "190"}, CAROL)[0], 409)   # allowed poster, not the owner
        self.assertEqual(call("POST", path, {"close_price": "190"}, BOB)[0], 403)     # not allowed at all
        self.assertNotIn("closed_at", self.table.items[p["id"]])
        call("POST", path, {"close_price": "190"}, ALICE)
        self.assertEqual(call("DELETE", path, claims=CAROL)[0], 403)
        self.assertIn("closed_at", self.table.items[p["id"]])

    def test_reopen_clears_close(self):
        p = self.post()
        path = f"/api/posts/{p['id']}/close"
        call("POST", path, {"close_price": "190", "close_note": "oops"}, ALICE)
        status, body, _ = call("DELETE", path, claims=ALICE)
        self.assertEqual(status, 200)
        self.assertEqual((body["closed_at"], body["close_price"], body["close_note"]), (None, None, ""))
        self.assertEqual(call("POST", path, {"close_price": "191"}, ALICE)[1]["close_price"], 191.0)

    def test_close_validation_and_missing_post(self):
        p = self.post()
        path = f"/api/posts/{p['id']}/close"
        for bad in ("", "0", "-1", "abc", "1.23456", "5000000"):
            status, body, _ = call("POST", path, {"close_price": bad}, ALICE)
            self.assertEqual(status, 400, bad)
            self.assertIn("close_price", body["fields"])
        self.assertIn("close_note", call("POST", path, {"close_price": "1", "close_note": "x" * 501}, ALICE)[1]["fields"])
        self.assertEqual(call("POST", path, "[1]", ALICE)[0], 400)
        self.assertNotIn("closed_at", self.table.items[p["id"]])
        self.assertEqual(call("POST", "/api/posts/0123456789abcdef/close", {"close_price": "1"}, ALICE)[0], 409)
        self.assertEqual(call("POST", "/api/posts/bad-id/close", {"close_price": "1"}, ALICE)[0], 404)
        self.assertEqual(call("POST", f"/api/posts/{p['id']}", {"close_price": "1"}, ALICE)[0], 404)
        self.assertEqual(call("PUT", path, {"close_price": "1"}, ALICE)[0], 404)



class PosterAllowlistTests(unittest.TestCase):
    setUp = SocialTradeTests.setUp
    tearDown = SocialTradeTests.tearDown

    def test_only_listed_accounts_can_post(self):
        status, body, _ = call("POST", "/api/posts", GOOD, BOB)
        self.assertEqual(status, 403)
        self.assertNotIn("alice", body["error"].lower())   # never reveal who is allowed
        self.assertEqual(self.table.items, {})
        self.assertEqual(call("POST", "/api/posts", GOOD, ALICE)[0], 201)

    def test_me_reports_posting_right(self):
        self.assertEqual(call("GET", "/api/me")[0], 401)
        _, me, _ = call("GET", "/api/me", claims=ALICE)
        self.assertEqual((me["email"], me["name"], me["can_post"]), ("alice@example.com", "Alice Smith", True))
        self.assertFalse(call("GET", "/api/me", claims=BOB)[1]["can_post"])

    def test_close_and_reopen_need_posting_right_but_delete_does_not(self):
        _, post, _ = call("POST", "/api/posts", GOOD, ALICE)
        # A post by someone later removed from the list: they can delete it, not close it.
        self.table.items[post["id"]]["author_sub"] = BOB["sub"]
        path = f"/api/posts/{post['id']}"
        self.assertEqual(call("POST", path + "/close", {"close_price": "1"}, BOB)[0], 403)
        self.assertEqual(call("DELETE", path + "/close", claims=BOB)[0], 403)
        self.assertEqual(call("DELETE", path, claims=BOB)[0], 200)

    def test_empty_list_blocks_everyone(self):
        saved, app.POSTER_EMAILS = app.POSTER_EMAILS, set()
        try:
            self.assertEqual(call("POST", "/api/posts", GOOD, ALICE)[0], 403)
        finally:
            app.POSTER_EMAILS = saved


if __name__ == "__main__":
    unittest.main()
