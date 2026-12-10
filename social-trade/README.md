# Social Trade

Members post the stock and option trades they are making, with the reasoning, at
https://socialtrade.ivarsolutions.net/ (feed) and https://socialtrade.ivarsolutions.net/entry.html (post a trade).

- **Feed** (`/`): public and read-only (no posting links, no sign-in, no owner buttons), newest first, 30 per page with "Show older trades". Each post shows the date and time in the viewer's time zone, Buy/Sell, ticker, quantity (shares or contracts), an Option tag, the comment and the author's Google name.
- **Entry** (`/entry.html`): Google sign-in (shared Daylog Cognito pool). Only accounts in the stack parameter `PosterEmails` may post, close or reopen (others see "This account can't post trades"; `GET /api/me` reports `can_post`). Then ticker, stock/option, quantity, buy/sell and a comment. After posting you stay on the page; the new trade is added to **Your trades** below the form, where the owner closes, reopens or deletes trades. The public feed doesn't link to this page.
- A post's owner can close it (closing price + optional note; the feed shows "Closed … at $X" with profit/loss, short for Sell posts), reopen it, or delete it. Nobody else can. The author's email is stored but never returned by the API.

One Python Lambda serves the pages, assets and the JSON API (same origin, no CORS). Pages load scripts only from this origin (Content-Security-Policy) and build posts with `textContent`, so posted text can't run as code.

| Route | Auth | What it does |
|---|---|---|
| `GET /api/posts?cursor=` | public | Newest posts, 30 per page, `cursor` for the next page |
| `POST /api/posts` | Google ID token | `ticker`, `asset` (stock/option), `quantity`, `price` (per share; premium per share for options), `side` (buy/sell), `comment` (3–1000 chars) |
| `DELETE /api/posts/{id}` | Google ID token | Only the author |
| `POST /api/posts/{id}/close` | Google ID token | Only the author, once: `close_price` (per share), optional `close_note` (≤500). Sets `closed_at` |
| `DELETE /api/posts/{id}/close` | Google ID token | Only the author: reopen (removes the close) |

Table: `id` key; `feed` ("all") + `created_at` on the `feed` index for newest-first paging. PITR on, kept if the stack is deleted.

## Deploy

```bash
./deploy.sh daylog-deploy-ravi-160275                       # keeps PosterEmails
./deploy.sh daylog-deploy-ravi-160275 social-trade PosterEmails=a@x.com,b@y.com   # change who can post
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```
