#!/usr/bin/env python3
"""Example: download a URL to a file with a real-Chrome fingerprint.

Run it with uv (no install needed)::

    uv run python examples/download.py <URL> <OUTPUT>

Examples
--------
Download an image the way a real Chrome would::

    uv run python examples/download.py \\
        https://www.google.com/images/branding/googlelogo/1x/googlelogo_color_272x92dp.png \\
        /tmp/google.png

Against a self-signed host (e.g. the local inspector)::

    uv run python examples/download.py https://localhost:8443/example.jpg \\
        /tmp/example.jpg --insecure --referer https://www.example.com/

Download a page (navigation context)::

    uv run python examples/download.py https://example.com /tmp/example.html \\
        --context document
"""

from __future__ import annotations

import argparse

from its_a_me_chrome import CONTEXTS, DEFAULT_VERSION, ChromeProfile, download


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", help="URL to download")
    parser.add_argument("output",
                        help="file to write, or a directory to write into")
    parser.add_argument("--context", default="image", choices=sorted(CONTEXTS),
                        help="Chrome request context (default: image)")
    parser.add_argument("--referer", default=None,
                        help="Referer header to send")
    parser.add_argument("--version", default=DEFAULT_VERSION,
                        help="Chrome major version for the UA / client hints")
    parser.add_argument("--insecure", action="store_true",
                        help="do not verify TLS certificates")
    parser.add_argument("--overwrite", action="store_true",
                        help="overwrite the output file if it exists")
    args = parser.parse_args()

    profile = ChromeProfile(version=args.version)

    # The whole API in one call:
    result = download(
        args.url,
        args.output,
        profile=profile,
        context=args.context,
        referer=args.referer,
        verify=not args.insecure,
        overwrite=args.overwrite,
    )

    print(f"downloaded {result.url}")
    print(f"  saved to     : {result.path} ({result.size} bytes)")
    print(f"  status       : HTTP {result.status_code} {result.reason} "
          f"over HTTP/{result.http_version}")
    print(f"  content-type : {result.content_type}")
    print(f"  impersonating: {profile.impersonate}")
    print(f"  user-agent   : {profile.user_agent}")
    print(f"  context      : {result.context}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
