"""Chrome network-fingerprint profile.

This reproduces what a real (headful) Chrome puts on the wire:

* the TLS ClientHello / HTTP-2 fingerprint, via a ``curl_cffi`` impersonation
  profile (``chrome152_macos``) plus two ClientHello details of Chrome 158
  (GREASE in signature_algorithms, sorted trust anchor IDs) that need a
  patched curl_cffi (see :func:`tls_curl_options`);
* the real Chrome ``User-Agent`` (``Chrome/…``, not ``HeadlessChrome/…``);
* Chrome's exact header set and header *order*;
* the ``priority: u=N, i`` header and the matching HTTP/2 ``PRIORITY`` weight.

All of that is captured in dated *snapshots* (see :func:`get_snapshot`).
``"latest"`` follows Chrome as this library is updated; a dated snapshot such
as ``"20261129"`` stays byte-for-byte the same in every later release.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Literal, Mapping, Sequence
from urllib.parse import urlsplit

from curl_cffi.const import CurlOpt
from curl_cffi.requests.utils import ExtraFingerprints

from ._snapshots import LATEST, REGISTRY, ContextSpec

_ContextSpec = ContextSpec  # former private name

#: The request contexts Chrome distinguishes (see :data:`CONTEXTS`).
Context = Literal[
    "image", "document", "script", "style", "font", "fetch", "generic"
]

#: Name of the snapshot ``"latest"`` resolves to in this release.
LATEST_SNAPSHOT: str = LATEST

_LATEST = REGISTRY[LATEST]

#: Chrome maps the RFC 9218 urgency (``u=N``) onto the legacy HTTP/2
#: ``PRIORITY`` frame weight (values of the latest snapshot).
URGENCY_WEIGHT: Mapping[int, int] = _LATEST["urgency_weight"]

#: Supported request contexts and the Chrome fetch metadata they imply
#: (values of the latest snapshot).
CONTEXTS: Mapping[Context, ContextSpec] = _LATEST["contexts"]

DEFAULT_VERSION: str = _LATEST["version"]
DEFAULT_IMPERSONATE: str = _LATEST["impersonate"]

#: A pinned snapshot older than this triggers :class:`SnapshotAgeWarning`.
STALE_AFTER_DAYS = 365


class SnapshotAgeWarning(UserWarning):
    """A pinned snapshot is old enough that servers may find it suspicious."""


class TLSFingerprintWarning(UserWarning):
    """The installed curl_cffi cannot send the profile's full ClientHello."""


@dataclass(frozen=True)
class ChromeProfile:
    """Everything about the Chrome instance being impersonated.

    ``ChromeProfile()`` is the latest snapshot. Use :func:`get_snapshot` to
    pin a dated one, and :func:`dataclasses.replace` to adjust a field::

        replace(get_snapshot("20261129"), accept_language="fr-FR,fr;q=0.9")
    """

    version: str = DEFAULT_VERSION
    impersonate: str = DEFAULT_IMPERSONATE
    platform: str = _LATEST["platform"]
    accept_language: str = _LATEST["accept_language"]
    accept_encoding: str = _LATEST["accept_encoding"]
    user_agent_format: str = _LATEST["user_agent_format"]
    client_hints_format: str = _LATEST["client_hints_format"]
    contexts: Mapping[str, ContextSpec] = field(
        default_factory=lambda: _LATEST["contexts"], hash=False, repr=False)
    urgency_weight: Mapping[int, int] = field(
        default_factory=lambda: _LATEST["urgency_weight"], hash=False,
        repr=False)
    navigation_headers: tuple[str, ...] = field(
        default=_LATEST["navigation_headers"], repr=False)
    subresource_headers: tuple[str, ...] = field(
        default=_LATEST["subresource_headers"], repr=False)
    tls_grease_sigalgs: bool = _LATEST["tls_grease_sigalgs"]
    """Send a GREASE value first in the ClientHello signature_algorithms."""
    tls_trust_anchors: tuple[str, ...] | None = field(
        default=_LATEST["tls_trust_anchors"], repr=False)
    """Trust anchor IDs to send, in this order (``None``: curl_cffi's)."""
    snapshot: str = LATEST
    """Name of the snapshot this profile comes from."""

    @property
    def user_agent(self) -> str:
        return self.user_agent_format.format(version=self.version)

    @property
    def client_hints(self) -> str:
        return self.client_hints_format.format(version=self.version)

    @property
    def sec_ch_ua_platform(self) -> str:
        return f'"{self.platform}"'


#: Every released snapshot by name, as a :class:`ChromeProfile`.
SNAPSHOTS: Mapping[str, ChromeProfile] = MappingProxyType({
    name: ChromeProfile(snapshot=name, **data)
    for name, data in REGISTRY.items()
})


def _snapshot_date(name: str) -> date:
    return date(int(name[:4]), int(name[4:6]), int(name[6:8]))


def get_snapshot(name: str = "latest") -> ChromeProfile:
    """Return the :class:`ChromeProfile` of snapshot ``name``.

    ``"latest"`` is the newest snapshot in this release and changes when
    the library is updated. A dated name (``"20261129"``) never changes.
    """
    resolved = LATEST if name == "latest" else str(name)
    try:
        return SNAPSHOTS[resolved]
    except KeyError:
        raise ValueError(
            f"unknown snapshot {name!r}; this release has: "
            f"{', '.join(SNAPSHOTS)} (or 'latest'). A newer snapshot may "
            "need a newer its-a-me-chrome.") from None


def warn_if_stale(name: str, *, today: date | None = None,
                  stacklevel: int = 1) -> None:
    """Warn with :class:`SnapshotAgeWarning` if pinned ``name`` is old."""
    if name == "latest":
        return
    age = ((today or date.today()) - _snapshot_date(name)).days
    if age > STALE_AFTER_DAYS:
        warnings.warn(
            f"snapshot {name!r} is {age} days old; servers may flag the "
            f"Chrome {SNAPSHOTS[name].version} it sends. Consider a newer "
            "snapshot or 'latest'.",
            SnapshotAgeWarning, stacklevel=stacklevel + 1)


def weight_for_priority(
    priority: str, weights: Mapping[int, int] | None = None
) -> int:
    """Return the HTTP/2 PRIORITY weight Chrome uses for ``priority``."""
    weights = URGENCY_WEIGHT if weights is None else weights
    match = re.search(r"u=(\d)", priority)
    return weights.get(int(match.group(1)), 256) if match else 256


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
    spec = profile.contexts.get(context)
    if spec is None:
        raise ValueError(
            f"unknown context {context!r}; choose one of: "
            f"{', '.join(profile.contexts)}")

    if site is None and referer and url:
        site = fetch_site(referer, url)
    site = site or spec.site
    accept = accept or spec.accept
    priority = priority or spec.priority

    # Values for every header Chrome may send; None means "not sent". The
    # snapshot decides which of them appear for this context, and in what
    # order.
    values: dict[str, str | None] = {
        "cache-control": "max-age=0" if reload else None,
        "sec-ch-ua": profile.client_hints,
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": profile.sec_ch_ua_platform,
        "upgrade-insecure-requests": "1",
        "user-agent": profile.user_agent,
        "accept": accept,
        "sec-fetch-site": site,
        "sec-fetch-mode": spec.mode,
        "sec-fetch-user": "?1",
        "sec-fetch-dest": spec.dest,
        "sec-fetch-storage-access": (
            "active" if spec.storage_access and site == "cross-site"
            else None),
        "referer": referer or None,
        "accept-encoding": profile.accept_encoding,
        "accept-language": profile.accept_language,
        "priority": priority,
    }
    order = (profile.navigation_headers if spec.navigation
             else profile.subresource_headers)
    headers = [(name, value) for name in order
               if (value := values[name]) is not None]

    if extra:
        headers = _override(headers, extra)
    return headers


def header_order(headers: Sequence[tuple[str, str]]) -> str:
    """The comma-separated header order string curl_cffi understands."""
    return ",".join(name.lower() for name, _ in headers)


#: Options added by the curl-impersonate ``chrome158-tls`` patch.
_GREASE_SIGALGS = getattr(CurlOpt, "TLS_GREASE_SIGALGS", None)
_TRUST_ANCHORS_PERMUTE = getattr(CurlOpt, "TLS_TRUST_ANCHORS_PERMUTE", None)
TLS_PATCH_AVAILABLE = (_GREASE_SIGALGS is not None
                       and _TRUST_ANCHORS_PERMUTE is not None)
"""Whether the installed curl_cffi can send the full Chrome 158 ClientHello."""


def tls_curl_options(profile: "ChromeProfile", *, warn: bool = False,
                     stacklevel: int = 1) -> dict[CurlOpt, object]:
    """Return the curl options for the profile's extra ClientHello details.

    These need a curl_cffi built on the curl-impersonate ``chrome158-tls``
    patch. Without it, an empty dict is returned (the details are skipped
    and the ClientHello differs from Chrome's in them); with ``warn=True``,
    :class:`TLSFingerprintWarning` is also emitted. :class:`Client` does not
    warn: check :data:`TLS_PATCH_AVAILABLE` instead.
    """
    wanted = profile.tls_grease_sigalgs or profile.tls_trust_anchors
    if not wanted:
        return {}
    if not TLS_PATCH_AVAILABLE:
        if not warn:
            return {}
        warnings.warn(
            f"snapshot {profile.snapshot!r} sends GREASE in the TLS "
            "signature_algorithms and Chrome's trust anchor order, but the "
            "installed curl_cffi cannot (it lacks "
            "CurlOpt.TLS_GREASE_SIGALGS). The ClientHello will differ from "
            "Chrome's and some servers may refuse it; install the patched "
            "curl_cffi (see the README).",
            TLSFingerprintWarning, stacklevel=stacklevel + 1)
        return {}
    options: dict[CurlOpt, object] = {}
    if profile.tls_grease_sigalgs:
        options[_GREASE_SIGALGS] = 1  # type: ignore[index]
    if profile.tls_trust_anchors:
        options[CurlOpt.TLS_TRUST_ANCHORS] = ",".join(
            profile.tls_trust_anchors)
        options[_TRUST_ANCHORS_PERMUTE] = 0  # type: ignore[index]
    return options


def build_extra_fingerprint(
    headers: Sequence[tuple[str, str]], priority: str,
    weights: Mapping[int, int] | None = None,
) -> ExtraFingerprints:
    """Build the curl_cffi ``ExtraFingerprints`` for the given headers."""
    return ExtraFingerprints(
        header_order=header_order(headers),
        http2_stream_weight=weight_for_priority(priority, weights),
        http2_stream_exclusive=1,
    )
