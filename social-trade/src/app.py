"""
Social Trade: people share the stock and option trades they are making, and why.

One Lambda behind an HTTP API (custom domain socialtrade.ivarsolutions.net) serves the pages and the
JSON API, so they share an origin and need no CORS.

Reading the feed is public. Posting needs Google sign-in through the shared Cognito user pool; API Gateway
checks the ID token on POST/DELETE and /api/me (JWT authorizer), and only accounts in POSTER_EMAILS may
post, close or reopen trades. A post shows the author's Google name, never their email. People can
delete only their own posts.

Routes:
  GET    /  /index.html          the public feed (read-only)
  GET    /entry.html             the owner's page: post a trade, and close/reopen/delete your trades
  GET    /app.css /common.js /posts.js /feed.js /entry.js   page assets
  GET    /config.js              sign-in settings for the pages
  GET    /health                 {"ok": true}
  GET    /api/me                 signed-in name/email and whether this account may post (signed in)
  GET    /api/posts?cursor=      newest posts first, 30 per page (public)
  POST   /api/posts              add a post (signed in): ticker, asset, quantity, price, side, comment
  DELETE /api/posts/{id}         delete your own post (signed in)
  POST   /api/posts/{id}/close   close your own trade: close_price, optional close_note (signed in)
  DELETE /api/posts/{id}/close   reopen your own closed trade (signed in)

Table: id (key), feed="all" + created_at on the "feed" index for newest-first paging.
"""

import base64
import datetime as dt
import json
import os
import re
import uuid
from decimal import Decimal, InvalidOperation

TABLE_NAME = os.environ.get("TABLE_NAME", "social-trade")
CLIENT_ID = os.environ.get("CLIENT_ID", "")
AUTH_DOMAIN = os.environ.get("AUTH_DOMAIN", "")
# Only these Google accounts may post, close or reopen trades. Empty means nobody can (fails closed).
POSTER_EMAILS = {e.strip().lower() for e in os.environ.get("POSTER_EMAILS", "").split(",") if e.strip()}
HERE = os.path.dirname(os.path.abspath(__file__))

FEED_INDEX = "feed"
PAGE_SIZE = 30
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
ID_RE = re.compile(r"^[0-9a-f]{16}$")
ASSETS = ("stock", "option")
SIDES = ("buy", "sell")
MIN_COMMENT, MAX_COMMENT = 3, 1000
MAX_QTY = Decimal("1000000000")
MAX_PRICE = Decimal("1000000")
MAX_CLOSE_NOTE = 500

STATIC = {
    "/app.css": "text/css; charset=utf-8",
    "/common.js": "text/javascript; charset=utf-8",
    "/feed.js": "text/javascript; charset=utf-8",
    "/posts.js": "text/javascript; charset=utf-8",
    "/entry.js": "text/javascript; charset=utf-8",
}
PAGES = {"/": "index.html", "/index.html": "index.html", "/entry.html": "entry.html"}

# Pages load scripts only from this origin, so a post can never run code even if escaping failed.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' https://ivarsolutions.net data:; "
       f"connect-src 'self' https://{AUTH_DOMAIN}; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

_table = None


def table():
    global _table
    if _table is None:
        import boto3
        _table = boto3.resource("dynamodb").Table(TABLE_NAME)
    return _table


# ------------------------------------------------------------------ helpers

def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def respond(status, body, content_type="application/json", cache="no-store"):
    headers = {"Content-Type": content_type, "Cache-Control": cache,
               "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}
    if content_type.startswith("text/html"):
        headers["Content-Security-Policy"] = CSP
        headers["X-Frame-Options"] = "DENY"
    return {"statusCode": status, "headers": headers,
            "body": json.dumps(body) if content_type == "application/json" else body}


def error(status, message):
    return respond(status, {"error": message})


def file_text(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return f.read()


def signed_in(event):
    """Claims from the ID token API Gateway already verified, or None. Fails closed if no authorizer ran."""
    claims = ((event.get("requestContext") or {}).get("authorizer") or {}).get("jwt", {}).get("claims") or {}
    if claims.get("token_use") != "id" or not claims.get("sub"):
        return None
    if str(claims.get("email_verified")).lower() != "true" or not claims.get("email"):
        return None
    return claims


def can_post(claims):
    return str(claims.get("email", "")).lower() in POSTER_EMAILS


NOT_ALLOWED = "This account can't post trades. Posting is limited to the site owner."


def display_name(claims):
    name = re.sub(r"\s+", " ", str(claims.get("name") or "")).strip()
    if not name:
        name = str(claims.get("email", "")).split("@")[0]
    return name[:60] or "Member"


def read_json(event):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    if len(raw) > 8192:
        return None
    try:
        body = json.loads(raw) if raw else {}
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def public(item):
    """What the feed shows: never the author's email."""
    qty = item["quantity"]
    return {
        "id": item["id"],
        "created_at": item["created_at"],
        "ticker": item["ticker"],
        "asset": item["asset"],
        "side": item["side"],
        "quantity": int(qty) if qty == qty.to_integral_value() else float(qty),
        "price": float(item["price"]) if "price" in item else None,
        "comment": item["comment"],
        "author": item.get("author_name", "Member"),
        "author_id": item["author_sub"],
        "closed_at": item.get("closed_at"),
        "close_price": float(item["close_price"]) if "close_price" in item else None,
        "close_note": item.get("close_note") or "",
    }


# ------------------------------------------------------------------ validation

def parse_price(value, what="price"):
    """(Decimal, None) or (None, error text). Same rules for the entry price and the closing price."""
    raw = str(value if value is not None else "").strip().replace(",", "").lstrip("$")
    if not raw:
        return None, f"Enter the {what}."
    try:
        price = Decimal(raw)
        if not price.is_finite() or price <= 0 or price > MAX_PRICE:
            raise InvalidOperation
    except InvalidOperation:
        return None, f"Enter a {what} greater than 0."
    if price.as_tuple().exponent < -4:
        return None, "Use at most 4 decimal places."
    return price, None


def clean_text(value):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(value or "")).replace("\r\n", "\n").strip()


class Invalid(ValueError):
    def __init__(self, fields):
        super().__init__("invalid")
        self.fields = fields


def post_fields(body):
    errors = {}
    ticker = str(body.get("ticker") or "").strip().upper().lstrip("$")
    if not ticker:
        errors["ticker"] = "Enter a ticker, like AAPL."
    elif not TICKER_RE.match(ticker):
        errors["ticker"] = "Use letters, digits, dot or dash (up to 10), like AAPL or BRK.B."

    asset = str(body.get("asset") or "").strip().lower()
    if asset not in ASSETS:
        errors["asset"] = "Choose stock or option."

    side = str(body.get("side") or "").strip().lower()
    if side not in SIDES:
        errors["side"] = "Choose buy or sell."

    qty = None
    raw = str(body.get("quantity") if body.get("quantity") is not None else "").strip().replace(",", "")
    if not raw:
        errors["quantity"] = "Enter the quantity."
    else:
        try:
            qty = Decimal(raw)
            if not qty.is_finite() or qty <= 0 or qty > MAX_QTY:
                raise InvalidOperation
            if qty.as_tuple().exponent < -4:
                errors["quantity"] = "Use at most 4 decimal places."
            elif asset == "option" and qty != qty.to_integral_value():
                errors["quantity"] = "Options are whole contracts."
        except InvalidOperation:
            errors["quantity"] = "Enter a quantity greater than 0."

    # Price per share. For options this is the premium per share, as options are quoted.
    price, err = parse_price(body.get("price"))
    if err:
        errors["price"] = err

    comment = clean_text(body.get("comment"))
    if len(comment) < MIN_COMMENT:
        errors["comment"] = "Say why you are making this trade."
    elif len(comment) > MAX_COMMENT:
        errors["comment"] = f"Keep the comment under {MAX_COMMENT} characters."

    if errors:
        raise Invalid(errors)
    return {"ticker": ticker, "asset": asset, "side": side, "quantity": qty, "price": price, "comment": comment}


# ------------------------------------------------------------------ feed paging

def encode_cursor(key):
    return base64.urlsafe_b64encode(json.dumps(key, separators=(",", ":")).encode()).decode().rstrip("=")


def decode_cursor(text):
    try:
        key = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except (ValueError, TypeError):
        return None
    ok = (isinstance(key, dict) and set(key) == {"id", "feed", "created_at"}
          and key["feed"] == "all" and ID_RE.match(str(key["id"])) and isinstance(key["created_at"], str))
    return key if ok else None


def list_posts(event):
    q = event.get("queryStringParameters") or {}
    kwargs = {"IndexName": FEED_INDEX, "KeyConditionExpression": "feed = :f",
              "ExpressionAttributeValues": {":f": "all"}, "ScanIndexForward": False, "Limit": PAGE_SIZE}
    if q.get("cursor"):
        start = decode_cursor(q["cursor"])
        if not start:
            return error(400, "That page link is out of date. Reload the feed.")
        kwargs["ExclusiveStartKey"] = start
    res = table().query(**kwargs)
    nxt = res.get("LastEvaluatedKey")
    return respond(200, {"posts": [public(i) for i in res.get("Items", [])],
                         "cursor": encode_cursor(nxt) if nxt else None})


def create_post(event, claims):
    body = read_json(event)
    if body is None:
        return error(400, "Send the post as a JSON object.")
    try:
        fields = post_fields(body)
    except Invalid as e:
        return respond(400, {"error": "Please check the highlighted fields.", "fields": e.fields})
    item = {"id": uuid.uuid4().hex[:16], "feed": "all", "created_at": now_iso(), **fields,
            "author_sub": claims["sub"], "author_name": display_name(claims),
            "author_email": str(claims["email"]).lower()}
    table().put_item(Item=item, ConditionExpression="attribute_not_exists(id)")
    return respond(201, public(item))


def delete_post(post_id, claims):
    from botocore.exceptions import ClientError
    try:
        table().delete_item(Key={"id": post_id}, ConditionExpression="author_sub = :s",
                            ExpressionAttributeValues={":s": claims["sub"]})
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return error(403, "You can delete only your own posts.")
        raise
    return respond(200, {"ok": True})


def close_post(post_id, claims, event):
    """The author records closing the trade: closing price, optional note, time now. Once only."""
    from botocore.exceptions import ClientError
    body = read_json(event)
    if body is None:
        return error(400, "Send the close as a JSON object.")
    errors = {}
    price, err = parse_price(body.get("close_price"), "closing price")
    if err:
        errors["close_price"] = err
    note = clean_text(body.get("close_note"))
    if len(note) > MAX_CLOSE_NOTE:
        errors["close_note"] = f"Keep the note under {MAX_CLOSE_NOTE} characters."
    if errors:
        return respond(400, {"error": "Please check the closing details.", "fields": errors})
    names, values = {"#n": "close_note"}, {":s": claims["sub"], ":t": now_iso(), ":p": price}
    update = "SET closed_at = :t, close_price = :p"
    if note:
        update += ", #n = :n"
        values[":n"] = note
    else:
        update += " REMOVE #n"
    try:
        res = table().update_item(
            Key={"id": post_id}, UpdateExpression=update, ExpressionAttributeNames=names, ExpressionAttributeValues=values,
            ConditionExpression="attribute_exists(id) AND author_sub = :s AND attribute_not_exists(closed_at)", ReturnValues="ALL_NEW")
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return error(409, "Only the person who posted a trade can close it, and only once. Refresh the feed.")
        raise
    return respond(200, public(res["Attributes"]))


def reopen_post(post_id, claims):
    """The author undoes a close (for example, a wrong closing price)."""
    from botocore.exceptions import ClientError
    try:
        res = table().update_item(
            Key={"id": post_id}, UpdateExpression="REMOVE closed_at, close_price, close_note",
            ConditionExpression="attribute_exists(id) AND author_sub = :s", ExpressionAttributeValues={":s": claims["sub"]},
            ReturnValues="ALL_NEW")
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return error(403, "Only the person who posted a trade can reopen it.")
        raise
    return respond(200, public(res["Attributes"]))


# ------------------------------------------------------------------ HTTP

def handle(event):
    method = event["requestContext"]["http"]["method"]
    path = event.get("rawPath", "/")

    if method == "GET":
        if path in PAGES:
            return respond(200, file_text(PAGES[path]), "text/html; charset=utf-8", "no-cache")
        if path in STATIC:
            return respond(200, file_text(path[1:]), STATIC[path], "public, max-age=300")
        if path == "/config.js":
            cfg = json.dumps({"clientId": CLIENT_ID, "authDomain": AUTH_DOMAIN}).replace("<", "\\u003c")
            return respond(200, f"window.SIGN_IN = {cfg};\n", "text/javascript; charset=utf-8", "no-cache")
        if path == "/health":
            return respond(200, {"ok": True})
        if path == "/api/posts":
            return list_posts(event)
        if path == "/api/me":
            claims = signed_in(event)
            if not claims:
                return error(401, "Sign in with Google.")
            return respond(200, {"name": display_name(claims), "email": str(claims["email"]).lower(), "can_post": can_post(claims)})
        return error(404, "Not found.")

    if path == "/api/posts" and method == "POST":
        claims = signed_in(event)
        if not claims:
            return error(401, "Sign in with Google to post.")
        if not can_post(claims):
            return error(403, NOT_ALLOWED)
        return create_post(event, claims)
    m = re.fullmatch(r"/api/posts/([^/]+)(/close)?", path)
    if m and method in ("DELETE", "POST"):
        claims = signed_in(event)
        if not claims:
            return error(401, "Sign in with Google.")
        post_id = m.group(1)
        if not ID_RE.match(post_id):
            return error(404, "That post no longer exists.")
        if m.group(2) and not can_post(claims):
            return error(403, NOT_ALLOWED)
        if m.group(2) and method == "POST":
            return close_post(post_id, claims, event)
        if m.group(2) and method == "DELETE":
            return reopen_post(post_id, claims)
        if method == "DELETE":
            return delete_post(post_id, claims)
    return error(404, "Not found.")


def handler(event, context):
    try:
        return handle(event)
    except Exception as e:  # never leak a stack trace to the page
        print(json.dumps({"message": "unhandled_error", "error": repr(e)}))
        return error(500, "Something went wrong. Try again.")
