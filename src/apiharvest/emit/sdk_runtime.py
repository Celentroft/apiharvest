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
        self._keep()
        return response

    def _json(self, name: str, method: str, url: str, **kwargs: Any) -> Any:
        response = self._send(method, url, **kwargs)
        try:
            result = response.json() if response.content else None
        except ValueError:
            first = response.history[0] if response.history else None
            # A read bounced to a page: the session ran out. A write may have happened.
            kind = SignedOut if first and first.request.method == "GET" else RuntimeError
            where = response.url.path
            raise kind(f"{url}: {where} did not answer JSON. Sign in first?") from None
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

    def _open(self, path: str) -> bool:
        """Use the session kept in ``path`` (``apiharvest login`` writes one)."""
        try:
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            host = self.http.base_url.host
            if host not in saved["hosts"]:
                return False  # another site's session: not sent, and left as it is
            for name, value, domain, where in saved["cookies"]:
                self.http.cookies.set(name, value, domain=domain, path=where)
            self.token = saved["tokens"].get(host) or self.token
            for name, (place, value) in saved.get("api_keys", {}).get(host, {}).items():
                self.api_keys[name] = (place, value)
        except FileNotFoundError:
            self._session_file = path  # nothing yet: signing in writes it
            return False
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False
        self._session_file, self._saved = path, saved
        return True

    def _keep(self) -> None:
        """Write the session to its file when it changed: some sites renew cookies."""
        if self._session_file is None or self._entering:
            return
        host = self.http.base_url.host
        tokens = {**self._saved.get("tokens", {}), host: self.token}
        saved = {
            "hosts": sorted({host, *self._saved.get("hosts", [])}),
            "cookies": [[c.name, c.value, c.domain, c.path] for c in self.http.cookies.jar],
            "tokens": {k: v for k, v in tokens.items() if v},
            "api_keys": self._saved.get("api_keys", {}),
        }
        if saved == self._saved:
            return
        handle = os.open(self._session_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(saved, file)
        self._saved = saved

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
                raise SignedOut(f"{url} redirects to {response.url.path}: sign in first")
            raise LookupError(f"no {kind} {name!r} on {url}")
        return value


class SignedOut(RuntimeError, LookupError):
    """The site asks to sign in instead of answering."""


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

# Added to the client when the capture shows how to sign in.
SESSION = '''
    # -- staying signed in -------------------------------------------------------------

    def _resume(self, session_file: str | None) -> None:
        path = session_file or self._session_file
        if path is None or not self._open(path):
            if session_file is not None:  # asked for by name: the new session goes there
                self._session_file, self._saved = session_file, {}
            self._enter()
            self._keep()

    def _enter(self) -> None:
        """Sign in from a clean slate, as a new browser would."""
        if self._sign_in is None:
            return
        self._entering = True
        try:
            self.token = None
            self.http.cookies.clear()
            self._pages.clear()
            self._received.clear()
            answer = self._sign_in()
            # Only an address (a redirect) is read: a welcome page may well say "login".
            address = answer if isinstance(answer, str) and _ADDRESS.fullmatch(answer) else ""
            if _REFUSED.search(address):
                raise SignedOut("sign-in refused: check what you gave sign_in()")
        finally:
            self._entering = False
        self._keep()

    def _expired(self, error: Exception) -> bool:
        if self._sign_in is None or self._entering or self._gave_up:
            return False
        if isinstance(error, httpx.HTTPStatusError):
            status, url = error.response.status_code, error.response.url
            return status in (401, 419) and self._ours(url)
        return True

'''

# Added when signing in asks for a one-time code.
ONE_TIME = '''
def _totp(secret: str) -> str:
    """The six digits an authenticator app shows right now (RFC 6238)."""
    clean = secret.replace(" ", "").upper()
    key = base64.b32decode(clean + "=" * (-len(clean) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(time.time()) // 30), hashlib.sha1).digest()
    offset = digest[-1] & 15
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def _one_time(totp_secret: str | None, code: Callable[[], str] | None) -> str:
    if code is not None:
        return code()
    if totp_secret is None:
        raise SignedOut("the site asks for a one-time code: give sign_in() totp_secret= or code=")
    return _totp(totp_secret)
'''

RESUMES = '''
_P = ParamSpec("_P")
_R = TypeVar("_R")
_REFUSED = re.compile(r"log-?in|sign-?in|[?&/]error|fail|denied", re.IGNORECASE)
_ADDRESS = re.compile(r"[^<>\\s]{1,500}")


def _resumes(
    method: Callable[Concatenate[Client, _P], _R],
) -> Callable[Concatenate[Client, _P], _R]:
    """When the session has run out, sign in again and repeat the call."""

    @functools.wraps(method)
    def call(self: Client, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            result = method(self, *args, **kwargs)
        except (httpx.HTTPStatusError, SignedOut) as error:
            if not self._expired(error):
                raise
        else:
            self._gave_up = False
            return result
        self._enter()
        self._gave_up = True  # still refused after this: do not sign in over and over
        result = method(self, *args, **kwargs)
        self._gave_up = False
        return result

    return call
'''
