<p align="center">
  <img src="https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/banner.png" alt="apiharvest" width="820">
</p>

<p align="center">
  <b>Reverse-engineer a web API by using the site, and keep the client working.</b>
</p>

<p align="center">
  <a href="https://github.com/Celentroft/apiharvest/actions/workflows/ci.yml"><img src="https://github.com/Celentroft/apiharvest/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://pypi.org/project/apiharvest/"><img src="https://img.shields.io/pypi/v/apiharvest" alt="PyPI"></a>
  <a href="https://pypi.org/project/apiharvest/"><img src="https://img.shields.io/pypi/pyversions/apiharvest" alt="Python versions"></a>
  <a href="https://github.com/Celentroft/apiharvest/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
</p>

<p align="center">
  <a href="https://github.com/Celentroft/apiharvest#install">Install</a> ·
  <a href="https://github.com/Celentroft/apiharvest#quick-start">Quick start</a> ·
  <a href="https://github.com/Celentroft/apiharvest#a-tour">Tour</a> ·
  <a href="https://github.com/Celentroft/apiharvest#the-python-client">Python client</a> ·
  <a href="https://github.com/Celentroft/apiharvest#ai-agents-mcp">MCP</a> ·
  <a href="https://github.com/Celentroft/apiharvest#commands">Commands</a> ·
  <a href="https://github.com/Celentroft/apiharvest#privacy">Privacy</a> ·
  <a href="https://github.com/Celentroft/apiharvest/blob/main/CHANGELOG.md">Changelog</a>
</p>

<!-- Demo video (motion design) goes here. -->

You click around a site in a browser window. apiharvest watches the requests, works out the API
behind them, and writes a typed Python client that signs in and chains the calls by itself.

![apiharvest record: routes appearing in the terminal while the site is browsed](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/record.png)

## Why

An undocumented API usually costs hours in DevTools: copying URLs by hand, guessing which fields
are optional, hunting for the call that gave a token. You end up with a throwaway script, no
types, no docs, and it breaks when the session expires.

apiharvest reads the traffic your browser already sees and gives you:

- **The routes**, templated (`/orders/{order_id}`), with typed schemas merged from every call.
- **The real data**: what each call sent, received and changed in the cookies, and which earlier
  answer gave each value.
- **A Python client that runs**: ids and CSRF tokens fetched when needed, sign-in renewed when the
  session ends, one-time codes included.
- **A way to know when it breaks**: `verify` calls the live site, `diff` compares two captures.
- **Standard outputs**: OpenAPI 3.1, a readable report, or tools for an AI agent over MCP.

It runs on your machine. There is no account and no LLM inside, and your captures are not
uploaded anywhere.

## Install

```console
pipx install apiharvest     # or: uv tool install apiharvest
```

Python 3.12 or newer, on Windows, macOS or Linux. Recording uses the Chrome, Edge, Chromium or
Brave you already have.

> **Newer than 0.3.0:** `traffic`, `login`, `diff`, `mcp`, the live view and `sign_in()` are not on
> PyPI yet. Until the next release, install from GitHub to get them:
> `uv tool install git+https://github.com/Celentroft/apiharvest`

## Quick start

**On a site of yours.** Browse, close the window, and use the client:

```console
apiharvest record shop.example.com
apiharvest sdk captures/shop.example.com.har -o client.py
apiharvest verify captures/shop.example.com.har
```

**Without a site.** Two captures are bundled: an invented shop, with a sign-in, tokens, cookies
and signatures, and [JSONPlaceholder](https://jsonplaceholder.typicode.com), a public test API.

```console
git clone https://github.com/Celentroft/apiharvest
cd apiharvest
uv sync
uv run apiharvest traffic examples/shop.har
uv run apiharvest verify examples/jsonplaceholder.har
```

## A tour

Every screen below is drawn from the two bundled captures: `record` replays the shop, and `diff`
compares it with a copy edited by hand.

### Record a site

`apiharvest record <url>` opens a separate browser window with an empty profile. While you browse,
the explorer fills up full screen: new routes are marked, and their schemas and code are one key
away. Close the window to save the capture.

No extension, no proxy, no certificate, and none of your own cookies.

### See the real traffic

Press `t` while recording, or run `apiharvest traffic capture.har`. It is the Network tab, rebuilt
for reversing an API.

![apiharvest traffic: what the sign-in of the shop sent, received and changed](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/traffic.png)

- **Readable data.** Bodies are trees. Long values are cut to the panel and `Enter` opens one
  whole. JWTs and base64 or URL-encoded JSON are decoded.
- **One group per action.** Calls are split where you paused, so a click and what it triggers read
  together. Assets and trackers stay hidden until you press `a`.
- **Cookies as they change**: set, changed, removed, or written by the page's own scripts.
- **Secrets are masked** until you press `m`.

Tab `4 Trace` answers the question that takes longest by hand: where does this value come from?

![Tab 4 Trace: the origin of every value the order sent](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/trace.png)

`← #4` means call 4 gave the value, `→ #10` means call 10 sends it back, and `g` goes there. Values
no answer gave are listed apart, with how they behave: the same in every call (a device id), a new
one each time (a signature), or the current time. Those are the ones you have to work out.

<details>
<summary>Keys of the traffic view</summary>

| Key | Action |
|---|---|
| `/` | Find every call that holds a word or a value: a path, a field, an id, a token |
| `1` to `4` | Data, headers, cookies, trace |
| `Tab`, then `Enter` | Go into the data, open a value or a list |
| `g` | Go to the call the pointed value comes from, or goes to |
| `m` | Show or hide passwords, tokens and cookies |
| `c` `p` | Copy the call as curl (bash) or Python, exactly as it was sent |
| `a` | Show every request |
| `t` | Back to the routes, on the one this call belongs to |
| `q` | Quit |

</details>

### Explore the API

`apiharvest explore capture.har` shows the API itself: endpoints on the left; on the right, the
response schema with an example, the request, the code, the OpenAPI fragment, and what to call
first.

![apiharvest explore: one endpoint of the shop and its response schema](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/explore.png)

The code tab writes ready-to-edit **Python or curl**. When an id comes from another endpoint, a
`GET` snippet calls that one first:

![Tab 3 Code: a snippet that reads the user id it needs before using it](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/flow.png)

<details>
<summary>Keys of the explorer</summary>

| Key | Action |
|---|---|
| `↑` `↓` or `j` `k` | Move between endpoints |
| `/` | Search by method, path, type or auth (`Esc` leaves) |
| `1` to `5` | Response, request, code, spec, flow |
| `l` | Switch between Python and curl |
| `c` | Copy the code, spec or route (needs a terminal with clipboard support) |
| `t` | The traffic view, on the latest call of this route |
| `f` `s` | While recording: follow new routes, stop |
| `q` | Quit |

</details>

### Check that it still works

A generated client is a guess until something calls it. `verify` calls its `GET` endpoints on the
live site, after you agree, and says which ones answer, changed shape or fail:

![apiharvest verify: eight endpoints answer, one could not be tried](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/verify.png)

`diff` compares two captures of the same site without sending anything:

![apiharvest diff: a field gone, a type changed and a new field sent](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/diff.png)

Both exit with code 1 when something breaks, so a scheduled run can tell you when the site moves.

<details>
<summary>More screens: <code>inspect</code> and <code>show</code></summary>

`apiharvest inspect examples/shop.har`: the whole API on one page, call chains included.

![apiharvest inspect: hosts, endpoints and call chains](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/inspect.png)

`apiharvest show examples/jsonplaceholder.har "GET /users/{user_id}"`: one endpoint in detail.

![apiharvest show: parameters and response schema of one endpoint](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/show.png)

</details>

## The Python client

```console
apiharvest sdk capture.har -o client.py
pip install httpx
```

```python
from client import Client

with Client() as api:
    api.list_user_todos()  # calls list_users() first and takes [0].id
    api.get_post(7)  # or pass your own
```

- One method per endpoint, a `TypedDict` for every schema, and `httpx` as the only dependency.
- Where pagination was observed, `iter_<name>()` walks every page.
- Ids are read from the endpoint that listed them. CSRF tokens and nonces are read from the page,
  header or cookie that carried them.
- **A write never picks its own target**: `delete_post()` without an id is an error, not the first
  post of the list.
- Headers the site checks (`Accept`, `X-Requested-With`, `Origin`…) are sent back.

### Signing in, and staying signed in

When the capture shows the sign-in (record from the sign-in page), the client gets a `sign_in()`
method with the arguments that request takes:

```python
with Client() as api:
    api.sign_in(email=EMAIL, password=PASSWORD, session_file="session.json")
    api.list_projects()  # still works tomorrow
```

When a call is refused because the session ran out (401, 419, or a redirect to the sign-in page),
the client signs in again, reads a fresh CSRF token if the site wants one, and repeats the call. It
does this once per refusal, never in a loop, and a write is only repeated when the site rejected
it. With `session_file=`, later runs reuse the session instead of signing in each time.

| The site asks for | What to do |
|---|---|
| A password, in JSON or an HTML form | `sign_in(...)` |
| A code from an authenticator app | `sign_in(..., totp_secret=SECRET)`: the client computes it |
| A code by SMS or email | `sign_in(..., code=lambda: input("code: "))` |
| A CAPTCHA, a security key, "sign in with…" | `apiharvest login`: do it yourself, once |

`login` opens a separate window, waits for you to sign in and close it, and keeps only the session:

```console
apiharvest login shop.example.com
```

```python
with Client(session_file="captures/shop.example.com.session.json") as api:
    api.list_projects()
```

That session ends when the site says so: run `login` again then. A session file is only ever used
with the site it came from.

### Generating again

Run `sdk` over the same file after a new capture and the method names stay, the ones you renamed by
hand included. New endpoints get new names, and the ones that are gone are listed. Other edits to
the file are overwritten. `--no-keep-names` starts afresh.

## AI agents: MCP

`apiharvest mcp` serves the captured API as tools over the
[Model Context Protocol](https://modelcontextprotocol.io): one tool per endpoint, with its arguments
typed and its call chains followed. With Claude Code, for example:

```console
claude mcp add shop -- apiharvest mcp captures/shop.example.com.har
```

- **Only reads by default.** Endpoints that write, and `GET` paths that say they change something
  (`/logout`, `/delete`…), are offered only with `--allow-writes`.
- Calls are signed with the capture's session, with `--session-file` (from `login`), or by signing
  in (`--sign-in`).
- The agent never sees those credentials. It does see **what the site answers**: if the agent's
  model runs elsewhere, that data goes there.

## Commands

| Command | What you get |
|---|---|
| `apiharvest record shop.example.com` | A capture of what you do in a separate browser window |
| `apiharvest login shop.example.com` | A session file, after you sign in by hand |
| `apiharvest traffic capture.har` | Every call with its real data, and where each value went |
| `apiharvest explore capture.har` | The full-screen explorer |
| `apiharvest inspect capture.har` | Hosts, endpoints, statuses, return types, auth and chains on one page |
| `apiharvest show capture.har users` | Matching endpoints in detail, schemas as trees |
| `apiharvest sdk a.har b.har -o client.py` | The Python client |
| `apiharvest spec capture.har -o openapi.yaml` | OpenAPI 3.1 (`.json` extension or `-f json` for JSON) |
| `apiharvest report capture.har -f md -o API.md` | A report: `text`, `md`, `json` or `ndjson` (one endpoint per line, for `jq`) |
| `apiharvest verify capture.har` | Which endpoints answer today, which fail, which changed shape |
| `apiharvest diff old.har new.har` | What changed between two captures, and what breaks |
| `apiharvest mcp capture.har` | The API as tools for an AI agent |

Commands that read one API accept several captures of the same site and merge them: the more calls
they see, the less they have to guess. `apiharvest <command> --help` lists every option.

| Common option | What it does |
|---|---|
| `-H, --host` | Keep only these hosts (repeatable, wildcards: `*.example.com`) |
| `-A, --all-hosts` | Keep every host. Each path gets its own `servers` entry |
| `-t, --template` | Force a route, `-t '/repos/{owner}/{repo}'`, or a prefix, `-t '/{owner}/{repo}/**'` |
| `--param-threshold N` | How many same-shape sibling words turn a segment into a parameter (default 8, `0` = never) |
| `--no-enums` | No enums and no union tags: no observed string value reaches the output |
| `--svg view.svg` | `inspect` and `show`: save the view as an image |
| `-o, --output` | Write to a file instead of the terminal |
| `apiharvest -q <command>` | Results only: no banner, progress or notes |

<details>
<summary><b><code>record</code> in detail</b></summary>

- The capture has what a default DevTools export leaves out: cookies and `Authorization` headers,
  along with response bodies and WebSocket messages.
- Passwords typed into forms are blanked. Cookies and tokens are not: **the file is your session**,
  so do not share or commit it.
- `--no-live` keeps the terminal as it is instead of opening the full-screen view.
- Some sign-in providers refuse a browser that another program can drive. Export a HAR from your
  own browser there.

</details>

<details>
<summary><b><code>verify</code> in detail</b></summary>

- **Only `GET` requests are sent**, one at a time, after you agree (`--yes` skips the question). A
  `GET` whose path says it changes something (`/logout`, `/delete`…) is left out. A site can still
  hide a change behind an innocent `GET`: use a test account if in doubt.
- Calls are signed with the cookies and tokens of the capture (`--no-session` to go without). They
  go only to the site and the hosts the capture sent them to.
- Captured sessions expire. With `--sign-in`, the client signs in by itself first, with
  `APIHARVEST_USERNAME` and `APIHARVEST_PASSWORD` (or typed when asked), and
  `APIHARVEST_TOTP_SECRET` when the site wants a one-time code. Signing in is then the only write
  sent. `--session-file` uses the session `login` saved instead.
- It exits with code 1 when a call fails (`--strict`: also when an answer changed).
  `-o results.json` keeps the details; `--limit` and `--delay` keep it polite.

</details>

<details>
<summary><b><code>diff</code> in detail</b></summary>

- Breaking: a field that is gone or has another type, a request that needs something new, an
  endpoint that no longer succeeds. Only names are printed.
- Record both captures the same way (both signed in, say), or what only signed-in users see reads
  as gone.
- `-o changes.json` saves the list.

</details>

<details>
<summary><b>Capturing from your own browser</b></summary>

1. Open DevTools (F12) and go to **Network**. Tick **Preserve log**, then use the site normally.
2. Click the **Export HAR** icon (the down arrow), or right-click a request and choose
   **Save all as HAR**.
3. To have authentication detected, first enable **Allow to generate HAR with sensitive data**
   (DevTools settings, Network) and export with sensitive data. Keep that file private.

</details>

## What it understands

| Traffic | What you get |
|---|---|
| REST / JSON | Templated routes, typed schemas |
| **GraphQL** (POST, GET, batched, persisted) | One operation per `operationName` or root field |
| **JSON-RPC** (single and batched) | One operation per method, answers matched by `id` |
| **WebSocket** (incl. socket.io frames) | Client and server message schemas, under `x-websockets` |
| **Server-sent events** | Schema of one event |
| `multipart/form-data` | Field names and types, files as `binary` (contents never kept) |
| Forms, NDJSON, JSONP, XML, `)]}'`-prefixed JSON | Decoded and typed like JSON |
| protobuf, gRPC-web, MessagePack | The call is listed, the body is documented as binary |

<details>
<summary><b>Routes</b></summary>

- `/users/42/posts` and `/users/7/posts` become **`/users/{user_id}/posts`**. Integers, UUIDs,
  hex/ObjectIds, `cus_…`-style ids, JWTs, emails and long tokens are detected.
- **Value segments fold, even without ids.** With enough same-shape siblings,
  `/repos/torvalds/linux` and `/repos/antirez/redis` become `/repos/{repo}/{param}`. Collection
  names (`/posts/{id}`, `/users/{id}`) never fold together.
- Words like `/users/me` survive next to `/users/{user_id}`. A leading `/1/` is read as an API
  version, not an id.
- Explicit routes when you know better: `-t '/repos/{owner}/{repo}'` (most specific wins). A
  trailing `/**` makes a prefix rule: it names the leading values and templates the rest as usual.
  `inspect` suggests one when many routes share a literal prefix.

</details>

<details>
<summary><b>Schemas</b></summary>

- Responses and request bodies are merged across every call, with optional vs required fields,
  nullable values, `integer` / `number` / `int64`, and formats (`date-time`, `date`, `time`,
  `uuid`, `email`, `uri`, `ipv4`, `ipv6`).
- **Enums** like `status: "open" | "closed"` and **tagged unions** like `oneOf` + `discriminator`
  on `type` / `kind` / `__typename`.
- **ID-keyed maps** (`{"1042": {…}}`) become `additionalProperties`, not hundreds of fields.
- Named, deduplicated **components**: `GET /users/{id}` gives `User`, nested objects give
  `UserAddress`, and identical shapes share one schema.

</details>

<details>
<summary><b>Auth, pagination and noise</b></summary>

- **Auth**: Bearer (with JWT detection), Basic, API keys in headers, query or cookies. These become
  `securitySchemes`. Only names are kept, never values.
- **Custom headers** the API expects (`x-client-version`…), with browser and tracing noise removed.
- **Pagination**: page, offset, cursor, `Link: rel="next"`, or `next` / `has_more` in the response
  (`x-pagination`).
- **Noise**: assets, CORS preflights, media streams, failed requests, `sendBeacon` analytics and
  speculation rules are dropped. HTML fragments loaded by scripts, redirects under an API prefix
  and HTML sign-in forms are kept. The busiest API host is kept by default (`--host`,
  `--all-hosts`).

</details>

### Limits

- It only knows what you browsed. A page you did not open is an endpoint it has not seen.
- Values the page computes, such as request signatures, are pointed out but not worked out: the
  client takes them as arguments. One the page hashed or encrypted shows as given by no answer.
- The client is in Python, and WebSocket channels are documented but not part of it.
- It does not get past CAPTCHAs or bot protection.
- `record` sees browser traffic only. For a mobile app, use a proxy that exports HAR.

## Privacy

**No captured id, token, cookie or body is written to a spec, report, client or printed text.** Path
segments and object keys that hold data (ids, emails, tokens, and whatever a body names as an `id`
or `slug`) are templated. Uploaded file names and contents are dropped.

Three things do hold your data:

| What | Where it stays |
|---|---|
| The capture (`.har`) | On your disk. It is your live session: never share or commit it |
| The session file of `login` and `session_file=` | On your disk, without your password. Readable by you only on Linux and macOS: keep it out of git |
| The traffic view | On your screen. Secrets are masked by the name of their field until you press `m`, so an oddly named one can be readable. What you copy from it holds the real values |

`mcp` also passes the site's answers to the agent that asked.

<details>
<summary><b>Observed strings that do appear in the outputs</b></summary>

- GraphQL operation names and JSON-RPC method names;
- enum values and union tags that look like words (letters, no digits, not id- or token-shaped);
- GraphQL query documents, when no string, long number or id is written into them;
- constant request headers (`Accept`, `X-Requested-With: XMLHttpRequest`) and the site's origin.

`--no-enums` removes enum values, union tags and GraphQL documents. A value nothing marks as data
can still read like a route word: check a generated file before you share it.

</details>

Found a captured value that reaches an output? See
[SECURITY.md](https://github.com/Celentroft/apiharvest/blob/main/SECURITY.md).

### Responsible use

Use apiharvest on traffic you captured yourself, on services you are allowed to automate, and
respect their terms. It does not bypass authentication, rate limits or bot protection. `verify`,
`mcp` and the generated client send real requests.

## How it works

```
HAR ─► ingest (parse, decode, filter, pick host) ─► infer (route trie, schema merge, auth, paging)
                                                         │
                                                      ApiModel ─► OpenAPI 3.1 ─► report (text · md · json · ndjson)
                                                                                    ├──► Python client ─► verify, mcp
                                                                                    └──► terminal UI (rich, textual)
```

- **Routes**: per host, every path goes into a trie. Bottom-up, children that look like identifiers
  fold into one parameter node and their subtrees merge. Plain words fold when enough siblings
  share a structure, with names ignored. Parameter names come from the preceding segment
  (`categories` gives `{category_id}`).
- **Chains**: responses are walked in time order. A request value found in an earlier answer is
  linked to it. A value sent before any answer held it is the client's own, not a chain. Short
  values (`1`, `en`) also need the names to agree (`post_id` and the `id` of `/posts`).
- **Schemas**: a `Shape` accumulates every value seen at one position: types, key presence, formats,
  bounded string counts, and sub-shapes per union tag. Shapes merge, so the result doesn't depend on
  request order.

It is deterministic: the same capture gives the same output. See what it writes for JSONPlaceholder:
[the OpenAPI spec](https://github.com/Celentroft/apiharvest/blob/main/examples/jsonplaceholder.openapi.yaml) and
[the report](https://github.com/Celentroft/apiharvest/blob/main/examples/jsonplaceholder.md).

<details>
<summary><b>Terminal support</b></summary>

apiharvest uses one fixed palette, so it looks the same everywhere. Progress and notes go to stderr,
so the output of `spec` and `report` can be piped safely.

- **Best**: Windows Terminal (the default on Windows 11), the VS Code terminal, iTerm2, WezTerm,
  kitty, GNOME Terminal, Konsole. A font such as Cascadia Code, JetBrains Mono or Fira Code shows
  every glyph.
- **VS Code** shifts colors to raise contrast. For the exact palette, set
  `"terminal.integrated.minimumContrastRatio": 1`.
- **Classic `cmd.exe` / `powershell.exe` windows** are detected: apiharvest switches to glyphs their
  fonts have (`√` instead of `✓`, square corners, a simpler spinner).
- **macOS Terminal.app** shows 256 colors: close to the palette, slightly flatter.
- `NO_COLOR=1` turns colors off and `FORCE_COLOR=1` forces them, for example in CI logs.
  `APIHARVEST_GLYPHS=fancy|safe|ascii` picks a glyph set by hand.

</details>

## Roadmap

- [x] HAR to OpenAPI 3.1, reports, auth and pagination detection
- [x] Python client with call chains, GraphQL, JSON-RPC, WebSocket, full-screen explorer
- [x] `record` and `verify`: capture in one command, check the client live
- [x] Clients that sign in again by themselves, `login`, one-time codes, `diff`, MCP
- [x] Live view and `traffic`: real data, cookie changes and the origin of every value
- [ ] Tests generated from captured responses
- [ ] Native mitmproxy flow files

## Contributing

Bug reports, ideas and pull requests are welcome: start with
[CONTRIBUTING.md](https://github.com/Celentroft/apiharvest/blob/main/CONTRIBUTING.md). Never attach
a real capture to an issue.

```console
uv sync
uv run pytest
uv run ruff check && uv run ruff format --check && uv run pyright
uv run python scripts/record_example.py   # record the example capture again
uv run python scripts/screenshot.py       # redraw docs/*.png
```

## License

[MIT](https://github.com/Celentroft/apiharvest/blob/main/LICENSE)
