# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

A client that stays alive, and a recording you can watch.

### Added

- **Live view while recording.** In a terminal, `record` now opens the explorer full screen and
  fills it as you browse: new routes are marked, schemas and code are there at once.
  `--no-live` keeps the previous behaviour.
- **`apiharvest traffic`**, or `t` in the explorer and while recording: every call with the data
  it sent and received, the cookies it changed, the answer each of its values comes from and
  the later calls that reuse its own. Values no answer gave are listed with how they behave.
  Search by any value, copy a call as curl or Python. Secrets are masked until `m` is pressed.
- `examples/shop.har`, an invented shopping session to try it on.
- **`apiharvest login URL`**: sign in by hand once (two-factor codes, CAPTCHAs) and keep the
  session. Generated clients take `session_file=`, and `verify` takes `--session-file`.
- **One-time codes.** When a sign-in asks for one, `sign_in()` takes `totp_secret=` and computes
  it (RFC 6238), or `code=` to ask for it. `APIHARVEST_TOTP_SECRET` does the same for
  `--sign-in`.
- **`apiharvest mcp`**: the captured API as tools for an AI agent (Model Context Protocol).
  Only reads, unless `--allow-writes`.
- **Method names are kept** when `sdk` writes over an earlier client, renames made by hand
  included, and it says which are new or gone. `--no-keep-names` turns this off.
- **Sign-in that renews itself.** When the capture shows a sign-in (JSON or HTML form), the
  generated client has `sign_in()`: an expired session (401, 419 or a redirect to the sign-in
  page) is signed in again and the call repeated, once. `session_file=` keeps the session
  between runs.
- **`apiharvest diff OLD NEW`**: what changed between two captures, breaking changes first.
  Exits 1 when there is one. `-o changes.json` saves them.
- **`apiharvest verify --sign-in`**: signs in with `APIHARVEST_USERNAME` and
  `APIHARVEST_PASSWORD` instead of replaying the captured session.
- Generated clients raise `SignedOut` when the site answers with its sign-in page.

### Fixed

- `--svg` creates the folder it writes to.
- `record` no longer stops with `PermissionError` on Windows when it looks for the browser's
  port at the moment the browser writes it.
- Messages sent to a log or a pipe stay on one line: paths and commands are no longer cut at
  80 columns.

## [0.3.0] - 2026-12-22

Capture in one command, and check that the client works.

### Added

- **`apiharvest record <url>`**: opens Chrome, Edge, Chromium or Brave with an empty profile
  and saves what the site sends. No DevTools and no export step: close the window to finish.
  Passwords typed into forms are blanked, and the default `captures/` folder ignores itself
  in git.
- **`apiharvest verify`**: calls the generated client's `GET` endpoints on the live site and
  says which answer, which fail and which changed shape since the capture. Writes are never
  sent, and it asks before sending. It exits 1 when a call fails (`--strict`: also when an
  answer changed), so it can run on a schedule.

### Security

- **A crafted HAR could make the generated client run code when imported.** Text from a
  capture could end a docstring early. Everything read from a capture now stays text. This
  affects `apiharvest sdk` in 0.2.0: upgrade, and do not run a client it generated from a
  capture someone else gave you.
- The generated client gave `token`, `cookies` and API keys to every host it called (several
  hosts appear with `--host` or `--all-hosts`). They now go only to the site and to the hosts
  the capture sent credentials to (`AUTH_HOSTS`).

### Fixed

- The generated client failed to import for a route starting with a digit (`/2fa`), an API key
  named like a client argument (`?token=`), braces in a path, or a GraphQL query ending with
  a quote.
- Privacy: short ids (`rep_81`), slugs and user names no longer stay in paths or object keys
  when the traffic itself names them: a body holds them as an `id`, or as a `slug` or `login`
  and they follow a collection (`/users/antirez`).

## [0.2.0] - 2026-12-22

From capture to a working client.

### Added

- **Call chains**: for every request value, the earlier response it was read from (JSON field,
  header, cookie, `<meta>` or hidden input). Shown by `inspect` and `show`, in the explorer
  (new `5 Flow` tab), and written to the spec as OpenAPI `links` and `x-needs`.
- **`apiharvest sdk`**: a Python client that runs. One method per endpoint, `TypedDict` types,
  chains resolved on the fly, pagination iterators, tokens kept after a login. A call that
  writes never picks its own target.
- Classic HTML sign-in forms (a posted password, answered by a redirect) are kept, so the
  client can sign in and hold the session. A cookie the site renews replaces the one passed
  as `cookies=`, and a signed-out call says to sign in.
- Every command accepts several captures and merges them.
- Python and curl snippets send back the headers the site checks, and `GET` snippets call the
  endpoint that gives their ids first.
- A warning when a Chrome export has no cookie or `Authorization` header (the default
  "sanitized" export), since authentication cannot be detected from it.
- `apiharvest explore`: full-screen explorer with search, schema trees, example bodies,
  Python and curl snippets, and the OpenAPI fragment of each endpoint.
- GraphQL (one operation per name) and JSON-RPC (one operation per method).
- WebSocket channels (`x-websockets`) and server-sent events.
- `multipart/form-data`, NDJSON, JSONP, XML and `)]}'`-prefixed JSON bodies; protobuf, gRPC-web
  and MessagePack calls are now listed.
- Field badges (format, enum, union, optional) in schema trees.

### Changed

- Path placeholders in snippets are `1` instead of `0`, and paging parameters are left out.
- Bigger logo, matching the launch video.
- CI runs the tests on Linux, Windows and macOS.

### Fixed

- Privacy: object keys that hold data no longer become property names, even next to regular
  fields. This covers ids inside keys (`item-1000000000001`), paths (`assets/img`),
  namespaced ids (`packs:promo-22`) and many keys that differ only by a number. They are
  described with `additionalProperties` instead.
- Analytics and error-reporting hosts (`collector.*`, Sentry, Google Analytics, Segment…)
  no longer count as API hosts when the capture has no resource types (Firefox, Charles or
  mitmproxy exports). Name one with `--host` to keep it.
- `inspect` on a missing file prints the error without the banner.
- README links work on the PyPI page.

## [0.1.0] - 2026-12-22

First public release.

### Added

- `apiharvest inspect`: terminal overview of a capture (summary, hosts, endpoints with
  statuses, return types, auth and pagination notes).
- `apiharvest show`: one endpoint in detail, with parameters and schemas drawn as trees.
- `apiharvest spec`: OpenAPI 3.1 output as YAML or JSON, with named and deduplicated
  components, `securitySchemes`, tags and `x-pagination`.
- `apiharvest report`: readable reports as text, Markdown, JSON or NDJSON.
- Route templating: ids, UUIDs, hashes, JWTs, emails and tokens become parameters.
  Value-like words fold when their responses look alike. A leading `/1/` is read as a version.
  Explicit templates are supported, including prefix rules such as `-t '/{owner}/{repo}/**'`.
- Schema inference: optional vs required fields, nullable values, formats, enums (vocabulary
  only), tagged unions with a discriminator, id-keyed maps and `int64`.
- Detection of auth (Bearer, Basic, API keys, cookies), custom headers and pagination
  (page, offset, cursor, `Link`, response fields).
- Noise filtering: assets, preflights, beacons, media streams and speculation rules are left
  out. HTML fragments loaded by scripts and redirects under API prefixes are kept.
- Terminal UI with a fixed hex palette, live progress for each analysis step, and glyph sets
  for modern terminals, classic Windows consoles and ASCII. `--svg` saves any view as an
  image, `-q` prints results only. `NO_COLOR`, `FORCE_COLOR` and `APIHARVEST_GLYPHS` are
  honoured.
- Privacy: no example values, header values or bodies are ever written. `--no-enums` keeps
  every observed string out.

[Unreleased]: https://github.com/Celentroft/apiharvest/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/Celentroft/apiharvest/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Celentroft/apiharvest/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Celentroft/apiharvest/releases/tag/v0.1.0
