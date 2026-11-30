"""Frozen snapshot data: what Chrome put on the wire as of a given date.

Each snapshot is named after the date (``YYYYMMDD``) it was captured and
verified against a real Chrome. A released snapshot **never changes**: code
that pins ``snapshot="20261129"`` must keep sending exactly the same bytes in
every later release. To follow a newer Chrome, add a new snapshot and point
:data:`LATEST` at it.

Rules for editing this file:

* never edit the values of a released snapshot (only fix a typo before the
  snapshot ships);
* each snapshot spells out every :class:`~its_a_me_chrome.ChromeProfile`
  field, so changing a default elsewhere cannot leak into it (a test checks
  this);
* keep values literal here: do not share mutable or "current" constants
  between snapshots.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping


@dataclass(frozen=True)
class ContextSpec:
    """The fetch metadata Chrome sends for one request context."""

    accept: str
    dest: str
    mode: str
    site: str
    priority: str
    storage_access: bool = False
    navigation: bool = False


# --------------------------------------------------------------------------- #
# 20261129 -- Chrome 158 on macOS, TLS/HTTP-2 via curl_cffi ``chrome152``.
# Header order and priority weights measured with a TLS/HTTP-2 inspector.
# --------------------------------------------------------------------------- #
_IMAGE_ACCEPT_20261129 = (
    "image/jxl,image/avif,image/webp,image/apng,image/svg+xml,"
    "image/*,*/*;q=0.8"
)
_DOCUMENT_ACCEPT_20261129 = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/jxl,image/avif,image/webp,image/apng,*/*;q=0.8,"
    "application/signed-exchange;v=b3;q=0.7"
)

S20261129: Mapping[str, Any] = MappingProxyType(dict(
    version="158",
    impersonate="chrome152",
    platform="macOS",
    accept_language="en-US,en;q=0.9",
    accept_encoding="gzip, deflate, br, zstd",
    user_agent_format=(
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/{version}.0.0.0 Safari/537.36"
    ),
    client_hints_format=(
        '"Chromium";v="{version}", "Not.A/Brand";v="24", '
        '"Google Chrome";v="{version}"'
    ),
    contexts=MappingProxyType({
        "image": ContextSpec(_IMAGE_ACCEPT_20261129, "image", "no-cors",
                             "cross-site", "u=2, i", storage_access=True),
        "document": ContextSpec(_DOCUMENT_ACCEPT_20261129, "document",
                                "navigate", "none", "u=0, i",
                                navigation=True),
        "script": ContextSpec("*/*", "script", "no-cors", "cross-site",
                              "u=2, i"),
        "style": ContextSpec("text/css,*/*;q=0.1", "style", "no-cors",
                             "cross-site", "u=2, i"),
        "font": ContextSpec("*/*", "font", "cors", "cross-site", "u=3, i"),
        "fetch": ContextSpec("*/*", "empty", "cors", "cross-site", "u=3, i"),
        "generic": ContextSpec("*/*", "empty", "no-cors", "cross-site",
                               "u=3, i"),
    }),
    # RFC 9218 urgency (u=N) -> legacy HTTP/2 PRIORITY weight.
    urgency_weight=MappingProxyType({
        0: 256, 1: 220, 2: 183, 3: 147, 4: 110, 5: 73, 6: 37, 7: 0,
    }),
    navigation_headers=(
        "cache-control",
        "sec-ch-ua",
        "sec-ch-ua-mobile",
        "sec-ch-ua-platform",
        "upgrade-insecure-requests",
        "user-agent",
        "accept",
        "sec-fetch-site",
        "sec-fetch-mode",
        "sec-fetch-user",
        "sec-fetch-dest",
        "referer",
        "accept-encoding",
        "accept-language",
        "priority",
    ),
    subresource_headers=(
        "sec-ch-ua-platform",
        "user-agent",
        "sec-ch-ua",
        "sec-ch-ua-mobile",
        "accept",
        "sec-fetch-site",
        "sec-fetch-mode",
        "sec-fetch-dest",
        "sec-fetch-storage-access",
        "referer",
        "accept-encoding",
        "accept-language",
        "priority",
    ),
    # TLS details curl_cffi's profile already sends as it chooses.
    tls_grease_sigalgs=False,
    tls_trust_anchors=None,
))


# --------------------------------------------------------------------------- #
# 20261130 -- 20261129 plus the two ClientHello details Chrome 158 has and
# curl_cffi's profiles lack: a GREASE value first in signature_algorithms and
# the trust anchor IDs (extension 0xca34) in sorted order, not shuffled.
# Uses the macOS ``chrome152_macos`` profile to match the macOS User-Agent.
# Needs a curl_cffi built on the curl-impersonate ``chrome158-tls`` patch
# (``CurlOpt.TLS_GREASE_SIGALGS``); without it the two details are skipped
# and :class:`~its_a_me_chrome.TLSFingerprintWarning` is emitted.
# Shares the immutable values (strings, tuples, read-only mappings, frozen
# ContextSpecs) of 20261129; everything that differs is spelled out here.
# --------------------------------------------------------------------------- #
S20261130: Mapping[str, Any] = MappingProxyType({
    **S20261129,
    "impersonate": "chrome152_macos",
    "tls_grease_sigalgs": True,
    # Exactly the IDs and order a real Chrome 158 sent on 2026-11-30.
    "tls_trust_anchors": (
        "44947.2.1", "44947.2.6", "44947.2.13", "44947.2.14", "44947.2.15",
        "44947.2.18", "44947.2.19", "44947.2.20",
        "52580.200109.1.7", "52580.200109.1.8", "52580.200109.1.9",
        "52580.200109.1.10", "52580.200109.1.11", "52580.200109.1.12",
        "52580.200109.1.13", "52580.200109.1.18", "52580.200109.1.19",
        "11129.9.1", "11129.9.4", "11129.9.5", "11129.9.6", "11129.9.7",
        "11129.9.8", "11129.9.10", "11129.9.11", "11129.9.12", "11129.9.13",
        "11129.9.15",
    ),
})


#: Every released snapshot, oldest first.
REGISTRY: Mapping[str, Mapping[str, Any]] = MappingProxyType({
    "20261129": S20261129,
    "20261130": S20261130,
})

#: The snapshot ``"latest"`` resolves to in this release.
LATEST = "20261130"
