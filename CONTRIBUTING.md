# Contributing

Thanks for helping. Bug reports, ideas and pull requests are all welcome.

## Never share a raw capture

HAR files hold your cookies, tokens and personal data. Do not attach one to an issue or a
pull request. Instead:

- describe the URL shapes with fake values, such as `/users/123/orders/abc-def`;
- paste the `apiharvest report -f json` output, which holds no captured values;
- or build a small synthetic HAR in a test (see `tests/conftest.py`, helpers `entry()` and
  `har()`).

## Set up

You need [uv](https://docs.astral.sh/uv/).

```console
git clone https://github.com/Celentroft/apiharvest
cd apiharvest
uv sync
uv run apiharvest inspect examples/jsonplaceholder.har
```

## Before you open a pull request

All four checks must pass, as in CI:

```console
uv run ruff format .
uv run ruff check
uv run pyright
uv run pytest
```

- Add a test for every bug fix and feature. Tests use synthetic captures only.
- If the output changes, regenerate the committed example:
  `uv run apiharvest spec examples/jsonplaceholder.har -o examples/jsonplaceholder.openapi.yaml`
  and `uv run apiharvest report examples/jsonplaceholder.har -f md -o examples/jsonplaceholder.md`.
- Add a line under `## [Unreleased]` in `CHANGELOG.md`.
- Keep pull requests focused: one fix or feature each.

## Where things live

| Path | Role |
|---|---|
| `src/apiharvest/ingest/` | HAR parsing and noise filtering |
| `src/apiharvest/infer/` | Route templating, schema inference, auth and pagination detection |
| `src/apiharvest/model.py` | `ApiModel`, the single model every output reads from |
| `src/apiharvest/emit/` | OpenAPI, report and client writers |
| `src/apiharvest/live/` | `record` (drives a browser) and `verify` (calls the live site) |
| `src/apiharvest/ui.py`, `cli.py` | Terminal UI and commands |

## Privacy rule for code

No captured value may reach any output: not in specs, reports, examples, logs or error
messages. Only names (paths with parameters, field names, header names) and inferred types
are allowed. The one exception is vocabulary-like enum values and union tags, which
`--no-enums` turns off. A change that breaks this rule will not be merged.
