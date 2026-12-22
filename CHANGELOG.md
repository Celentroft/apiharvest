# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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

[Unreleased]: https://github.com/Celentroft/apiharvest/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Celentroft/apiharvest/releases/tag/v0.1.0
