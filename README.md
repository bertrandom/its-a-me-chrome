# its-a-me-chrome

[![PyPI](https://img.shields.io/pypi/v/its-a-me-chrome)](https://pypi.org/project/its-a-me-chrome/)
[![Python versions](https://img.shields.io/pypi/pyversions/its-a-me-chrome)](https://pypi.org/project/its-a-me-chrome/)
[![License](https://img.shields.io/pypi/l/its-a-me-chrome)](https://github.com/bertrandom/its-a-me-chrome/blob/main/LICENSE)

<p align="center">
  <img src="https://raw.githubusercontent.com/bertrandom/its-a-me-chrome/main/assets/chrome.jpg" alt="A cartoon Chrome logo in a red cap and overalls, holding a wrench, says &quot;It's-a me, Chrome!&quot; in a pixel-art desert with a T-rex and pterodactyls" width="830">
</p>

Fetch URLs — download files, load pages, call APIs — with the network
fingerprint of a **real Chrome browser**.

`its-a-me-chrome` wraps [`curl_cffi`](https://github.com/lexiforest/curl_cffi)
(curl-impersonate) and reproduces:

* the **TLS ClientHello / JA3 / JA4** and **HTTP/2** fingerprint of Chrome
  158 (`chrome152_macos`). Two ClientHello details need a patched
  curl_cffi; see [Full Chrome 158 ClientHello](#full-chrome-158-clienthello);
* the real Chrome `User-Agent`;
* Chrome's exact header set **and header order**;
* the `priority: u=N, i` header and the matching HTTP/2 `PRIORITY` weight.

## Install

Available on [PyPI](https://pypi.org/project/its-a-me-chrome/):

```bash
pip install its-a-me-chrome
```

or with uv:

```bash
uv add its-a-me-chrome
```

Requires Python 3.10+.

## Quick start

```python
import its_a_me_chrome

# Download a file (streamed to disk, written atomically)
result = its_a_me_chrome.download("https://example.com/cat.jpg", "cat.jpg")
print(result.path, result.size)

# Load a page as a top-level navigation would
page = its_a_me_chrome.get("https://example.com", context="document")
print(page.text[:200])

# Call a JSON API
data = its_a_me_chrome.post("https://api.example.com/search",
                     json={"q": "cats"},
                     headers={"x-api-key": token}).json()
```

### Reusing a session

A `Client` keeps connections and cookies between requests, like one browser
tab. Defaults you pass to it apply to every call and can be overridden per
call.

```python
with its_a_me_chrome.Client(referer="https://example.com/") as client:
    client.download(url1, "a.jpg")
    client.download(url2, "downloads/")       # filename from server or URL
    body = client.fetch(url3)                 # bytes, nothing written
    data = client.get(api_url, params={"page": 2}).json()
```

### Errors

All errors derive from `its_a_me_chrome.ItsAMeChromeError`:

| exception     | when                                                        |
|---------------|-------------------------------------------------------------|
| `RequestError`| DNS, TLS, connection failures                               |
| `Timeout`     | the request took longer than `timeout` (a `RequestError`)   |
| `HTTPError`   | non-2xx status; `.status_code`, `.url`, `.headers`, `.content`/`.text`, `.response` |

Non-2xx responses raise by default. Pass `raise_for_status=False` to get
the response back instead, then check `.ok`. For `request`/`get`/..., the
error carries the full response, so the error body is not lost:

```python
try:
    its_a_me_chrome.get(url)
except its_a_me_chrome.HTTPError as err:
    print(err.status_code, err.response.text)
```

`err.headers` and `err.content` / `err.text` hold the response headers
and body for every call, downloads included (where `err.response` is
`None`). So a 429's `Retry-After` and the server's explanation are always
readable:

```python
try:
    its_a_me_chrome.download(url, "out.bin")
except its_a_me_chrome.HTTPError as err:
    if err.status_code == 429:
        wait = err.headers.get("retry-after")
        print(err.text)  # e.g. "Rate limited - CIDR range blocked"
```

A download keeps at most 64 KiB of an error body
(`HTTPError.ERROR_BODY_LIMIT`); `err.body_truncated` is `True` if the server
sent more. A short plain-text or JSON body is also added to the message, so
it appears in tracebacks:

```
its_a_me_chrome.client.HTTPError: HTTP 429 for https://...: Rate limited - CIDR range blocked
```

`download()` raises `FileExistsError` **before sending anything** if the
target file exists, unless you pass `overwrite=True`.

## Request contexts

`context=` sets the `Sec-Fetch-*` / `Accept` headers and the priority to match
how Chrome tags each resource type:

| context    | `Sec-Fetch-Dest` | `priority` | default for                         |
|------------|------------------|------------|-------------------------------------|
| `image`    | `image`          | `u=2, i`   | `download()`, `fetch()`             |
| `document` | `document`       | `u=0, i`   | — (use for HTML pages)              |
| `script`   | `script`         | `u=2, i`   |                                     |
| `style`    | `style`          | `u=2, i`   |                                     |
| `font`     | `font`           | `u=3, i`   |                                     |
| `fetch`    | `empty`          | `u=3, i`   | `request()`, `get()`, `post()`, ... |
| `generic`  | `empty`          | `u=3, i`   |                                     |

Setting `Client(context=...)` makes that context the default for every call
on that client.

When you pass `referer=`, `Sec-Fetch-Site` is worked out from the referer and
the request URL (`same-origin`, `same-site` or `cross-site`), as Chrome does.
Without one, a `document` request is sent as `none`, like a URL typed into the
address bar. `cache-control: max-age=0`, which Chrome sends only on reload, is
not sent.

## Snapshots: following Chrome, or pinning it

Chrome keeps changing its headers and TLS/HTTP-2 fingerprint, and this
library updates to match. Everything that goes on the wire (User-Agent,
client hints, header order, `Accept` values, priorities, TLS profile) comes
from a **snapshot**, named after the date it was captured and verified
against a real Chrome:

```python
its_a_me_chrome.get(url)                          # snapshot="latest"
its_a_me_chrome.get(url, snapshot="20261129")     # pinned
its_a_me_chrome.Client(snapshot="20261129")
```

* `"latest"` (the default) means you're OK with the requests changing when
  you upgrade its-a-me-chrome.
* A dated snapshot sends exactly the same bytes in every later release.
  Pinning a snapshot your installed version doesn't have raises
  `ValueError`. Pins older than a year emit `SnapshotAgeWarning`, since
  servers may start flagging an old Chrome.

The snapshot actually used is on every result as `result.profile.snapshot`
(`"latest"` is resolved to its date), so you can log it. Available snapshots
are in `its_a_me_chrome.SNAPSHOTS`; `get_snapshot(name)` returns one as a
`ChromeProfile`, which you can adjust and pass as `profile=`:

```python
from dataclasses import replace
profile = replace(its_a_me_chrome.get_snapshot("20261129"),
                  accept_language="fr-FR,fr;q=0.9")
```

| snapshot   | Chrome | TLS/HTTP-2 (`curl_cffi`) | extra ClientHello details |
|------------|--------|--------------------------|---------------------------|
| `20261129` | 158    | `chrome152`              | none                      |
| `20261130` | 158    | `chrome152_macos`        | sigalg GREASE, sorted trust anchors |

## Full Chrome 158 ClientHello

Chrome 158's ClientHello has two details that stock curl_cffi (0.17.0)
cannot produce:

* a **GREASE value first in `signature_algorithms`**;
* the **trust anchor IDs** (extension `0xca34`) **in sorted order**;
  curl-impersonate shuffles them on every connection.

Some servers use these to tell curl_cffi from Chrome, refusing stock
curl_cffi requests (for example with `429`) that a real Chrome gets
through.

Snapshot `20261130` (the current `latest`) asks for both. It needs a
curl_cffi built on the `chrome158-tls` branch of curl-impersonate, which adds
two opt-in curl options (`CURLOPT_TLS_GREASE_SIGALGS`,
`CURLOPT_TLS_TRUST_ANCHORS_PERMUTE`). With stock curl_cffi (what `pip
install` gives you) the library works as before and quietly skips them;
`its_a_me_chrome.TLS_PATCH_AVAILABLE` says which you have. To get a warning
instead, call `its_a_me_chrome.tls_curl_options(profile, warn=True)`, which
emits `TLSFingerprintWarning` when the details can't be sent.

Building the patched curl_cffi (macOS arm64):

```bash
# curl-impersonate, branch chrome158-tls (needs cmake, ninja, pkg-config, go)
cd ../curl-impersonate
make configure CMAKE_CONFIGURE_ARGS="-DCMAKE_INSTALL_PREFIX=$PWD/install"
make build && cmake --install build
# curl_cffi links one static archive: merge libcurl and its dependencies
mkdir -p cffi-lib && libtool -static -o cffi-lib/libcurl-impersonate.a \
  install/lib/libcurl-impersonate.a install/lib/curl-impersonate/*.a
# (plus a cffi-lib/libcurl-impersonate.pc listing only system libraries)

# curl_cffi 0.17.0, branch chrome158-tls
cd ../curl_cffi
cp -R ../curl-impersonate/install/include/curl include/curl
IMPERSONATE_BUILD_DIR=$PWD/../curl-impersonate/cffi-lib uv build --wheel
```

For Linux x86_64, `scripts/build-curl-cffi-linux.sh` does the same inside an
Ubuntu 24.04 Docker container (see the comment at its top for the `docker
run` command). The wheel needs glibc 2.39 or newer.

In this repository, `[tool.uv.sources]` in `pyproject.toml` points uv at
those wheels on macOS arm64 and Linux x86_64 (local use only; the published
package depends on `curl-cffi` from PyPI as usual).

## API

One-shot functions (each opens and closes its own session):

* `download(url, path, *, context, referer, headers, params, overwrite, raise_for_status, profile, snapshot, verify, timeout, proxy) -> DownloadResult`
* `fetch(url, *, context, referer, headers, params, raise_for_status, profile, snapshot, verify, timeout, proxy) -> bytes`
* `request(method, url, *, params, data, json, context, referer, headers, raise_for_status, allow_redirects, profile, snapshot, verify, timeout, proxy) -> Response`
* `get`, `post`, `put`, `patch`, `delete`, `head`, `options` — same options as `request`

`Client(profile=None, *, snapshot, context, referer, verify, timeout, proxy, headers)` has
the same methods; their options override the client's defaults.

Results (`Response` and `DownloadResult` have these in common):

* `.url` (final URL after redirects), `.requested_url`
* `.status_code`, `.reason`, `.ok`, `.raise_for_status()`
* `.headers` — case-insensitive; `.headers.get_list("set-cookie")` for repeated headers
* `.content_type`, `.http_version`, `.elapsed` (seconds), `.context`, `.profile`

`Response` adds `.method`, `.content` / `.body` (bytes), `.encoding`,
`.text`, `.json()`. `DownloadResult` adds `.path` and `.size`.

`ChromeProfile` describes the Chrome being impersonated (`version`,
`impersonate`, `platform`, `accept_language`, `accept_encoding`, header order,
contexts, priorities, and the `snapshot` it comes from). `ChromeProfile()` is
the latest snapshot. Pass either `profile=` or `snapshot=`, not both.

> `ChromeDownloader` is the former name of `Client` and still works.

## Examples

```bash
uv run python examples/download.py <URL> <OUTPUT> [--context image] [--referer ...]
```

```bash
uv run python examples/reuse_session.py URL [URL ...] --outdir /tmp
```

```bash
uv run python examples/request.py <URL> [--context document] [--method POST] [--json '{"q":1}']
```

Against a self-signed host, add `--insecure`.

```bash
uv run python examples/localhost_page.py   # loads https://localhost:8443/fingerprint as a page
```

## Development

```bash
uv run pytest
```

The tests run against a local HTTP server and need no network access.
