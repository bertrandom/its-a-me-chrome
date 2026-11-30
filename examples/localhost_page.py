#!/usr/bin/env python3
"""Example: load an its-a-you-chrome fingerprint page, like a Chrome navigation.

The its-a-you-chrome server (``uv run its-a-you-chrome`` in
``~/code/its-a-you-chrome``) records the request at
https://localhost:8443/fingerprint and shows its TLS, HTTP/2 and header
fingerprint as HTML. Compare it with real Chrome on the server's ``/results``
page.

``context="document"`` sends the headers Chrome uses for a top-level
navigation (``Sec-Fetch-Dest: document``, an HTML ``Accept``,
``priority: u=0, i``). TLS verification is off because the server's
certificate is self-signed.

Run it with uv::

    uv run python examples/localhost_page.py
"""

from __future__ import annotations

import its_a_me_chrome

URL = "https://localhost:8443/fingerprint"


def main() -> int:
    try:
        page = its_a_me_chrome.get(
            URL,
            context="document",
            verify=False,          # self-signed local certificate
            raise_for_status=False,
            timeout=10,
        )
    except its_a_me_chrome.RequestError as err:
        print(f"Could not reach {URL}: {err}")
        return 2

    print(f"GET {page.url} -> HTTP {page.status_code} {page.reason} "
          f"over HTTP/{page.http_version}")
    print(f"content-type: {page.content_type}")
    print(f"size        : {len(page.content)} bytes")
    print()
    print(page.text)
    return 0 if page.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
