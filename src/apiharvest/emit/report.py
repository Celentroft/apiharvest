"""Human and machine readable reports: JSON, NDJSON, Markdown, plain text.

A report is built once from the model and its OpenAPI document (so schema names match
the spec), then rendered in any format.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import cast

from apiharvest import __version__
from apiharvest.emit.typesig import short_type, type_of
from apiharvest.model import ApiModel

type Json = dict[str, object]

FORMATS = ("text", "markdown", "json", "ndjson")


@dataclass(frozen=True, slots=True)
class CaptureInfo:
    name: str
    requests: int  # every request in the file
    skipped: int  # entries that could not be read
    other_hosts: tuple[str, ...]  # hosts with API calls left out of the model
    without_credentials: bool = False  # sanitized export: authentication is invisible


def build_report(model: ApiModel, document: Json, capture: CaptureInfo) -> Json:
    paths = cast(dict[str, dict[str, Json]], document["paths"])
    sockets = cast(dict[str, dict[str, Json]], document.get("x-websockets", {}))
    components = cast(Json, document.get("components", {}))
    schemas = cast(dict[str, Json], components.get("schemas", {}))
    info = cast(Json, document["info"])

    endpoints: list[Json] = []
    for op in model.operations:
        spec = (sockets if op.protocol == "ws" else paths)[op.template][op.method.lower()]
        parameters = [
            {
                "name": p["name"],
                "in": p["in"],
                "required": p["required"],
                "type": short_type(p["schema"]),
                "schema": p["schema"],
            }
            for p in cast(list[Json], spec.get("parameters", []))
        ]
        body: Json | None = None
        request_body = cast(Json | None, spec.get("requestBody"))
        if request_body is not None:
            mime, media = next(iter(cast(dict[str, Json], request_body["content"]).items()))
            body = {
                "mime": mime,
                "required": request_body["required"],
                "type": type_of(media["schema"]),
                "schema": media["schema"],
            }
        responses: list[Json] = []
        for status, entry in cast(dict[str, Json], spec["responses"]).items():
            item: Json = {
                "status": int(status),
                "description": entry["description"],
                "count": op.responses[int(status)].count,
            }
            if "Location" in cast(dict[str, Json], entry.get("headers", {})):
                item["redirect"] = True
            content = cast(dict[str, Json] | None, entry.get("content"))
            if content:
                mime, media = next(iter(content.items()))
                item |= {"mime": mime, "type": type_of(media["schema"]), "schema": media["schema"]}
            responses.append(item)
        endpoints.append({
            "method": op.method,
            "path": op.template,
            "operationId": spec["operationId"],
            "summary": spec["summary"],
            "tag": cast(list[str], spec["tags"])[0],
            "calls": op.calls,
            "hosts": list(op.origins),
            "parameters": parameters,
            "requestBody": body,
            "responses": responses,
            "security": sorted(op.auth),
            "pagination": op.pagination.as_dict() if op.pagination else None,
            "protocol": op.protocol,
            "name": op.name,
            "route": op.route,
            "messages": {"sent": op.sent, "received": op.received} if op.protocol == "ws" else None,
            "events": op.events,
            "needs": [
                {
                    "in": need.location,
                    "name": need.name,
                    "from": need.source.label,
                    "operation": need.source.operation,
                    "kind": need.source.kind,
                    "path": list(need.source.path),
                    "take": need.source.take,
                    "seen": need.seen,
                    "calls": need.calls,
                }
                for need in model.needs.get(op.key, [])
            ],
            "replayHeaders": op.replay_headers,
            "graphql": {"document": spec.get("x-graphql-document"), "persisted": op.persisted}
            if op.protocol == "graphql"
            else None,
        })  # fmt: skip

    return {
        "generator": f"apiharvest {__version__}",
        "title": info["title"],
        "capture": capture.name,
        "summary": {
            "requests": capture.requests,
            "apiCalls": model.requests,
            "endpoints": len(model.operations),
            "paths": len(model.paths),
            "hosts": model.servers,
            "otherHosts": list(capture.other_hosts),
            "skippedEntries": capture.skipped,
            "withoutCredentials": capture.without_credentials,
        },
        "auth": [{"id": s.id, "label": s.label, **s.openapi()} for s in model.auth.values()],
        "endpoints": endpoints,
        "schemas": {name: {"type": type_of(s), "schema": s} for name, s in schemas.items()},
    }


def render(report: Json, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if fmt == "ndjson":
        return to_ndjson(report)
    if fmt == "markdown":
        return to_markdown(report)
    if fmt == "text":
        return to_text(report)
    raise ValueError(f"unknown format {fmt!r}, expected one of {', '.join(FORMATS)}")


def to_ndjson(report: Json) -> str:
    """One JSON object per line: a summary, then endpoints, then schemas. Made for jq."""
    head = {
        "kind": "summary",
        "generator": report["generator"],
        "title": report["title"],
        "capture": report["capture"],
        **cast(Json, report["summary"]),
        "auth": report["auth"],
    }
    lines = [head]
    lines += [{"kind": "endpoint", **e} for e in cast(list[Json], report["endpoints"])]
    lines += [
        {"kind": "schema", "name": name, **s}
        for name, s in cast(dict[str, Json], report["schemas"]).items()
    ]
    return "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines)


# -- Markdown --------------------------------------------------------------------------------


def to_markdown(report: Json) -> str:
    summary = cast(Json, report["summary"])
    endpoints = cast(list[Json], report["endpoints"])
    auth = cast(list[Json], report["auth"])
    out: list[str] = [f"# {report['title']}", ""]
    out.append(
        f"Inferred by **{report['generator']}** from **{summary['apiCalls']}** API calls "
        f"({summary['requests']} requests in `{report['capture']}`). "
        "Only observed behaviour is described."
    )
    out += ["", "| Endpoints | Paths | Hosts | Auth |", "|---:|---:|---|---|"]
    hosts = ", ".join(f"`{h}`" for h in cast(list[str], summary["hosts"]))
    auth_text = ", ".join(str(a["label"]) for a in auth) or "none seen"
    out.append(f"| {summary['endpoints']} | {summary['paths']} | {hosts} | {_cell(auth_text)} |")

    out += [
        "",
        "## Endpoints",
        "",
        "| Method | Path | Calls | Status | Returns |",
        "|---|---|---:|---|---|",
    ]
    for e in endpoints:
        statuses = ", ".join(str(r["status"]) for r in cast(list[Json], e["responses"]))
        out.append(
            f"| `{e['method']}` | [`{e['path']}`](#{_anchor(e)}) | {e['calls']} | {statuses} "
            f"| {_cell(_returns(e), code=True)} |"
        )

    if auth:
        out += ["", "## Authentication", ""]
        out += [f"- **{a['label']}** (`{a['id']}`)" for a in auth]

    out += ["", "## Details"]
    for e in endpoints:
        out += _markdown_endpoint(e)

    schemas = cast(dict[str, Json], report["schemas"])
    if schemas:
        out += ["", "## Schemas"]
        for name, s in schemas.items():
            out += ["", f"### {name}", "", "```ts", str(s["type"]), "```"]
    return "\n".join(out) + "\n"


def _markdown_endpoint(e: Json) -> list[str]:
    meta = f"{e['summary']} · {_calls(e)} · tag `{e['tag']}`"
    out = ["", f'<a id="{_anchor(e)}"></a>', "", f"### `{e['method']} {e['path']}`", "", meta]
    parameters = cast(list[Json], e["parameters"])
    if parameters:
        out += ["", "| Parameter | In | Type | Required |", "|---|---|---|---|"]
        for p in parameters:
            required = "yes" if p["required"] else "no"
            out.append(
                f"| `{p['name']}` | {p['in']} | {_cell(str(p['type']), code=True)} | {required} |"
            )
    body = cast(Json | None, e["requestBody"])
    if body is not None:
        flag = "required" if body["required"] else "optional"
        out += [
            "",
            f"**Request body** · `{body['mime']}` · {flag}",
            "",
            "```ts",
            str(body["type"]),
            "```",
        ]
    out += ["", "**Responses**", ""]
    for r in cast(list[Json], e["responses"]):
        line = f"- `{r['status']} {r['description']}` · seen {r['count']}×"
        if "type" in r:
            line += f" · `{r['mime']}`"
            out.append(line)
            out += ["", "  ```ts", *("  " + ln for ln in str(r["type"]).splitlines()), "  ```"]
        else:
            out.append(line)
    needs = cast(list[Json], e["needs"])
    if needs:
        out += ["", "**Needs a value from an earlier response**", ""]
        out += [f"- `{n['name']}` ← `{n['take']}` of `{n['from']}`" for n in needs]
    pagination = cast(Json | None, e["pagination"])
    if pagination:
        out += ["", f"**Pagination** · {_pagination_text(pagination)}"]
    if e["security"]:
        out += ["", "**Auth** · " + ", ".join(f"`{s}`" for s in cast(list[str], e["security"]))]
    return out


def _calls(e: Json) -> str:
    n = cast(int, e["calls"])
    return f"{n} call{'s' if n != 1 else ''}"


def _anchor(e: Json) -> str:
    return str(e["operationId"]).replace("_", "-")


def _cell(text: str, code: bool = False) -> str:
    escaped = text.replace("|", "\\|").replace("\n", " ")
    return f"`{escaped}`" if code else escaped


def _returns(e: Json) -> str:
    return returns_label(cast(list[Json], e["responses"]))


def returns_label(responses: list[Json]) -> str:
    """Short return type of an endpoint: first 2xx body, else a redirect marker."""
    for r in responses:
        status = cast(int, r["status"])
        if (200 <= status < 300 or status == 101) and "schema" in r:
            mime = str(r.get("mime", ""))
            schema = cast(Json, r["schema"])
            if mime == "text/event-stream":
                return f"stream of {short_type(schema)}"
            if mime and "json" not in mime and schema.get("type") == "string":
                return mime  # text/html fragment, image, file...
            return short_type(schema)
    if any(r.get("redirect") for r in responses):
        return "redirect"
    return "—"


def _pagination_text(p: Json) -> str:
    text = str(p["style"])
    params = cast(list[str], p.get("parameters", []))
    fields = cast(list[str], p.get("responseFields", []))
    if params:
        text += " · params " + ", ".join(f"`{n}`" for n in params)
    if fields:
        text += " · fields " + ", ".join(f"`{n}`" for n in fields)
    return text


# -- plain text --------------------------------------------------------------------------------


def to_text(report: Json) -> str:
    summary = cast(Json, report["summary"])
    endpoints = cast(list[Json], report["endpoints"])
    auth = cast(list[Json], report["auth"])
    title = str(report["title"])
    out = [title, "=" * len(title), ""]
    out.append(
        f"{report['generator']} · {summary['apiCalls']} API calls out of "
        f"{summary['requests']} requests in {report['capture']}"
    )
    out += [
        "",
        f"  Hosts      {', '.join(cast(list[str], summary['hosts']))}",
        f"  Endpoints  {summary['endpoints']} on {summary['paths']} paths",
        f"  Auth       {', '.join(str(a['label']) for a in auth) or 'none seen'}",
    ]
    others = cast(list[str], summary["otherHosts"])
    if others:
        out.append(f"  Left out   {', '.join(others)}")

    width = max((len(str(e["path"])) for e in endpoints), default=10)
    out += ["", "ENDPOINTS", ""]
    for e in endpoints:
        statuses = ",".join(str(r["status"]) for r in cast(list[Json], e["responses"]))
        out.append(
            f"  {e['method']:<7} {e['path']:<{width}}  {e['calls']:>4}x  {statuses:<11}"
            f" -> {_returns(e)}"
        )

    out += ["", "DETAILS"]
    for e in endpoints:
        out += [
            "",
            f"{e['method']} {e['path']}",
            f"  {e['summary']} · {_calls(e)} · tag {e['tag']}",
        ]
        for p in cast(list[Json], e["parameters"]):
            flag = "required" if p["required"] else "optional"
            out.append(f"  param   {p['name']:<20} {p['in']:<7} {p['type']}  ({flag})")
        body = cast(Json | None, e["requestBody"])
        if body is not None:
            out.append(f"  body    {body['mime']}  {_indent(str(body['type']), 10)}")
        for r in cast(list[Json], e["responses"]):
            head = f"  {r['status']}     {r['description']} ({r['count']}x)"
            if "type" in r:
                head += f"  {_indent(str(r['type']), 10)}"
            out.append(head)
        for need in cast(list[Json], e["needs"]):
            out.append(f"  needs   {need['name']:<20} from {need['from']}  [{need['take']}]")
        pagination = cast(Json | None, e["pagination"])
        if pagination:
            out.append(f"  paging  {_pagination_text(pagination).replace('`', '')}")
        if e["security"]:
            out.append(f"  auth    {', '.join(cast(list[str], e['security']))}")

    schemas = cast(dict[str, Json], report["schemas"])
    if schemas:
        out += ["", "SCHEMAS"]
        for name, s in schemas.items():
            out += ["", f"{name} = {_indent(str(s['type']), 0)}"]
    return "\n".join(out) + "\n"


def _indent(text: str, spaces: int) -> str:
    return text.replace("\n", "\n" + " " * spaces)
