"""Chrome network-fingerprint profile.

This reproduces what a real (headful) Chrome puts on the wire:

* the TLS ClientHello / HTTP-2 fingerprint, via a ``curl_cffi`` impersonation
  profile (``chrome152`` matches Chrome 158);
* the real Chrome ``User-Agent`` (``Chrome/…``, not ``HeadlessChrome/…``);
* Chrome's exact header set and header *order*;
* the ``priority: u=N, i`` header and the matching HTTP/2 ``PRIORITY`` weight.

The header order and priority mapping were verified against a real Chrome 158
using a TLS/HTTP-2 inspector.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Mapping, Sequence
from urllib.parse import urlsplit

from curl_cffi.requests.utils import ExtraFingerprints

#: The request contexts Chrome distinguishes (see :data:`CONTEXTS`).
Context = Literal[
    "image", "document", "script", "style", "font", "fetch", "generic"
]

#: Chrome maps the RFC 9218 urgency (``u=N``) onto the legacy HTTP/2
#: ``PRIORITY`` frame weight. Measured against a real Chrome 158:
#: navigation (u=0) -> 256, favicon (u=1) -> 220, image (u=2) -> 183.
URGENCY_WEIGHT: dict[int, int] = {
    0: 256, 1: 220, 2: 183, 3: 147, 4: 110, 5: 73, 6: 37, 7: 0,
}

DEFAULT_VERSION = "158"
DEFAULT_IMPERSONATE = "chrome152"

_IMAGE_ACCEPT = (
    "image/jxl,image/avif,image/webp,image/apng,image/svg+xml,"
    "image/*,*/*;q=0.8"
)
_DOCUMENT_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/jxl,image/avif,image/webp,image/apng,*/*;q=0.8,"
    "application/signed-exchange;v=b3;q=0.7"
)


@dataclass(frozen=True)
class ChromeProfile:
    """Parameters of the Chrome instance being impersonated."""

    version: str = DEFAULT_VERSION
    impersonate: str = DEFAULT_IMPERSONATE
    platform: str = "macOS"
    accept_language: str = "en-US,en;q=0.9"
    accept_encoding: str = "gzip, deflate, br, zstd"

    @property
    def user_agent(self) -> str:
        return (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{self.version}.0.0.0 Safari/537.36"
        )

    @property
    def client_hints(self) -> str:
        v = self.version
        return (
            f'"Chromium";v="{v}", "Not.A/Brand";v="24", '
            f'"Google Chrome";v="{v}"'
        )

    @property
    def sec_ch_ua_platform(self) -> str:
        return f'"{self.platform}"'


@dataclass(frozen=True)
class _ContextSpec:
    accept: str
    dest: str
    mode: str
    site: str
    priority: str
    storage_access: bool = False
    navigation: bool = False


#: Supported request contexts and the Chrome fetch metadata they imply.
CONTEXTS: dict[Context, _ContextSpec] = {
    "image": _ContextSpec(_IMAGE_ACCEPT, "image", "no-cors", "cross-site",
                          "u=2, i", storage_access=True),
    "document": _ContextSpec(_DOCUMENT_ACCEPT, "document", "navigate", "none",
                             "u=0, i", navigation=True),
    "script": _ContextSpec("*/*", "script", "no-cors", "cross-site", "u=2, i"),
    "style": _ContextSpec("text/css,*/*;q=0.1", "style", "no-cors",
                          "cross-site", "u=2, i"),
    "font": _ContextSpec("*/*", "font", "cors", "cross-site", "u=3, i"),
    "fetch": _ContextSpec("*/*", "empty", "cors", "cross-site", "u=3, i"),
    "generic": _ContextSpec("*/*", "empty", "no-cors", "cross-site", "u=3, i"),
}


def weight_for_priority(priority: str) -> int:
    """Return the HTTP/2 PRIORITY weight Chrome uses for ``priority``."""
    match = re.search(r"u=(\d)", priority)
    return URGENCY_WEIGHT.get(int(match.group(1)), 256) if match else 256


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    return scheme, host, parts.port or _DEFAULT_PORTS.get(scheme)


def _site_key(host: str) -> str:
    """Approximate the registrable domain ("site") of ``host``.

    Uses the last two DNS labels. IP addresses and single-label hosts such as
    ``localhost`` are their own site. Multi-part public suffixes
    (``co.uk``) are not special-cased; pass ``site=`` explicitly for those.
    """
    if ":" in host or host.replace(".", "").isdigit():
        return host
    labels = host.split(".")
    return ".".join(labels[-2:])


def fetch_site(referer: str, url: str) -> str:
    """The ``Sec-Fetch-Site`` value Chrome sends for ``url`` from ``referer``.

    Returns ``same-origin``, ``same-site`` or ``cross-site``.
    """
    ref, target = _origin(referer), _origin(url)
    if ref == target:
        return "same-origin"
    if ref[0] == target[0] and _site_key(ref[1]) == _site_key(target[1]):
        return "same-site"
    return "cross-site"


def _override(
    headers: list[tuple[str, str]], extra: Mapping[str, str]
) -> list[tuple[str, str]]:
    """Apply ``extra`` headers, replacing existing ones case-insensitively."""
    lower = {name.lower(): i for i, (name, _) in enumerate(headers)}
    for name, value in extra.items():
        key = name.lower()
        if key in lower:
            headers[lower[key]] = (name, value)
        else:
            headers.append((name, value))
    return headers


def build_headers(
    profile: ChromeProfile,
    context: Context = "image",
    *,
    referer: str | None = None,
    extra: Mapping[str, str] | None = None,
    site: str | None = None,
    accept: str | None = None,
    priority: str | None = None,
    url: str | None = None,
    reload: bool = False,
) -> list[tuple[str, str]]:
    """Build Chrome's ordered header list for the given context.

    ``site``/``accept``/``priority`` override the context defaults. When
    ``site`` is not given but both ``referer`` and ``url`` are, it is derived
    from them the way Chrome does (``same-origin``/``same-site``/
    ``cross-site``). ``reload=True`` adds the ``cache-control: max-age=0``
    Chrome sends only when a page is reloaded.
    ``extra`` headers replace matching ones in place and append the rest.
    """
    spec = CONTEXTS.get(context)  # type: ignore[call-overload]
    if spec is None:
        raise ValueError(
            f"unknown context {context!r}; choose one of: "
            f"{', '.join(CONTEXTS)}")

    if site is None and referer and url:
        site = fetch_site(referer, url)
    site = site or spec.site
    accept = accept or spec.accept
    priority = priority or spec.priority

    if spec.navigation:
        headers = [("cache-control", "max-age=0")] if reload else []
        headers += [
            ("sec-ch-ua", profile.client_hints),
            ("sec-ch-ua-mobile", "?0"),
            ("sec-ch-ua-platform", profile.sec_ch_ua_platform),
            ("upgrade-insecure-requests", "1"),
            ("user-agent", profile.user_agent),
            ("accept", accept),
            ("sec-fetch-site", site),
            ("sec-fetch-mode", spec.mode),
            ("sec-fetch-user", "?1"),
            ("sec-fetch-dest", spec.dest),
        ]
    else:
        headers = [
            ("sec-ch-ua-platform", profile.sec_ch_ua_platform),
            ("user-agent", profile.user_agent),
            ("sec-ch-ua", profile.client_hints),
            ("sec-ch-ua-mobile", "?0"),
            ("accept", accept),
            ("sec-fetch-site", site),
            ("sec-fetch-mode", spec.mode),
            ("sec-fetch-dest", spec.dest),
        ]
        if spec.storage_access and site == "cross-site":
            headers.append(("sec-fetch-storage-access", "active"))

    if referer:
        headers.append(("referer", referer))
    headers.append(("accept-encoding", profile.accept_encoding))
    headers.append(("accept-language", profile.accept_language))
    headers.append(("priority", priority))

    if extra:
        headers = _override(headers, extra)
    return headers


def header_order(headers: Sequence[tuple[str, str]]) -> str:
    """The comma-separated header order string curl_cffi understands."""
    return ",".join(name.lower() for name, _ in headers)


def build_extra_fingerprint(
    headers: Sequence[tuple[str, str]], priority: str
) -> ExtraFingerprints:
    """Build the curl_cffi ``ExtraFingerprints`` for the given headers."""
    return ExtraFingerprints(
        header_order=header_order(headers),
        http2_stream_weight=weight_for_priority(priority),
        http2_stream_exclusive=1,
    )
