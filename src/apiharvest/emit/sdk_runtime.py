"""The plumbing every generated client carries: copied into it as source text."""

RUNTIME = '''
    # -- plumbing ----------------------------------------------------------------------

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, Any] | None = None,
        redirects: bool = True,
        **body: Any,
    ) -> httpx.Response:
        sent = _present(headers or {})
        query = _present(params or {})
        if self.token:
            sent.setdefault("Authorization", f"Bearer {self.token}")
        for name, (place, value) in self.api_keys.items():
            (sent if place == "header" else query).setdefault(name, value)
        response = self.http.request(
            method, url, params=query or None, headers=sent, follow_redirects=redirects, **body
        )
        if method != "GET":
            self._pages.clear()  # signing in or out changes the tokens pages hand out
        if redirects or not response.is_redirect:
            response.raise_for_status()
        self._received.update({k.lower(): v for k, v in response.headers.items()})
        return response

    def _json(self, name: str, method: str, url: str, **kwargs: Any) -> Any:
        response = self._send(method, url, **kwargs)
        try:
            result = response.json() if response.content else None
        except ValueError:
            where = response.url.path
            raise RuntimeError(f"{url}: {where} did not answer JSON. Sign in first?") from None
        self._seen[name] = result
        return result

    def _stream(self, method: str, url: str, **kwargs: Any) -> Iterator[str]:
        headers = _present(kwargs.pop("headers", None) or {})
        if self.token:
            headers.setdefault("Authorization", f"Bearer {self.token}")
        with self.http.stream(method, url, headers=headers, **kwargs) as response:
            response.raise_for_status()
            yield from response.iter_lines()

    def _from(self, source: str, path: list[Any], wanted: str, *, call: bool = True) -> Any:
        """A value read from the result of ``source``, calling it first when that is safe."""
        if source not in self._seen:
            if not call:
                raise LookupError(f"call {source}(...) first, or pass {wanted}=...")
            getattr(self, source)()
        value = _dig(self._seen[source], path)
        if value is None:
            raise LookupError(f"{source}() gave nothing to read {wanted} from: pass {wanted}=...")
        return value

    def _header(self, source: str, name: str, wanted: str, *, call: bool = True) -> str:
        if name not in self._received and call:
            getattr(self, source)()
        if name not in self._received:
            raise LookupError(f"call {source}(...) first, or pass {wanted}=...")
        return self._received[name]

    def _ours(self, url: httpx.URL) -> bool:
        return url.host == self.http.base_url.host or url.host in AUTH_HOSTS

    def _guard(self, request: httpx.Request) -> None:
        """Credentials go to the site and the hosts the capture sent them to, nowhere else."""
        if self._ours(request.url):
            return
        for name in ("authorization", "cookie", *self.api_keys):
            request.headers.pop(name, None)
        for name in self.api_keys:
            request.url = request.url.copy_remove_param(name)

    def _take_over_cookies(self, response: httpx.Response) -> None:
        """A cookie the site sets replaces the one of the same name passed as ``cookies=``."""
        if not self._ours(response.url):
            return
        for name in response.cookies.keys():
            try:
                self.http.cookies.jar.clear("", "/", name)
            except KeyError:
                pass

    def _stored(self, name: str) -> str | None:
        # http.cookies.get() raises when one name is set for two paths or domains.
        return next((c.value for c in self.http.cookies.jar if c.name == name), None)

    def _cookie(self, name: str) -> str:
        if self._stored(name) is None:
            self.http.get("/")  # most sites set their session cookies on the first page
        value = self._stored(name)
        if value is None:
            raise LookupError(f"no {name!r} cookie: sign in first, or pass cookies=")
        return value

    def _page(self, url: str, kind: str, name: str) -> str:
        """A token a page hands to its scripts: <meta>, hidden input, header or cookie."""
        if url not in self._pages:
            response = self.http.get(url, headers={"Accept": "text/html"})
            response.raise_for_status()
            self._pages[url] = response
        response = self._pages[url]
        if kind == "header":
            value = response.headers.get(name)
        elif kind == "cookie":
            value = self._stored(name)
        else:
            value = _tag(response.text, kind, name)
        if value is None:
            del self._pages[url]  # look again next time: signing in changes the page
            if response.history:
                raise LookupError(f"{url} redirects to {response.url.path}: sign in first")
            raise LookupError(f"no {kind} {name!r} on {url}")
        return value


def _dig(value: Any, path: list[Any]) -> Any:
    """``value["data"][0]["id"]``, or ``None`` when a step is missing (``None``: any key)."""
    for key in path:
        try:
            value = next(iter(value.values())) if key is None else value[key]
        except (KeyError, IndexError, StopIteration, TypeError, AttributeError):
            return None
    return value


def _present(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if v is not None}


def _segment(value: object) -> str:
    return quote(str(value), safe="")


def _lines(text: str) -> list[Any]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _tag(html: str, kind: str, name: str) -> str | None:
    element = "meta" if kind == "meta" else "input"
    for found in re.finditer(rf"<{element}\\b([^<>]*)>", html, re.IGNORECASE):
        attributes = {
            key.lower(): double or single
            for key, double, single in re.findall(
                r"""([a-zA-Z_:-]+)\\s*=\\s*(?:"([^"]*)"|'([^']*)')""", found.group(1)
            )
        }
        if attributes.get("name") == name:
            return attributes.get("content" if kind == "meta" else "value")
    return None
'''
