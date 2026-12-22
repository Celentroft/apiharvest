# apiharvest

[![CI](https://github.com/Celentroft/apiharvest/actions/workflows/ci.yml/badge.svg)](https://github.com/Celentroft/apiharvest/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/apiharvest)](https://pypi.org/project/apiharvest/)
[![Python](https://img.shields.io/pypi/pyversions/apiharvest)](https://pypi.org/project/apiharvest/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/Celentroft/apiharvest/blob/main/LICENSE)

**Reverse-engineer any web API by using the site.**
Browse it in a window apiharvest opens (or export a HAR from DevTools) and get the routes,
typed schemas, auth, pagination and **call chains**, as a **Python client that runs and is
checked against the live site**, an OpenAPI 3.1 spec or a readable report.
Local and deterministic: no LLM, no account; your captures never leave your machine.

<!-- Demo video (motion design) goes here. -->

![apiharvest explore on the bundled JSONPlaceholder capture](https://raw.githubusercontent.com/Celentroft/apiharvest/main/docs/explore.svg)

```console
$ apiharvest record shop.example.com      # browse, sign in, close the window
$ apiharvest verify capture.har           # call the client on the live site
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
| `apiharvest verify capture.har` | Which endpoints answer today, which fail, which changed shape |
| `apiharvest explore capture.har` | Full-screen explorer (see below) |
| `apiharvest inspect capture.har` | Summary panel, hosts, every endpoint with statuses, return types, auth and paging notes |
| `apiharvest show capture.har users` | Details of matching endpoints: parameters, body and responses as schema trees |
| `apiharvest sdk a.har b.har -o client.py` | Python client: types, methods, chains, pagination |
| `apiharvest spec capture.har -o openapi.yaml` | OpenAPI 3.1 (`.json` extension or `-f json` for JSON) |
| `apiharvest report capture.har -f FORMAT` | `text`, `markdown`/`md`, `json`, or `ndjson` (one endpoint per line, for `jq`) |

### The explorer

`apiharvest explore capture.har` opens the whole API in your terminal: endpoints grouped on
the left; on the right, the response tree with an example body, the request, ready-to-edit
**Python (httpx) or curl code**, the OpenAPI fragment, and what to call first.

| Key | Action |
|---|---|
| `↑` `↓` or `j` `k` | Move between endpoints |
| `/` | Search by method, path, type or auth (`Esc` leaves) |
| `1` to `5` | Response, request, code, spec, flow |
| `l` | Switch between Python and curl |
| `c` | Copy the code, spec or route (needs a terminal with clipboard support) |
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
terminal. The capture itself does hold them, `record`'s included. Path segments and object keys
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
- [ ] `apiharvest diff`: compare two captures of a site, fail CI on breaking changes
- [ ] MCP server: give an AI agent the endpoints, with a confirmation before writes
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
