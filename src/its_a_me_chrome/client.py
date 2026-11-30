"""Retrieve URLs with a real-Chrome network fingerprint.

* :meth:`Client.download` streams a file to disk;
* :meth:`Client.fetch` returns the raw body as bytes;
* :meth:`Client.request` (and ``get``/``post``/...) returns a full
  :class:`Response` for pages and APIs.

Every method also exists as a one-shot module-level function that opens and
closes its own session.
"""

from __future__ import annotations

import json as _json
import os
import re
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Optional
from urllib.parse import unquote, urlsplit

from curl_cffi import requests
from curl_cffi.curl import CurlError
from curl_cffi.requests import Headers
from curl_cffi.requests import exceptions as _curl_exc

from .profile import (ChromeProfile, Context, build_extra_fingerprint,
                      build_headers, get_snapshot, tls_curl_options,
                      warn_if_stale)

# We tune the HTTP/2 fingerprint on top of the impersonation profile on
# purpose; curl_cffi warns about that on every request.
warnings.filterwarnings(
    "ignore", message="Extra fingerprints were altered", module="curl_cffi")

if TYPE_CHECKING:
    from typing_extensions import TypedDict, Unpack

    class _CallOptions(TypedDict, total=False):
        params: Any
        data: Any
        json: Any
        context: Optional[Context]
        referer: Optional[str]
        headers: Optional[Mapping[str, str]]
        raise_for_status: bool
        timeout: Optional[float]
        allow_redirects: bool

    class _OneShotOptions(_CallOptions, total=False):
        profile: Optional[ChromeProfile]
        snapshot: Optional[str]
        verify: bool
        proxy: Optional[str]


__all__ = [
    "Client",
    "ChromeDownloader",
    "DownloadResult",
    "Response",
    "ItsAMeChromeError",
    "RequestError",
    "Timeout",
    "HTTPError",
    "download",
    "fetch",
    "request",
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
]

#: curl's CurlHttpVersion enum -> human readable.
_HTTP_VERSION = {0: "1.0", 1: "1.0", 2: "1.1", 3: "2", 30: "3"}

_CONTENT_DISPOSITION_FILENAME = re.compile(
    r"filename\*?=(?:UTF-8''|[\"'])?([^\"';]+)", re.IGNORECASE
)
_CHARSET = re.compile(r"charset=\"?([\w.:-]+)", re.IGNORECASE)

#: Context used when neither the call nor the client chooses one.
_DOWNLOAD_CONTEXT: Context = "image"
_REQUEST_CONTEXT: Context = "fetch"


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class ItsAMeChromeError(Exception):
    """Base class for every error raised by its-a-me-chrome."""


class RequestError(ItsAMeChromeError):
    """The request could not be performed (DNS, TLS, connection, ...)."""


class Timeout(RequestError):
    """The request timed out."""


class HTTPError(ItsAMeChromeError):
    """The server answered with a non-2xx status code.

    ``headers`` holds the response headers and ``content``/``text`` the
    response body, for every call (e.g. to read a 429's ``Retry-After`` or
    the server's explanation). For downloads, at most
    ``ERROR_BODY_LIMIT`` bytes of the body are kept, since an error body is
    never written to disk; ``body_truncated`` says whether more was sent.

    ``response`` holds the full :class:`Response` when the error came from
    :meth:`Client.request`; it is ``None`` for downloads.

    ``str(err)`` ends with the start of a short plain-text or JSON body
    (``HTTP 429 for https://...: Rate limited``) so it shows up in
    tracebacks.
    """

    #: Most bytes of an error body that a download keeps.
    ERROR_BODY_LIMIT = 64 * 1024

    def __init__(
        self,
        status_code: int,
        reason: str,
        url: str,
        response: "Response | None" = None,
        headers: Headers | None = None,
        content: bytes | None = None,
        body_truncated: bool = False,
    ):
        if headers is None:
            headers = response.headers if response is not None else Headers()
        if content is None:
            content = response.content if response is not None else b""
        self.status_code = status_code
        self.reason = reason
        self.url = url
        self.response = response
        self.headers = headers
        self.content = content
        self.body_truncated = body_truncated

        message = f"HTTP {status_code} {reason}" if reason else \
            f"HTTP {status_code}"
        message += f" for {url}"
        snippet = self._snippet()
        if snippet:
            message += f": {snippet}"
        super().__init__(message)

    @property
    def body(self) -> bytes:
        """Alias for :attr:`content`."""
        return self.content

    @property
    def text(self) -> str:
        """The body decoded with the declared charset (UTF-8 fallback)."""
        return _decode(self.content, self.headers.get("content-type"))

    def _snippet(self, limit: int = 200) -> str:
        """The start of the body, if it is short readable text or JSON."""
        if not self.content:
            return ""
        ctype = (self.headers.get("content-type") or "").lower()
        if ctype and not (ctype.startswith("text/plain") or "json" in ctype):
            return ""
        text = " ".join(self.text.split())
        if not text.isprintable():
            return ""
        return text if len(text) <= limit else text[:limit - 3] + "..."


def _decode(content: bytes, content_type: str | None) -> str:
    """Decode ``content`` with the charset in ``content_type``, else UTF-8."""
    match = _CHARSET.search(content_type or "")
    try:
        return content.decode(match.group(1) if match else "utf-8",
                              errors="replace")
    except LookupError:  # unknown charset name
        return content.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #
@dataclass(repr=False)
class _Result:
    url: str
    """Final URL, after any redirects."""
    status_code: int
    reason: str
    http_version: str
    headers: Headers
    """Case-insensitive; use ``headers.get_list(name)`` for repeated ones."""
    elapsed: float
    """Seconds from sending the request to finishing reading the body."""
    profile: ChromeProfile
    context: str
    requested_url: str = field(default="", kw_only=True)

    @property
    def ok(self) -> bool:
        """``True`` for a 2xx status code."""
        return 200 <= self.status_code < 300

    @property
    def content_type(self) -> str | None:
        return self.headers.get("content-type")


@dataclass(repr=False)
class DownloadResult(_Result):
    """A file that was downloaded to disk."""

    path: Path = field(kw_only=True)
    size: int = field(kw_only=True)

    def raise_for_status(self) -> "DownloadResult":
        """Raise :class:`HTTPError` if the status code is not 2xx."""
        if not self.ok:
            limit = HTTPError.ERROR_BODY_LIMIT
            try:
                with open(self.path, "rb") as handle:
                    content = handle.read(limit + 1)
            except OSError:
                content = b""
            raise HTTPError(self.status_code, self.reason, self.url,
                            headers=self.headers, content=content[:limit],
                            body_truncated=len(content) > limit)
        return self

    def __repr__(self) -> str:
        return (
            f"DownloadResult(status={self.status_code}, url={self.url!r}, "
            f"path={str(self.path)!r}, size={self.size})"
        )


@dataclass(repr=False)
class Response(_Result):
    """A response whose body is held in memory (a page, an API payload, ...)."""

    method: str = field(kw_only=True)
    content: bytes = field(kw_only=True)

    @property
    def body(self) -> bytes:
        """Alias for :attr:`content`."""
        return self.content

    @property
    def encoding(self) -> str | None:
        """Charset declared by the ``Content-Type`` header, if any."""
        match = _CHARSET.search(self.content_type or "")
        return match.group(1) if match else None

    @property
    def text(self) -> str:
        """The body decoded with the declared charset (UTF-8 fallback)."""
        return _decode(self.content, self.content_type)

    def json(self, **kwargs: Any) -> Any:
        """Parse the body as JSON (accepts :func:`json.loads` keyword args)."""
        return _json.loads(self.content, **kwargs)

    def raise_for_status(self) -> "Response":
        """Raise :class:`HTTPError` if the status code is not 2xx."""
        if not self.ok:
            raise HTTPError(self.status_code, self.reason, self.url, self)
        return self

    def __repr__(self) -> str:
        return (
            f"Response({self.method} {self.url!r}, status={self.status_code}, "
            f"size={len(self.content)})"
        )


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
def _filename_from(url: str, response: Any) -> str:
    disposition = response.headers.get("content-disposition")
    if disposition:
        match = _CONTENT_DISPOSITION_FILENAME.search(disposition)
        if match:
            name = os.path.basename(unquote(match.group(1).strip()))
            if name:
                return name
    return os.path.basename(unquote(urlsplit(url).path)) or "download"


def _read_capped(response: Any, limit: int) -> tuple[bytes, bool]:
    """Read at most ``limit`` bytes of a streamed body.

    Returns the bytes and whether the body was longer. A body that fails to
    arrive is not worth hiding the HTTP error for, so read errors just end
    the read.
    """
    buf = bytearray()
    try:
        for chunk in response.iter_content():
            buf += chunk
            if len(buf) > limit:
                return bytes(buf[:limit]), True
    except CurlError:
        pass
    return bytes(buf), False


def _http_version(response: Any) -> str:
    raw = int(response.http_version)
    return _HTTP_VERSION.get(raw, str(raw))


class Client:
    """A reusable session that impersonates a real Chrome.

    Reusing one client keeps connections and cookies across requests, like a
    browser tab. Use it as a context manager, or call :meth:`close`.

    Parameters
    ----------
    profile:
        The :class:`ChromeProfile` to impersonate (version, platform, ...).
        Mutually exclusive with ``snapshot``.
    snapshot:
        Name of the snapshot to impersonate. ``"latest"`` (the default)
        follows Chrome as this library is updated; a date such as
        ``"20261129"`` pins the exact headers and fingerprint, which then
        stay the same in every later release. A pin older than a year emits
        :class:`SnapshotAgeWarning`.
    context:
        Default Chrome request context for every call: ``image``,
        ``document``, ``script``, ``style``, ``font``, ``fetch`` or
        ``generic``. It sets the ``Sec-Fetch-*`` / ``Accept`` headers and the
        priority. When unset, downloads use ``image`` and
        :meth:`request`/:meth:`get`/... use ``fetch``.
    referer:
        ``Referer`` header sent with every request (overridable per call).
    verify:
        Verify TLS certificates. Set ``False`` for self-signed hosts.
    timeout:
        Default timeout in seconds.
    proxy:
        Proxy URL, e.g. ``"http://user:pass@host:3128"``.
    chunk_size:
        Accepted for backwards compatibility; curl picks its own chunk size.
    headers:
        Extra headers sent with every request. They replace matching
        generated headers (keeping Chrome's order) and append the rest.
    """

    def __init__(
        self,
        profile: ChromeProfile | None = None,
        *,
        snapshot: str | None = None,
        context: Context | None = None,
        referer: str | None = None,
        verify: bool = True,
        timeout: float = 30.0,
        proxy: str | None = None,
        chunk_size: int = 65536,
        headers: Mapping[str, str] | None = None,
    ):
        if profile is not None and snapshot is not None:
            raise ValueError("pass either profile= or snapshot=, not both")
        if profile is None:
            profile = get_snapshot(snapshot or "latest")
            if snapshot is not None:
                warn_if_stale(snapshot, stacklevel=2)
        self.profile = profile
        self.context = context
        self.referer = referer
        self.verify = verify
        self.timeout = timeout
        self.proxy = proxy
        self.chunk_size = chunk_size
        self.headers = dict(headers or {})
        # Applied by curl_cffi after the impersonation profile, so they win.
        self._session = requests.Session(
            curl_options=tls_curl_options(profile, stacklevel=2) or None)

    def __repr__(self) -> str:
        return (f"{type(self).__name__}(snapshot="
                f"{self.profile.snapshot!r}, impersonate="
                f"{self.profile.impersonate!r}, context={self.context!r})")

    # -- lifecycle ---------------------------------------------------------- #
    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals ---------------------------------------------------------- #
    def _send(
        self,
        method: str,
        url: str,
        *,
        default_context: Context,
        context: Context | None = None,
        referer: str | None = None,
        headers: Mapping[str, str] | None = None,
        params: Any = None,
        data: Any = None,
        json: Any = None,
        timeout: float | None = None,
        stream: bool = False,
        allow_redirects: bool = True,
    ) -> tuple[Any, Context, float]:
        """Issue one Chrome-impersonating request; return the raw response."""
        context = context or self.context or default_context
        referer = self.referer if referer is None else referer
        timeout = self.timeout if timeout is None else timeout

        ordered = build_headers(self.profile, context, referer=referer,
                                url=url,
                                extra={**self.headers, **(headers or {})})
        priority = dict(ordered).get("priority", "u=2, i")

        started = time.monotonic()
        try:
            response = self._session.request(
                method,
                url,
                params=params,
                data=data,
                json=json,
                headers=ordered,
                impersonate=self.profile.impersonate,
                default_headers=False,
                extra_fp=build_extra_fingerprint(
                    ordered, priority, self.profile.urgency_weight),
                verify=self.verify,
                timeout=timeout,
                proxy=self.proxy,
                stream=stream,
                allow_redirects=allow_redirects,
            )
        except _curl_exc.Timeout as exc:
            raise Timeout(f"{method} {url} timed out after {timeout}s") \
                from exc
        except CurlError as exc:
            raise RequestError(f"{method} {url} failed: {exc}") from exc
        return response, context, started

    def _common(self, response: Any, requested_url: str, context: Context,
                started: float) -> dict[str, Any]:
        return dict(
            url=str(response.url or requested_url),
            requested_url=requested_url,
            status_code=response.status_code,
            reason=response.reason or "",
            http_version=_http_version(response),
            headers=response.headers,
            elapsed=time.monotonic() - started,
            profile=self.profile,
            context=context,
        )

    # -- public API --------------------------------------------------------- #
    def download(
        self,
        url: str,
        path: str | os.PathLike[str],
        *,
        context: Context | None = None,
        referer: str | None = None,
        headers: Mapping[str, str] | None = None,
        params: Any = None,
        overwrite: bool = False,
        raise_for_status: bool = True,
        chunk_size: int | None = None,
        timeout: float | None = None,
    ) -> DownloadResult:
        """Stream ``url`` to ``path`` and return a :class:`DownloadResult`.

        If ``path`` is an existing directory the filename is taken from the
        ``Content-Disposition`` header or the URL. The file is written to
        ``<name>.part`` and moved into place only once complete. An existing
        file raises :class:`FileExistsError` unless ``overwrite=True``.
        """
        dest = Path(path).expanduser()
        if not dest.is_dir() and dest.exists() and not overwrite:
            raise FileExistsError(
                f"{dest} already exists (pass overwrite=True to replace it)")

        response, context, started = self._send(
            "GET", url, default_context=_DOWNLOAD_CONTEXT, context=context,
            referer=referer, headers=headers, params=params,
            timeout=timeout, stream=True)

        try:
            status = response.status_code
            if raise_for_status and not 200 <= status < 300:
                content, truncated = _read_capped(
                    response, HTTPError.ERROR_BODY_LIMIT)
                raise HTTPError(status, response.reason or "",
                                str(response.url or url),
                                headers=response.headers, content=content,
                                body_truncated=truncated)

            if dest.is_dir():
                dest = dest / _filename_from(str(response.url or url),
                                             response)
                if dest.exists() and not overwrite:
                    raise FileExistsError(
                        f"{dest} already exists "
                        "(pass overwrite=True to replace it)")
            dest.parent.mkdir(parents=True, exist_ok=True)

            tmp = dest.with_name(dest.name + ".part")
            size = 0
            try:
                with open(tmp, "wb") as handle:
                    for chunk in response.iter_content():
                        if chunk:
                            handle.write(chunk)
                            size += len(chunk)
                os.replace(tmp, dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        except CurlError as exc:
            raise RequestError(f"GET {url} failed mid-download: {exc}") \
                from exc
        finally:
            response.close()

        return DownloadResult(
            **self._common(response, url, context, started),
            path=dest, size=size)

    def fetch(
        self,
        url: str,
        *,
        context: Context | None = None,
        referer: str | None = None,
        headers: Mapping[str, str] | None = None,
        params: Any = None,
        raise_for_status: bool = True,
        timeout: float | None = None,
    ) -> bytes:
        """``GET`` ``url`` as a download would and return the body as bytes."""
        response, context, started = self._send(
            "GET", url, default_context=_DOWNLOAD_CONTEXT, context=context,
            referer=referer, headers=headers, params=params, timeout=timeout)
        result = Response(**self._common(response, url, context, started),
                          method="GET", content=response.content)
        if raise_for_status:
            result.raise_for_status()
        return result.content

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Any = None,
        data: Any = None,
        json: Any = None,
        context: Context | None = None,
        referer: str | None = None,
        headers: Mapping[str, str] | None = None,
        raise_for_status: bool = True,
        timeout: float | None = None,
        allow_redirects: bool = True,
    ) -> Response:
        """Perform any HTTP request and return the full :class:`Response`.

        ``params`` become the query string, ``data`` a form or raw body and
        ``json`` a JSON body. With ``raise_for_status=True`` (the default) a
        non-2xx status raises :class:`HTTPError`; the response is still
        available as ``err.response``.
        """
        method = method.upper()
        response, context, started = self._send(
            method, url, default_context=_REQUEST_CONTEXT, context=context,
            referer=referer, headers=headers, params=params, data=data,
            json=json, timeout=timeout, allow_redirects=allow_redirects)
        result = Response(**self._common(response, url, context, started),
                          method=method, content=response.content)
        if raise_for_status:
            result.raise_for_status()
        return result

    def get(self, url: str, **kwargs: Unpack[_CallOptions]) -> Response:
        """``GET`` ``url``. See :meth:`request` for the options."""
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Unpack[_CallOptions]) -> Response:
        """``POST`` to ``url`` (``data=`` / ``json=``). See :meth:`request`."""
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Unpack[_CallOptions]) -> Response:
        """``PUT`` to ``url``. See :meth:`request` for the options."""
        return self.request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Unpack[_CallOptions]) -> Response:
        """``PATCH`` ``url``. See :meth:`request` for the options."""
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Unpack[_CallOptions]) -> Response:
        """``DELETE`` ``url``. See :meth:`request` for the options."""
        return self.request("DELETE", url, **kwargs)

    def head(self, url: str, **kwargs: Unpack[_CallOptions]) -> Response:
        """``HEAD`` ``url`` (empty body). See :meth:`request`."""
        return self.request("HEAD", url, **kwargs)

    def options(self, url: str, **kwargs: Unpack[_CallOptions]) -> Response:
        """``OPTIONS`` ``url``. See :meth:`request` for the options."""
        return self.request("OPTIONS", url, **kwargs)


#: Former name of :class:`Client`, kept for backwards compatibility.
ChromeDownloader = Client


# --------------------------------------------------------------------------- #
# One-shot helpers
# --------------------------------------------------------------------------- #
def download(
    url: str,
    path: str | os.PathLike[str],
    *,
    profile: ChromeProfile | None = None,
    snapshot: str | None = None,
    context: Context = _DOWNLOAD_CONTEXT,
    referer: str | None = None,
    headers: Mapping[str, str] | None = None,
    params: Any = None,
    verify: bool = True,
    timeout: float = 30.0,
    proxy: str | None = None,
    chunk_size: int = 65536,
    overwrite: bool = False,
    raise_for_status: bool = True,
) -> DownloadResult:
    """Download ``url`` to ``path`` in a one-off session.

    >>> result = download("https://example.com/cat.jpg", "cat.jpg")
    >>> result.path, result.size
    """
    with Client(profile, snapshot=snapshot, verify=verify, timeout=timeout,
                proxy=proxy, chunk_size=chunk_size) as client:
        return client.download(
            url, path, context=context, referer=referer, headers=headers,
            params=params, overwrite=overwrite,
            raise_for_status=raise_for_status)


def fetch(
    url: str,
    *,
    profile: ChromeProfile | None = None,
    snapshot: str | None = None,
    context: Context = _DOWNLOAD_CONTEXT,
    referer: str | None = None,
    headers: Mapping[str, str] | None = None,
    params: Any = None,
    verify: bool = True,
    timeout: float = 30.0,
    proxy: str | None = None,
    raise_for_status: bool = True,
) -> bytes:
    """Return the body of ``url`` as bytes, fetched in a one-off session."""
    with Client(profile, snapshot=snapshot, verify=verify, timeout=timeout,
                proxy=proxy) as client:
        return client.fetch(
            url, context=context, referer=referer, headers=headers,
            params=params, raise_for_status=raise_for_status)


def request(
    method: str,
    url: str,
    *,
    params: Any = None,
    data: Any = None,
    json: Any = None,
    profile: ChromeProfile | None = None,
    snapshot: str | None = None,
    context: Context | None = None,
    referer: str | None = None,
    headers: Mapping[str, str] | None = None,
    verify: bool = True,
    timeout: float | None = None,
    proxy: str | None = None,
    raise_for_status: bool = True,
    allow_redirects: bool = True,
) -> Response:
    """Perform one request in a one-off session; return a :class:`Response`.

    The context defaults to ``fetch`` (an XHR/API call). Use
    ``context="document"`` to load a page as a top-level navigation.

    >>> page = get("https://example.com", context="document")
    >>> page.status_code, page.text[:15]
    (200, '<!doctype html>')
    """
    with Client(profile, snapshot=snapshot, verify=verify, proxy=proxy,
                timeout=30.0 if timeout is None else timeout) as client:
        return client.request(
            method, url, params=params, data=data, json=json,
            context=context, referer=referer, headers=headers,
            raise_for_status=raise_for_status,
            allow_redirects=allow_redirects)


def get(url: str, **kwargs: Unpack[_OneShotOptions]) -> Response:
    """One-shot ``GET``. See :func:`request` for the options."""
    return request("GET", url, **kwargs)


def post(url: str, **kwargs: Unpack[_OneShotOptions]) -> Response:
    """One-shot ``POST`` (``data=`` / ``json=``). See :func:`request`."""
    return request("POST", url, **kwargs)


def put(url: str, **kwargs: Unpack[_OneShotOptions]) -> Response:
    """One-shot ``PUT``. See :func:`request` for the options."""
    return request("PUT", url, **kwargs)


def patch(url: str, **kwargs: Unpack[_OneShotOptions]) -> Response:
    """One-shot ``PATCH``. See :func:`request` for the options."""
    return request("PATCH", url, **kwargs)


def delete(url: str, **kwargs: Unpack[_OneShotOptions]) -> Response:
    """One-shot ``DELETE``. See :func:`request` for the options."""
    return request("DELETE", url, **kwargs)


def head(url: str, **kwargs: Unpack[_OneShotOptions]) -> Response:
    """One-shot ``HEAD`` (empty body). See :func:`request`."""
    return request("HEAD", url, **kwargs)


def options(url: str, **kwargs: Unpack[_OneShotOptions]) -> Response:
    """One-shot ``OPTIONS``. See :func:`request` for the options."""
    return request("OPTIONS", url, **kwargs)
