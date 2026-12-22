"""Turn concrete URL paths into templates: ``/users/42/posts`` -> ``/users/{user_id}/posts``.

All observed paths go into a trie of segments. Bottom-up, each node then folds its children
into a single parameter child when:

* a child segment looks like an identifier or a captured value (integer, UUID, hex,
  ``cus_...``, JWT, email, long token), or
* the traffic calls it one: a body holds it as an ``id`` (``rep_81``), or as a slug or user
  name and it follows a collection (``/users/antirez``), or
* at least ``threshold`` plain-word siblings have subtrees of the same structure, child
  names ignored, AND there is evidence they are values rather than distinct endpoints:
  their responses share most JSON fields (``/repos/torvalds/linux``,
  ``/repos/antirez/redis`` both return a repo), or they lead to the same sub-routes
  (``/users/alice/repos``, ``/users/bob/repos``). ``/api/me``, ``/api/cards``,
  ``/api/inventory`` return different shapes and stay apart. Words that each lead to an
  id (``/posts/{id}``, ``/users/{id}``) are collection names and never fold.

Plain words next to identifiers stay as they are, so ``/users/me`` survives next to
``/users/{user_id}``. A small number in first position is an API version (``/1/indexes``),
not an id. Explicit templates given by the user win over inference, most specific first.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import unquote

from apiharvest.naming import singular, snake
from apiharvest.patterns import Known, id_kind

PARAM = "{}"
DEFAULT_THRESHOLD = 8

_TEMPLATE_PART = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_NAMELESS = re.compile(r"^(api|v\d+(\.\d+)*|rest|graphql)$", re.IGNORECASE)
_VERSION_NUMBER = re.compile(r"^\d{1,2}$")


# What a response looked like: its JSON type and top-level keys (item keys for arrays).
type KeyInfo = tuple[str, frozenset[str]]
_MAX_SAMPLES = 32
_SIMILARITY = 0.5


@dataclass(frozen=True, slots=True)
class Resolved:
    template: str
    params: tuple[tuple[str, str], ...]  # (name, raw segment) in path order


@dataclass(slots=True)
class _Node:
    children: dict[str, _Node] = field(default_factory=dict[str, "_Node"])
    terminal: bool = False
    kind: str = ""  # parameter nodes only: "id" or "name"
    name: str = ""  # parameter nodes only, set once the trie is final
    fixed: bool = False  # name given by a prefix template (-t '/{owner}/{repo}/**')
    samples: list[KeyInfo] = field(default_factory=list[KeyInfo])  # responses seen here


@dataclass(frozen=True, slots=True)
class _Explicit:
    template: str
    regex: re.Pattern[str]
    names: tuple[str, ...]
    literals: int
    # Prefix rule ('/{owner}/{repo}/**'): the rest of the path is templated as usual.
    # One entry per prefix segment: the parameter name, or None for a literal.
    prefix: tuple[str | None, ...] | None = None


def _escape(segment: str) -> str:
    """A raw ``{`` in a captured path must not read as a template parameter."""
    return segment.replace("{", "%7B").replace("}", "%7D")


def split_path(path: str) -> list[str]:
    return [segment for segment in path.split("/") if segment]


def template_params(template: str) -> list[str]:
    return _TEMPLATE_PART.findall(template)


class PathTemplater:
    def __init__(
        self,
        paths: Iterable[str | tuple[str, KeyInfo | None]],
        *,
        threshold: int = DEFAULT_THRESHOLD,
        templates: Iterable[str] = (),
        known: Known | None = None,
    ) -> None:
        """``paths`` are plain paths, or ``(path, response key info)`` pairs.

        Response info lets plain words fold only when they behave like values.
        """
        compiled = [_compile_template(t) for t in templates]
        # /users/me must win over /users/{id}: more literal segments first.
        self._explicit = sorted(
            (e for e in compiled if e.prefix is None),
            key=lambda e: (-e.literals, -e.regex.groups),
        )
        self._prefixes = sorted(
            (e for e in compiled if e.prefix is not None),
            key=lambda e: (-len(e.prefix or ()), -e.literals),
        )
        self._root = _Node()
        items = [(item, None) if isinstance(item, str) else item for item in paths]
        # Words seen as literals by paths no prefix rule covers (/in-product-messaging/banner)
        # are not values: a prefix rule never turns them into {owner}.
        self._words: dict[int, set[str]] = {}
        for path, _ in items:
            normalized = "/" + "/".join(split_path(path))
            covered = any(rule.regex.match(normalized) for rule in self._prefixes)
            if self._prefixes and not covered and self._match_explicit(path) is None:
                for position, segment in enumerate(split_path(path)):
                    self._words.setdefault(position, set()).add(segment)
        evidence = False
        for path, info in items:
            evidence = evidence or info is not None
            if self._match_explicit(path) is None:
                self._insert(split_path(path), info)
        # Without any response info (plain paths), fold on structure alone.
        _collapse(self._root, threshold, depth=0, evidence=evidence, known=known or Known())
        _assign_names(self._root, None, frozenset())

    def resolve(self, path: str) -> Resolved | None:
        explicit = self._match_explicit(path)
        if explicit is not None:
            return explicit
        node = self._root
        parts: list[str] = []
        params: list[tuple[str, str]] = []
        forced = self._match_prefix(path) or ()
        for position, segment in enumerate(split_path(path)):
            child = node.children.get(_escape(segment))
            if position < len(forced) and forced[position] is not None:
                child = None  # a prefix template says this segment is a parameter
            if child is not None:
                parts.append(_escape(segment))
                node = child
                continue
            param = node.children.get(PARAM)
            if param is None:
                return None
            parts.append("{" + param.name + "}")
            params.append((param.name, segment))
            node = param
        return Resolved("/" + "/".join(parts), tuple(params))

    def _insert(self, segments: list[str], info: KeyInfo | None) -> None:
        forced = self._match_prefix("/" + "/".join(segments)) or ()
        node = self._root
        for position, segment in enumerate(segments):
            name = forced[position] if position < len(forced) else None
            if name is not None:
                node = node.children.setdefault(PARAM, _Node(kind="name"))
                node.name, node.fixed = name, True
                continue
            node = node.children.setdefault(_escape(segment), _Node())
        node.terminal = True
        if info is not None and len(node.samples) < _MAX_SAMPLES:
            node.samples.append(info)

    def _match_prefix(self, path: str) -> tuple[str | None, ...] | None:
        segments = split_path(path)
        normalized = "/" + "/".join(segments)
        for rule in self._prefixes:
            prefix = rule.prefix or ()
            if rule.regex.match(normalized) and not any(
                name is not None and segments[i] in self._words.get(i, ())
                for i, name in enumerate(prefix)
            ):
                return prefix
        return None

    def _match_explicit(self, path: str) -> Resolved | None:
        normalized = "/" + "/".join(split_path(path))
        for explicit in self._explicit:
            match = explicit.regex.match(normalized)
            if match:
                return Resolved(
                    explicit.template, tuple(zip(explicit.names, match.groups(), strict=True))
                )
        return None


def _compile_template(template: str) -> _Explicit:
    segments = split_path(template)
    is_prefix = bool(segments) and segments[-1] == "**"
    if is_prefix:
        segments = segments[:-1]
        if not segments:
            raise ValueError(f"prefix template {template!r} needs at least one segment")
    names: list[str] = []
    prefix: list[str | None] = []
    pattern = ""
    for segment in segments:
        match = _TEMPLATE_PART.fullmatch(segment)
        if match:
            names.append(match.group(1))
            prefix.append(match.group(1))
            pattern += "/([^/]+)"
        elif "{" in segment or "}" in segment or "*" in segment:
            raise ValueError(f"invalid segment {segment!r} in template {template!r}")
        else:
            prefix.append(None)
            pattern += "/" + re.escape(segment)
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate parameter name in template {template!r}")
    literals = len(segments) - len(names)
    if is_prefix:  # matches only when at least one more segment follows
        regex = re.compile(f"^{pattern}(?=/[^/])")
        return _Explicit(template, regex, tuple(names), literals, tuple(prefix))
    regex = re.compile(f"^{pattern or '/'}$")
    return _Explicit("/" + "/".join(segments), regex, tuple(names), literals)


def _collapse(
    node: _Node,
    threshold: int,
    depth: int,
    *,
    evidence: bool,
    known: Known,
    word: str = PARAM,
) -> None:
    """``word`` is the segment that leads to ``node``."""
    for key, child in list(node.children.items()):
        _collapse(child, threshold, depth + 1, evidence=evidence, known=known, word=key)

    id_keys = [
        k
        for k, child in node.children.items()
        if k != PARAM
        and (id_kind(k) is not None or unquote(k) in known.ids)
        and not _is_version(k, child, depth)
    ]
    if id_keys:
        _absorb(node, id_keys, "id", threshold, depth, evidence=evidence, known=known)
    if _is_collection(word):
        named = [k for k in node.children if k != PARAM and unquote(k) in known.names]
        if named:
            _absorb(node, named, "name", threshold, depth, evidence=evidence, known=known)

    if threshold <= 0:
        return
    groups: dict[tuple[object, ...], list[str]] = {}
    for key, child in node.children.items():
        if key != PARAM and not _is_version(key, child, depth):
            groups.setdefault(_shape(child), []).append(key)
    foldable = [
        keys
        for keys in groups.values()
        if len(keys) >= threshold
        and not all(PARAM in node.children[k].children for k in keys)
        and (not evidence or _behave_like_values([node.children[k] for k in keys]))
    ]
    if foldable:
        widest = max(foldable, key=len)
        _absorb(node, widest, "name", threshold, depth, evidence=evidence, known=known)


def _is_collection(word: str) -> bool:
    """``users``, ``products``: what follows names one of them."""
    return word != PARAM and not _NAMELESS.match(word) and singular(word) != word


def _behave_like_values(members: list[_Node]) -> bool:
    """Evidence that sibling words are values of one parameter, not distinct endpoints."""
    child_names = {frozenset(m.children) for m in members}
    if len(child_names) == 1 and next(iter(child_names)):
        return True  # same sub-routes under every word: /users/alice/repos, /users/bob/repos
    infos = [info for info in map(_subtree_info, members) if info is not None]
    if len(infos) < max(2, len(members) // 2):
        return False  # too little response evidence: stay literal
    if len({kind for kind, _ in infos}) != 1:
        return False
    union = frozenset[str]().union(*(keys for _, keys in infos))
    if not union:
        return True  # same JSON type, no keys to compare (arrays of scalars, empty objects)
    common = frozenset[str](union).intersection(*(keys for _, keys in infos))
    return len(common) / len(union) >= _SIMILARITY


def _subtree_info(node: _Node) -> KeyInfo | None:
    samples = list(node.samples)
    stack = list(node.children.values())
    while stack and len(samples) < _MAX_SAMPLES:
        child = stack.pop()
        samples.extend(child.samples)
        stack.extend(child.children.values())
    if not samples:
        return None
    kinds = {kind for kind, _ in samples}
    keys = frozenset[str]().union(*(k for _, k in samples))
    return ("+".join(sorted(kinds)), keys)


def _is_version(key: str, child: _Node, depth: int) -> bool:
    """``/1/indexes/...``: a small leading number with more path after it is a version."""
    return depth == 0 and bool(child.children) and _VERSION_NUMBER.match(key) is not None


def _absorb(
    node: _Node,
    keys: list[str],
    kind: str,
    threshold: int,
    depth: int,
    *,
    evidence: bool,
    known: Known,
) -> None:
    param = node.children.get(PARAM)
    if param is None:
        param = node.children[PARAM] = _Node(kind=kind)
    elif kind == "name":
        param.kind = "name"
    for key in keys:
        _merge(param, node.children.pop(key))
    # Merged subtrees may now hold identifier or same-shape siblings side by side.
    _collapse(param, threshold, depth + 1, evidence=evidence, known=known)


def _merge(dst: _Node, src: _Node) -> None:
    dst.terminal = dst.terminal or src.terminal
    dst.samples.extend(src.samples[: max(0, _MAX_SAMPLES - len(dst.samples))])
    if src.kind == "name":
        dst.kind = "name"
    if src.fixed and not dst.fixed:
        dst.name, dst.fixed = src.name, True
    for key, child in src.children.items():
        existing = dst.children.get(key)
        if existing is None:
            dst.children[key] = child
        else:
            _merge(existing, child)


def _shape(node: _Node) -> tuple[object, ...]:
    """Structure of a subtree two levels deep, literal child names ignored."""
    children = sorted(
        {
            (key == PARAM, child.terminal, len(child.children) > 0)
            for key, child in node.children.items()
        }
    )
    return (node.terminal, tuple(children))


def _assign_names(node: _Node, previous: str | None, used: frozenset[str]) -> None:
    for key, child in node.children.items():
        if key == PARAM:
            if not child.fixed:
                child.name = _unique(_param_name(previous, child.kind), used)
            _assign_names(child, None, used | {child.name})
        else:
            _assign_names(child, key, used)


def _param_name(previous: str | None, kind: str) -> str:
    base = ""
    if previous is not None and not _NAMELESS.match(previous):
        base = singular(snake(previous))
        if base[:1].isdigit():
            base = ""
    if kind == "id":
        return f"{base}_id" if base else "id"
    return base or "param"


def _unique(name: str, used: frozenset[str]) -> str:
    candidate, n = name, 2
    while candidate in used:
        candidate, n = f"{name}_{n}", n + 1
    return candidate
