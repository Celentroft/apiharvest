# apiharvest

[![CI](https://github.com/Celentroft/apiharvest/actions/workflows/ci.yml/badge.svg)](https://github.com/Celentroft/apiharvest/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/apiharvest)](https://pypi.org/project/apiharvest/)
[![Python](https://img.shields.io/pypi/pyversions/apiharvest)](https://pypi.org/project/apiharvest/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/Celentroft/apiharvest/blob/main/LICENSE)

**Reverse-engineer any web API by using the site, and keep the client working.**
Browse it in a window apiharvest opens and **watch the routes appear as you click**. You get a
**Python client that signs in, and signs in again by itself when the session runs out**, two-factor
codes included, with typed schemas, pagination and **call chains**. Check it against the live
site, see what a new version of the site breaks, hand the API to an AI agent over **MCP**, or
take an OpenAPI 3.1 spec or a readable report.
Local and deterministic: no LLM inside, no account; your captures never leave your machine.

<!-- Demo video (motion design) goes here. -->

![apiharvest record: routes appearing while the site is browsed](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/live.svg)

```console
$ apiharvest record shop.example.com      # browse, sign in, close the window
$ apiharvest login shop.example.com       # sign in by hand once, keep the session
$ apiharvest verify capture.har --sign-in # sign in, then call the client on the live site
$ apiharvest mcp capture.har              # the API as tools for an AI agent
$ apiharvest diff old.har new.har         # what changed, and what breaks
$ apiharvest traffic capture.har          # every call with its data, cookies and links
$ apiharvest explore capture.har          # full-screen browser for the whole API
$ apiharvest inspect capture.har          # colourful overview in the terminal
$ apiharvest show capture.har "GET /users/{user_id}"   # schemas as trees
$ apiharvest sdk capture.har -o client.py # a Python client that runs
$ apiharvest spec capture.har -o openapi.yaml
$ apiharvest report capture.har -f md -o API.md
```

## Why

Reversing an undocumented API usually means hours in DevTools, copying URLs by hand and
guessing which fields are optional. Then you end up with a throwaway script, no docs and no types.

apiharvest reads what your browser already recorded and works it out.

## A client that stays alive

A client written from a capture usually dies twice: when the session expires, and when the
site changes.

**The session.** When the capture shows the sign-in (record from the sign-in page), the
client gets a `sign_in()` method, with the arguments that request takes:

```python
from client import Client

with Client() as api:
    api.sign_in(email=EMAIL, password=PASSWORD, session_file="session.json")
    api.list_projects()  # still works tomorrow
```

When a call is refused because the session ran out (401, 419, or a redirect to the sign-in
page), the client signs in again from a clean slate, reads a fresh CSRF token if the site
wants one, and repeats the call. It does this once per refusal, never in a loop, and a write
is only repeated when the site rejected it. With `session_file=`, later runs reuse the
session instead of signing in each time.

It covers a JSON login or an HTML form with a password, and the one-time code that may follow.
Give the secret your authenticator app was given and the client computes the code itself (TOTP),
or give a function that asks for it (a code received by SMS or email):

```python
api.sign_in(email=EMAIL, password=PASSWORD, totp_secret=SECRET)
api.sign_in(email=EMAIL, password=PASSWORD, code=lambda: input("code: "))
```

**CAPTCHAs, security keys, "sign in with…" buttons:** do those yourself, once. `login` opens a
separate window, waits for you to sign in and close it, and keeps only the session:

```console
$ apiharvest login shop.example.com
  ✓ session → captures/shop.example.com.session.json
```

```python
with Client(session_file="captures/shop.example.com.session.json") as api:
    api.list_projects()
```

That session ends when the site says so: run `login` again then. Some sign-in providers refuse
a browser that another program can drive. A session file is only ever used with the site it
came from.

**The site.** `diff` compares two captures and exits 1 when something breaks:

```console
$ apiharvest diff january.har today.har
  GET    /api/invoices
      ✗ [].total: number became string

  1 breaking · 0 other changes
```

A field gone or of another type, a request that needs something new, an endpoint that no
longer succeeds. Only names are printed, and nothing is sent. Record both captures the same
way (both signed in, say), or what only signed-in users see reads as gone.

**Your code.** Generate again over the same file and the method names stay, the ones you renamed
by hand included. New endpoints get new names, and the ones that are gone are listed:

```console
$ apiharvest sdk today.har -o client.py
  note 14 method names kept; 2 new; 1 gone: get_invoice
```

(Other edits to the file are overwritten. `--no-keep-names` starts afresh.)

## For AI agents: MCP

`apiharvest mcp` serves the captured API as tools over the
[Model Context Protocol](https://modelcontextprotocol.io): one tool per endpoint, with its
arguments typed and its call chains followed.

```console
claude mcp add shop -- apiharvest mcp captures/shop.example.com.har
```

- **Only reads by default.** Endpoints that write, and `GET` paths that say they change something
  (`/logout`, `/delete`…), are offered only with `--allow-writes`.
- Calls are signed with the capture's session, with `--session-file` (from `login`), or by
  signing in (`--sign-in`, with `APIHARVEST_USERNAME`, `APIHARVEST_PASSWORD` and, for
  two-factor codes, `APIHARVEST_TOTP_SECRET`).
- The agent never sees those credentials. It does see **what the site answers**: if the agent's
  model runs elsewhere, that data goes there.

## Record, generate, verify

```console
apiharvest record shop.example.com
apiharvest sdk captures/shop.example.com.har -o client.py
apiharvest verify captures/shop.example.com.har
```

A generated client is a guess until something calls it. `verify` calls it:

```console
$ apiharvest verify examples/jsonplaceholder.har
  note 8 GET requests (plus those that fetch ids) to https://jsonplaceholder.typicode.com, without credentials. Writes are never sent.
  Send them? [y/N]: y
  ✓ GET    /posts  200  0.02s
  ✓ GET    /posts/{post_id}  200  0.02s
  ✓ GET    /users/{user_id}/todos  200  0.03s
  …
  - GET    /albums/{album_id}/photos
      needs an argument nothing in the capture gives

  8 ok · 0 changed · 0 failed · 1 not tried
```

### `record`: no DevTools, no export

- It drives the Chrome, Edge, Chromium or Brave you already have, in a separate window with an
  empty profile: no extension, no proxy, no certificate, and none of your own cookies.
  Close the window (or press Ctrl+C) to save `captures/<host>.har`.
- In a terminal, the explorer fills up **full screen while you browse**: new routes are marked,
  their schemas and code are one key away, and it stays open on the result. `f` follows new
  routes, `s` stops, `q` stops and quits. `--no-live` keeps the terminal as it is.
- `t` switches to the **traffic view**: every call as it happens, with the data it carries.
- The capture has what a default DevTools export leaves out: cookies and `Authorization`
  headers, along with response bodies and WebSocket messages.
- Passwords typed into forms are blanked. Cookies and tokens are not: **the file is your
  session**, so do not share or commit it.
- Some sign-in providers may refuse a browser that another program can drive. Export a HAR
  from your own browser there.

### `verify`: does the client still work?

- **Only `GET` requests are sent**, one at a time, after you agree (`--yes` to skip the
  question). A `GET` whose path says it changes something (`/logout`, `/delete`…) is left out.
  A site can still hide a change behind an innocent `GET`: use a test account if in doubt.
- Calls are signed with the cookies and tokens of the capture (`--no-session` to go without).
  They go only to the site and the hosts the capture sent them to.
- Captured sessions expire. With `--sign-in`, the client signs in by itself first, with
  `APIHARVEST_USERNAME` and `APIHARVEST_PASSWORD` (or typed when asked), and
  `APIHARVEST_TOTP_SECRET` when the site wants a one-time code, so a scheduled run keeps
  working. Signing in is then the only write sent. `--session-file` uses the session `login`
  saved instead.
- Each endpoint is `ok`, `changed` (a field is gone or has another type), `failed`, or not
  tried, with the reason. Only routes, statuses and field names are printed.
- It exits 1 when a call fails (`--strict`: also when an answer changed), so a scheduled run
  tells you when the site moves. `-o results.json` keeps the details; `--limit` and `--delay`
  keep it polite.

## From capture to working client

Knowing the routes is not enough to call them. `GET /users/{user_id}/todos` needs a `user_id`,
a write needs the CSRF token of the page, everything needs the bearer token that a login gave.
apiharvest traces where each value was read, and writes a client that reads it the same way.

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

- One method per endpoint, `TypedDict` types for every schema, `httpx` as the only dependency.
  Where pagination was observed, `iter_<name>()` walks every page.
- Ids are read from the endpoint that listed them. CSRF tokens and nonces are read from the
  page, header or cookie that carried them. A login keeps its token or session cookie for
  later calls, HTML sign-in forms included.
- **A write never picks its own target**: `delete_post()` without an id is an error, not the
  first post of the list.
- Headers the site checks (`Accept`, `X-Requested-With`, `Origin`, …) are sent back.

The same chains show up in `inspect`, in `show`, in the explorer (tab `5 Flow`), in the code
snippets, and in the spec as OpenAPI `links`.

![A snippet that reads the id it needs first](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/flow.svg)

### What it understands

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

WebSocket messages need a capture that includes them (Chrome and Edge do).

### Routes

- `/users/42/posts` and `/users/7/posts` become **`/users/{user_id}/posts`**. Integers, UUIDs,
  hex/ObjectIds, `cus_…`-style ids, JWTs, emails and long tokens are detected.
- **Value segments fold, even without ids.** With enough same-shape siblings,
  `/repos/torvalds/linux` and `/repos/antirez/redis` become `/repos/{repo}/{param}`.
  Collection names (`/posts/{id}`, `/users/{id}`) never fold together.
- Words like `/users/me` survive next to `/users/{user_id}`. A leading `/1/` is read as an
  API version, not an id.
- Explicit routes when you know better: `-t '/repos/{owner}/{repo}'` (most specific wins).
  A trailing `/**` makes a prefix rule: `-t '/{owner}/{repo}/**'` names the leading values and
  templates the rest as usual. `inspect` suggests one when many routes share a literal prefix.

### Schemas

- Responses and request bodies are merged across every call, with optional vs required
  fields, nullable values, `integer` / `number` / `int64`, and formats (`date-time`, `date`,
  `time`, `uuid`, `email`, `uri`, `ipv4`, `ipv6`).
- **Enums** like `status: "open" | "closed"` and **tagged unions** like
  `oneOf` + `discriminator` on `type` / `kind` / `__typename`.
- **ID-keyed maps** (`{"1042": {…}}`) become `additionalProperties`, not hundreds of fields.
- Named, deduplicated **components**: `GET /users/{id}` gives `User`, nested objects give
  `UserAddress`, and identical shapes share one schema.

### Everything around the call

- **Auth**: Bearer (with JWT detection), Basic, API keys in headers, query or cookies.
  These become `securitySchemes`. Only names are kept, never values.
- **Custom headers** the API expects (`x-client-version`, …), with browser and tracing
  noise removed.
- **Pagination**: page, offset, cursor, `Link: rel="next"`, or `next` / `has_more` in the
  response (`x-pagination`).
- **Noise filtering**: assets, CORS preflights, media streams, failed requests, beacons
  (`sendBeacon` analytics) and speculation rules are dropped. HTML fragments loaded by scripts,
  redirects under an API prefix and HTML sign-in forms are kept. A cached `304` that still
  holds its body counts as `200`. The busiest API host is kept by default (`--host`,
  `--all-hosts`).

## Install

```console
pipx install apiharvest     # or: uv tool install apiharvest
```

Or straight from GitHub:

```console
uv tool install git+https://github.com/Celentroft/apiharvest
```

Python 3.12 or newer.

## Usage

The short way is `apiharvest record <url>`. To capture from your own browser instead:

1. Open DevTools (F12) and go to **Network**. Tick **Preserve log**, then use the site normally.
2. Click the **Export HAR** icon (the down arrow), or right-click a request and choose
   **Save all as HAR**.
   To have authentication detected, first enable **Allow to generate HAR with sensitive
   data** (DevTools settings, Network) and export with sensitive data. Keep that file private.
3. Run. Every command takes several captures of the same site and merges them: the more
   calls it sees, the less it has to guess.

| Command | What you get |
|---|---|
| `apiharvest record shop.example.com` | A capture of what you do in a separate browser window |
| `apiharvest login shop.example.com` | A session file, after you sign in by hand |
| `apiharvest mcp capture.har` | The API as tools for an AI agent |
| `apiharvest verify capture.har` | Which endpoints answer today, which fail, which changed shape |
| `apiharvest diff old.har new.har` | What changed between two captures, and what breaks |
| `apiharvest traffic capture.har` | Every call with its real data, and where each value went (see below) |
| `apiharvest explore capture.har` | Full-screen explorer (see below) |
| `apiharvest inspect capture.har` | Summary panel, hosts, every endpoint with statuses, return types, auth and paging notes |
| `apiharvest show capture.har users` | Details of matching endpoints: parameters, body and responses as schema trees |
| `apiharvest sdk a.har b.har -o client.py` | Python client: types, methods, chains, pagination |
| `apiharvest spec capture.har -o openapi.yaml` | OpenAPI 3.1 (`.json` extension or `-f json` for JSON) |
| `apiharvest report capture.har -f FORMAT` | `text`, `markdown`/`md`, `json`, or `ndjson` (one endpoint per line, for `jq`) |

### The traffic view

The Network tab, rebuilt for reversing an API. `apiharvest traffic capture.har` opens it, and
`t` switches to it from the explorer or while recording. Try it on an invented shop:
`apiharvest traffic examples/shop.har`.

![apiharvest traffic: one call of the invented shop, with its data and its links](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/traffic.svg)

- **The data, readable.** What was sent and received as a tree. Long values are cut to the
  panel, `Enter` opens one whole, and base64 or URL-encoded JSON and JWTs are decoded.
- **Where each value comes from.** `← #4` next to a value: an earlier answer gave it.
  `→ #9`: a later call sends it back. `g` goes there, tab `4 Trace` lists them all.
- **What you have to work out.** Values no answer ever gave are listed apart, with how they
  behave: the same in every call, a new one each time (a signature, a nonce), the current time.
- **Cookies as they change.** Set, changed, removed, or written by the page's own scripts, and
  the whole jar after each call.
- **One group per action.** Calls are split where you paused, so a click and what it triggers
  read together. Assets and trackers are hidden until you press `a`.

| Key | Action |
|---|---|
| `/` | Find every call that holds a word or a value: a path, a field, an id, a token |
| `1` to `4` | Data, headers, cookies, trace |
| `Tab`, then `Enter` | Go into the data, open a value or a list |
| `g` | Go to the call the pointed value comes from, or goes to |
| `m` | Show passwords, tokens and cookies, masked by default |
| `c` `p` | Copy the call as curl (bash) or Python, exactly as it was sent |
| `a` | Show every request |
| `t` | Back to the routes, on the one this call belongs to |

Values are matched as they are: one the page hashed or encrypted before sending it shows as
given by no answer.

### The explorer

`apiharvest explore capture.har` opens the whole API in your terminal: endpoints grouped on
the left; on the right, the response tree with an example body, the request, ready-to-edit
**Python (httpx) or curl code**, the OpenAPI fragment, and what to call first.

![apiharvest explore on the bundled JSONPlaceholder capture](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/explore.svg)

| Key | Action |
|---|---|
| `↑` `↓` or `j` `k` | Move between endpoints |
| `/` | Search by method, path, type or auth (`Esc` leaves) |
| `1` to `5` | Response, request, code, spec, flow |
| `l` | Switch between Python and curl |
| `c` | Copy the code, spec or route (needs a terminal with clipboard support) |
| `t` | The traffic view, on the latest call of this route |
| `q` | Quit |

Code and examples use placeholders built from types, with secrets read from environment
variables. When a value comes from another endpoint, a `GET` snippet calls that one first. `--no-animate` skips the opening animation.

Common options:

| Option | What it does |
|---|---|
| `-H, --host` | Keep only these hosts (repeatable, wildcards: `*.example.com`). |
| `-A, --all-hosts` | Keep every host. Each path gets its own `servers` entry. |
| `-t, --template` | Force a route, e.g. `-t '/repos/{owner}/{repo}'`, or a prefix: `-t '/{owner}/{repo}/**'`. |
| `--param-threshold N` | How many same-shape sibling words turn a segment into a parameter (default 8, `0` = never). |
| `--no-enums` | No enums and no union tags: no observed string reaches the output. |
| `--inline` (`spec`) | Inline schemas instead of `components`. |
| `-o, --output` | Write to a file instead of stdout. |

Any view can be saved as an image with `--svg view.svg`, sized to its content (handy for
READMEs, issues and slides). `-q` keeps only the results: no banner, progress or notes.

![apiharvest show on GET /users/{user_id}](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/show.svg)

Try it on the bundled capture of [JSONPlaceholder](https://jsonplaceholder.typicode.com):

```console
apiharvest inspect examples/jsonplaceholder.har
```

Outputs are committed:
[`examples/jsonplaceholder.openapi.yaml`](https://github.com/Celentroft/apiharvest/blob/main/examples/jsonplaceholder.openapi.yaml) and
[`examples/jsonplaceholder.md`](https://github.com/Celentroft/apiharvest/blob/main/examples/jsonplaceholder.md).

## Terminal look

apiharvest uses one fixed palette of hex colors, so it looks the same everywhere instead of
borrowing your terminal theme's idea of "green" or "magenta". Progress and notes go to stderr,
so `spec` and `report` output can be piped safely.

- **Best**: Windows Terminal (the default on Windows 11), the VS Code terminal, iTerm2,
  WezTerm, kitty, GNOME Terminal, Konsole. A font such as Cascadia Code, JetBrains Mono or
  Fira Code shows every glyph.
- **VS Code** shifts colors to raise contrast. For the exact palette, set
  `"terminal.integrated.minimumContrastRatio": 1`.
- **Classic `cmd.exe` / `powershell.exe` windows** are detected: apiharvest switches to
  glyphs their fonts have (`√` instead of `✓`, square corners, a simpler spinner).
- **macOS Terminal.app** shows 256 colors: close to the palette, slightly flatter.
- `NO_COLOR=1` turns colors off and `FORCE_COLOR=1` forces them, for example in CI logs.
  `APIHARVEST_GLYPHS=fancy|safe|ascii` picks a glyph set by hand.

## How it works

```
HAR ─► ingest (parse, decode, filter, pick host) ─► infer (route trie, schema merge, auth, paging)
                                                         │
                                                      ApiModel ─► OpenAPI 3.1 ─► report (text · md · json · ndjson)
                                                                                    ├──► Python client
                                                                                    └──► terminal UI (rich, textual)
```

- **Routes**: per host, every path goes into a trie. Bottom-up, children that look like
  identifiers fold into one parameter node and their subtrees merge. Plain words fold when
  enough siblings share a structure, with names ignored. Parameter names come from the
  preceding segment (`categories` gives `{category_id}`).
- **Chains**: responses are walked in time order. A request value found in an earlier answer
  is linked to it. A value sent before any answer held it is the client's own, not a chain.
  Short values (`1`, `en`) also need the names to agree (`post_id` and the `id` of `/posts`).
- **Schemas**: a `Shape` accumulates every value seen at one position: types, key presence,
  formats, bounded string counts, and sub-shapes per union tag. Shapes merge, so the result
  doesn't depend on request order.

## Privacy

No captured id, token, cookie or body is ever written to an output: spec, report, client or
printed text. The capture itself does hold them, `record`'s included. The one place that shows
them is the **traffic view**, on your screen only: secrets are masked until you press `m`, by
the name of their field, so an oddly named one can be readable. What you copy there with `c`,
`p` or from an opened value holds the real thing. Path segments and object keys
that hold data (ids, emails, tokens, paths, and whatever a body names as an `id` or `slug`)
are templated, and uploaded file names and contents are dropped. Chains are compared in
memory: only the places are kept. A value nothing marks as data can still read like a route
word: check a generated file before sharing it.

Some observed strings are application code or vocabulary, and do appear:

- GraphQL operation names and JSON-RPC method names;
- enum values and union tags that look like words (letters, no digits, not id- or token-shaped);
- GraphQL query documents, when no string, long number or id is written into them;
- constant request headers (`Accept`, `X-Requested-With: XMLHttpRequest`) and the site's origin.

`--no-enums` removes enum values, union tags and GraphQL documents. Read a generated file
before you share it.

The session file that `login` or a generated client's `session_file=` writes holds your live
session (not your password). It is readable by you only on Linux and macOS: keep it out of git.
`mcp` passes the site's answers, captured data or not, to the agent that asked.

## Responsible use

Use apiharvest on traffic you captured yourself. It does not bypass authentication, rate
limits or bot protection. `verify` sends real requests: run it only where you are allowed to
automate, and respect the terms of the services you study.
HAR files contain your cookies and tokens: never share or commit raw captures
(the bundled `.gitignore` ignores `*.har`).

## Roadmap

- [x] HAR to OpenAPI 3.1, reports, terminal UI, auth and pagination detection
- [x] `apiharvest sdk`: typed Python client with call chains; several captures merged
- [x] GraphQL, JSON-RPC, WebSocket, event streams; full-screen explorer and code snippets
- [x] `apiharvest record` and `apiharvest verify`: capture in one command, check the client live
- [x] Clients that sign in again by themselves; `apiharvest diff` between two captures
- [x] Live view while recording; `apiharvest login`; one-time codes; MCP server
- [x] `apiharvest traffic`: real data, cookie changes and the origin of every value
- [ ] Generated tests from captured responses
- [ ] Native mitmproxy flow files

## Development

```console
uv sync
uv run pytest
uv run ruff check && uv run ruff format --check && uv run pyright
uv run python scripts/record_example.py   # refresh the example capture
uv run python scripts/screenshot.py       # refresh docs/*.svg
```

Contributions are welcome: see [CONTRIBUTING.md](https://github.com/Celentroft/apiharvest/blob/main/CONTRIBUTING.md). Found a privacy issue
(a captured value that reaches the output)? See [SECURITY.md](https://github.com/Celentroft/apiharvest/blob/main/SECURITY.md).

MIT licensed.
