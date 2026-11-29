#!/usr/bin/env python3
"""Example: reuse one Chrome-impersonating session for several downloads.

    uv run python examples/reuse_session.py URL [URL ...] --outdir /tmp

Using a single :class:`its_a_me_chrome.Client` keeps the TLS connection (and thus the
impersonation) alive across requests, just like a real browser tab.
"""

from __future__ import annotations

import argparse
import os

from its_a_me_chrome import CONTEXTS, Client, ItsAMeChromeError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("urls", nargs="+", help="URLs to download")
    parser.add_argument("--outdir", default=".", help="where to save files")
    parser.add_argument("--context", default="image", choices=sorted(CONTEXTS))
    parser.add_argument("--referer", default=None)
    parser.add_argument("--insecure", action="store_true")
    args = parser.parse_args()

    with Client(
        context=args.context,
        referer=args.referer,
        verify=not args.insecure,
    ) as client:
        for url in args.urls:
            try:
                result = client.download(url, args.outdir, overwrite=True)
            except (ItsAMeChromeError, OSError) as exc:
                print(f"FAILED {url}: {exc}")
                continue
            name = os.path.basename(result.path)
            print(f"OK {name:<30} {result.size:>9} bytes  "
                  f"HTTP/{result.http_version}  {result.content_type}")

        # Bodies can also be fetched without touching the disk:
        # body = client.fetch(args.urls[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
