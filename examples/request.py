#!/usr/bin/env python3
"""Example: retrieve a page or call an API with a real-Chrome fingerprint.

Run it with uv (no install needed)::

    uv run python examples/request.py <URL>

Examples
--------
Fetch a page the way a top-level navigation would and print its title::

    uv run python examples/request.py https://example.com --context document

Call a JSON API::

    uv run python examples/request.py https://api.example.com/search \\
        --method POST --json '{"q": "cats"}'

Against a self-signed host::

    uv run python examples/request.py https://localhost:8443/api \\
        --insecure --header 'x-api-key: secret'
"""

from __future__ import annotations

import argparse
import json
import sys

from its_a_me_chrome import CONTEXTS, DEFAULT_VERSION, ChromeProfile, request


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", help="URL to retrieve")
    parser.add_argument("--method", default="GET",
                        help="HTTP method (default: GET)")
    parser.add_argument("--context", default="fetch", choices=sorted(CONTEXTS),
                        help="Chrome request context (default: fetch)")
    parser.add_argument("--referer", default=None,
                        help="Referer header to send")
    parser.add_argument("--json", dest="json_body", default=None,
                        help="JSON request body (implies a JSON Content-Type)")
    parser.add_argument("--data", default=None,
                        help="raw form/body payload to send")
    parser.add_argument("--param", action="append", default=[],
                        metavar="KEY=VALUE", help="query parameter (repeatable)")
    parser.add_argument("--header", action="append", default=[],
                        metavar="NAME: VALUE", help="extra header (repeatable)")
    parser.add_argument("--version", default=DEFAULT_VERSION,
                        help="Chrome major version for the UA / client hints")
    parser.add_argument("--insecure", action="store_true",
                        help="do not verify TLS certificates")
    parser.add_argument("--no-redirects", dest="allow_redirects",
                        action="store_false",
                        help="do not follow redirects")
    parser.add_argument("--binary", action="store_true",
                        help="write the raw body to stdout instead of text")
    args = parser.parse_args()

    params = {}
    for item in args.param:
        key, _, value = item.partition("=")
        params[key] = value
    headers = {}
    for item in args.header:
        name, _, value = item.partition(":")
        headers[name.strip()] = value.strip()

    profile = ChromeProfile(version=args.version)

    response = request(
        args.method,
        args.url,
        params=params or None,
        data=args.data,
        json=json.loads(args.json_body) if args.json_body else None,
        profile=profile,
        context=args.context,
        referer=args.referer,
        headers=headers or None,
        verify=not args.insecure,
        allow_redirects=args.allow_redirects,
        raise_for_status=False,
    )

    if args.binary:
        sys.stdout.buffer.write(response.content)
    else:
        print(f"{response.method} {response.url}")
        print(f"  status       : HTTP {response.status_code} {response.reason} "
              f"over HTTP/{response.http_version}")
        print(f"  content-type : {response.headers.get('content-type')}")
        print(f"  size         : {len(response.content)} bytes")
        print(f"  impersonating: {profile.impersonate}")
        print(f"  context      : {response.context}")
        print()
        print(response.text)
    return 0 if response.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
