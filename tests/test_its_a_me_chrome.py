"""Tests against a local HTTP/1.1 server (no internet needed)."""

from __future__ import annotations

import json
import threading
import time
import warnings
from dataclasses import fields, replace
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import its_a_me_chrome
from its_a_me_chrome import (ChromeProfile, Client, HTTPError, SnapshotAgeWarning,
                             build_headers, get_snapshot)
from its_a_me_chrome.profile import warn_if_stale

PAYLOAD = bytes(range(256)) * 1000


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status=200, body=b"", headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _route(self):
        length = int(self.headers.get("Content-Length") or 0)
        sent = self.rfile.read(length) if length else b""
        path = self.path.split("?")[0]
        if path == "/file.bin":
            self._send(body=PAYLOAD,
                       headers=[("Content-Type", "application/octet-stream")])
        elif path == "/named":
            self._send(body=b"hi", headers=[
                ("Content-Disposition", 'attachment; filename="report.txt"')])
        elif path == "/echo":
            body = json.dumps({
                "method": self.command,
                "path": self.path,
                "headers": [[k.lower(), v] for k, v in self.headers.items()],
                "body": sent.decode(),
            }).encode()
            self._send(body=body, headers=[
                ("Content-Type", "application/json; charset=utf-8"),
                ("Set-Cookie", "a=1; Path=/"),
                ("Set-Cookie", "b=2; Path=/")])
        elif path == "/redirect":
            self._send(302, headers=[("Location", "/echo")])
        elif path == "/missing":
            self._send(404, b'{"error": "nope"}',
                       headers=[("Content-Type", "application/json")])
        elif path == "/limited":
            self._send(429, b"slow down", headers=[("Retry-After", "7")])
        elif path == "/blocked":
            self._send(429, b"Rate limited - CIDR range blocked",
                       headers=[("Content-Type", "text/plain")])
        elif path == "/big-error":
            self._send(503, b"x" * (HTTPError.ERROR_BODY_LIMIT + 10),
                       headers=[("Content-Type", "text/plain")])
        elif path == "/html-error":
            self._send(500, b"<html><body>oops</body></html>",
                       headers=[("Content-Type", "text/html")])
        elif path == "/latin1":
            self._send(body="café".encode("latin-1"), headers=[
                ("Content-Type", "text/plain; charset=ISO-8859-1")])
        elif path == "/slow":
            time.sleep(2)
            self._send(body=b"late")
        else:
            self._send(404)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _route


@pytest.fixture(scope="module")
def base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def _sent_headers(response):
    return response.json()["headers"]


# -- header building ------------------------------------------------------- #
def test_image_headers_follow_chrome_order():
    names = [n for n, _ in build_headers(ChromeProfile(), "image")]
    assert names[:4] == ["sec-ch-ua-platform", "user-agent", "sec-ch-ua",
                         "sec-ch-ua-mobile"]
    assert names[-1] == "priority"


def test_extra_headers_replace_in_place():
    headers = build_headers(ChromeProfile(), "fetch",
                            extra={"Accept": "application/json", "x-a": "1"})
    names = [n.lower() for n, _ in headers]
    assert names.index("accept") == 4
    assert names[-1] == "x-a"


def _header(headers, name):
    return dict((n.lower(), v) for n, v in headers).get(name)


def test_document_headers_skip_cache_control_unless_reload():
    plain = build_headers(ChromeProfile(), "document")
    assert _header(plain, "cache-control") is None
    assert plain[0][0] == "sec-ch-ua"
    reload = build_headers(ChromeProfile(), "document", reload=True)
    assert reload[0] == ("cache-control", "max-age=0")


def test_document_without_referer_is_site_none():
    headers = build_headers(ChromeProfile(), "document",
                            url="https://localhost:8443/")
    assert _header(headers, "sec-fetch-site") == "none"


@pytest.mark.parametrize("referer, url, site", [
    ("https://localhost:8443/results", "https://localhost:8443/",
     "same-origin"),
    ("https://example.com/a", "https://example.com:443/b", "same-origin"),
    ("https://www.example.com/", "https://cdn.example.com/x", "same-site"),
    ("http://example.com/", "https://example.com/", "cross-site"),
    ("https://localhost:8443/", "https://localhost:9000/", "same-site"),
    ("https://other.org/", "https://example.com/", "cross-site"),
    ("https://127.0.0.1/", "https://127.0.0.2/", "cross-site"),
])
def test_site_derived_from_referer_and_url(referer, url, site):
    headers = build_headers(ChromeProfile(), "document", referer=referer,
                            url=url)
    assert _header(headers, "sec-fetch-site") == site


def test_explicit_site_wins_over_derived():
    headers = build_headers(ChromeProfile(), "image", site="same-site",
                            referer="https://a.org/", url="https://b.org/")
    assert _header(headers, "sec-fetch-site") == "same-site"


def test_client_sends_derived_site(base):
    resp = its_a_me_chrome.get(f"{base}/echo", context="document",
                               referer=f"{base}/results")
    sent = _sent_headers(resp)
    assert ["sec-fetch-site", "same-origin"] in sent
    assert "cache-control" not in [n for n, _ in sent]


def test_unknown_context_lists_choices():
    with pytest.raises(ValueError, match="choose one of: image, document"):
        build_headers(ChromeProfile(), "picture")  # type: ignore[arg-type]


def test_user_agent_is_real_chrome():
    ua = ChromeProfile(version="158").user_agent
    assert "Chrome/158.0.0.0 " in ua
    assert "Headless" not in ua


# -- snapshots -------------------------------------------------------------- #
#: The exact bytes snapshot 20261129 must keep sending in every release.
#: Never edit these; add a new snapshot instead.
_PINNED_20261129 = {
    "image": [
        ("sec-ch-ua-platform", '"macOS"'),
        ("user-agent", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
         "AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/158.0.0.0 Safari/537.36"),
        ("sec-ch-ua", '"Chromium";v="158", "Not.A/Brand";v="24", '
         '"Google Chrome";v="158"'),
        ("sec-ch-ua-mobile", "?0"),
        ("accept", "image/jxl,image/avif,image/webp,image/apng,"
         "image/svg+xml,image/*,*/*;q=0.8"),
        ("sec-fetch-site", "cross-site"),
        ("sec-fetch-mode", "no-cors"),
        ("sec-fetch-dest", "image"),
        ("sec-fetch-storage-access", "active"),
        ("referer", "https://example.com/"),
        ("accept-encoding", "gzip, deflate, br, zstd"),
        ("accept-language", "en-US,en;q=0.9"),
        ("priority", "u=2, i"),
    ],
    "document": [
        ("cache-control", "max-age=0"),
        ("sec-ch-ua", '"Chromium";v="158", "Not.A/Brand";v="24", '
         '"Google Chrome";v="158"'),
        ("sec-ch-ua-mobile", "?0"),
        ("sec-ch-ua-platform", '"macOS"'),
        ("upgrade-insecure-requests", "1"),
        ("user-agent", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
         "AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/158.0.0.0 Safari/537.36"),
        ("accept", "text/html,application/xhtml+xml,application/xml;q=0.9,"
         "image/jxl,image/avif,image/webp,image/apng,*/*;q=0.8,"
         "application/signed-exchange;v=b3;q=0.7"),
        ("sec-fetch-site", "cross-site"),
        ("sec-fetch-mode", "navigate"),
        ("sec-fetch-user", "?1"),
        ("sec-fetch-dest", "document"),
        ("referer", "https://example.com/"),
        ("accept-encoding", "gzip, deflate, br, zstd"),
        ("accept-language", "en-US,en;q=0.9"),
        ("priority", "u=0, i"),
    ],
}


@pytest.mark.parametrize("context", list(_PINNED_20261129))
def test_pinned_snapshot_never_changes(context):
    profile = get_snapshot("20261129")
    headers = build_headers(profile, context, referer="https://example.com/",
                            url="https://img.other.org/x", reload=True)
    assert headers == _PINNED_20261129[context]
    assert profile.impersonate == "chrome152"
    assert dict(profile.urgency_weight) == {
        0: 256, 1: 220, 2: 183, 3: 147, 4: 110, 5: 73, 6: 37, 7: 0}


def test_snapshot_20261129_keeps_curl_cffi_tls():
    profile = get_snapshot("20261129")
    assert profile.tls_grease_sigalgs is False
    assert profile.tls_trust_anchors is None
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert its_a_me_chrome.tls_curl_options(profile) == {}


_CHROME158_TRUST_ANCHORS = (
    "44947.2.1,44947.2.6,44947.2.13,44947.2.14,44947.2.15,44947.2.18,"
    "44947.2.19,44947.2.20,52580.200109.1.7,52580.200109.1.8,"
    "52580.200109.1.9,52580.200109.1.10,52580.200109.1.11,"
    "52580.200109.1.12,52580.200109.1.13,52580.200109.1.18,"
    "52580.200109.1.19,11129.9.1,11129.9.4,11129.9.5,11129.9.6,11129.9.7,"
    "11129.9.8,11129.9.10,11129.9.11,11129.9.12,11129.9.13,11129.9.15"
)


def test_snapshot_20261130_tls_details():
    profile = get_snapshot("20261130")
    assert profile.impersonate == "chrome152_macos"
    assert profile.tls_grease_sigalgs is True
    assert ",".join(profile.tls_trust_anchors) == _CHROME158_TRUST_ANCHORS
    # Everything else is 20261129's.
    old = get_snapshot("20261129")
    for name in ("version", "platform", "user_agent_format", "contexts",
                 "navigation_headers", "subresource_headers"):
        assert getattr(profile, name) == getattr(old, name), name


@pytest.mark.skipif(not its_a_me_chrome.TLS_PATCH_AVAILABLE,
                    reason="needs curl_cffi with the chrome158-tls patch")
def test_tls_curl_options_with_patch():
    from curl_cffi.const import CurlOpt
    options = its_a_me_chrome.tls_curl_options(get_snapshot("20261130"))
    assert options == {
        CurlOpt.TLS_GREASE_SIGALGS: 1,
        CurlOpt.TLS_TRUST_ANCHORS: _CHROME158_TRUST_ANCHORS,
        CurlOpt.TLS_TRUST_ANCHORS_PERMUTE: 0,
    }


def test_tls_curl_options_without_patch_is_quiet(monkeypatch):
    from its_a_me_chrome import profile as profile_module
    monkeypatch.setattr(profile_module, "TLS_PATCH_AVAILABLE", False)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert its_a_me_chrome.tls_curl_options(
            get_snapshot("20261130")) == {}
        Client().close()  # the default client does not warn either


def test_tls_curl_options_without_patch_warns_on_request(monkeypatch):
    from its_a_me_chrome import profile as profile_module
    monkeypatch.setattr(profile_module, "TLS_PATCH_AVAILABLE", False)
    with pytest.warns(its_a_me_chrome.TLSFingerprintWarning,
                      match="20261130"):
        assert its_a_me_chrome.tls_curl_options(
            get_snapshot("20261130"), warn=True) == {}


def test_every_snapshot_spells_out_every_field():
    from its_a_me_chrome._snapshots import REGISTRY
    wanted = {f.name for f in fields(ChromeProfile)} - {"snapshot"}
    for name, data in REGISTRY.items():
        assert set(data) == wanted, name
        assert name.isdigit() and len(name) == 8, name


def test_latest_resolves_to_a_dated_snapshot():
    latest = get_snapshot("latest")
    assert latest.snapshot == its_a_me_chrome.LATEST_SNAPSHOT
    assert latest == get_snapshot() == ChromeProfile()
    assert latest is its_a_me_chrome.SNAPSHOTS[latest.snapshot]


def test_unknown_snapshot_lists_choices():
    with pytest.raises(ValueError, match="unknown snapshot '19990101'.*20261129"):
        get_snapshot("19990101")
    with pytest.raises(ValueError, match="unknown snapshot"):
        Client(snapshot="nope")


def test_snapshot_and_profile_are_exclusive():
    with pytest.raises(ValueError, match="not both"):
        Client(ChromeProfile(), snapshot="latest")


def test_client_reports_snapshot(base):
    with Client(snapshot="20261129") as client:
        assert client.profile.snapshot == "20261129"
        resp = client.get(f"{base}/echo")
    assert resp.profile.snapshot == "20261129"
    assert its_a_me_chrome.get(f"{base}/echo").profile.snapshot == \
        its_a_me_chrome.LATEST_SNAPSHOT


def test_old_pinned_snapshot_warns():
    with pytest.warns(SnapshotAgeWarning, match="'20261129' is 366 days"):
        warn_if_stale("20261129", today=date(2027, 11, 30))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        warn_if_stale("20261129", today=date(2027, 11, 29))
        warn_if_stale("latest", today=date(2099, 1, 1))


def test_customised_snapshot_keeps_its_name():
    profile = replace(get_snapshot("20261129"), accept_language="fr-FR")
    assert profile.snapshot == "20261129"
    assert _header(build_headers(profile, "fetch"), "accept-language") == \
        "fr-FR"


# -- requests ---------------------------------------------------------------- #
def test_get_json_and_default_fetch_context(base):
    resp = its_a_me_chrome.get(f"{base}/echo", params={"q": "cats"})
    assert resp.ok and resp.status_code == 200
    assert resp.json()["path"] == "/echo?q=cats"
    assert resp.context == "fetch"
    assert ["sec-fetch-dest", "empty"] in _sent_headers(resp)


def test_client_request_defaults_to_fetch_context(base):
    with Client() as client:
        assert client.get(f"{base}/echo").context == "fetch"
        assert client.fetch(f"{base}/file.bin") == PAYLOAD


def test_client_context_applies_everywhere(base):
    with Client(context="document") as client:
        assert client.get(f"{base}/echo").context == "document"


def test_post_json_body(base):
    resp = its_a_me_chrome.post(f"{base}/echo", json={"q": 1})
    assert json.loads(resp.json()["body"]) == {"q": 1}


def test_headers_case_insensitive_and_repeated(base):
    resp = its_a_me_chrome.get(f"{base}/echo")
    assert resp.headers["Content-Type"] == resp.content_type
    assert resp.encoding == "utf-8"
    assert resp.headers.get_list("set-cookie") == ["a=1; Path=/",
                                                    "b=2; Path=/"]


def test_redirects_report_final_url(base):
    resp = its_a_me_chrome.get(f"{base}/redirect")
    assert resp.url == f"{base}/echo"
    assert resp.requested_url == f"{base}/redirect"

    raw = its_a_me_chrome.get(f"{base}/redirect", allow_redirects=False,
                       raise_for_status=False)
    assert raw.status_code == 302


def test_http_error_keeps_response(base):
    with pytest.raises(HTTPError) as info:
        its_a_me_chrome.get(f"{base}/missing")
    assert info.value.status_code == 404
    assert info.value.response.json() == {"error": "nope"}

    resp = its_a_me_chrome.get(f"{base}/missing", raise_for_status=False)
    assert not resp.ok


def test_declared_charset(base):
    assert its_a_me_chrome.get(f"{base}/latin1").text == "café"


def test_timeout(base):
    with pytest.raises(its_a_me_chrome.Timeout):
        its_a_me_chrome.get(f"{base}/slow", timeout=0.5)


def test_connection_error():
    with pytest.raises(its_a_me_chrome.RequestError):
        its_a_me_chrome.get("http://127.0.0.1:1/", timeout=2)


# -- downloads --------------------------------------------------------------- #
def test_download_to_file(base, tmp_path: Path):
    result = its_a_me_chrome.download(f"{base}/file.bin", tmp_path / "x.bin")
    assert result.ok and result.size == len(PAYLOAD)
    assert result.path.read_bytes() == PAYLOAD
    assert result.context == "image"
    assert not (tmp_path / "x.bin.part").exists()


def test_download_into_directory_uses_server_name(base, tmp_path: Path):
    result = its_a_me_chrome.download(f"{base}/named", tmp_path)
    assert result.path == tmp_path / "report.txt"


def test_download_refuses_existing_file_before_requesting(tmp_path: Path):
    target = tmp_path / "x.bin"
    target.write_bytes(b"keep")
    # The URL is unreachable: the check must happen before any request.
    with pytest.raises(FileExistsError):
        its_a_me_chrome.download("http://127.0.0.1:1/", target)
    assert target.read_bytes() == b"keep"


def test_download_overwrite(base, tmp_path: Path):
    target = tmp_path / "x.bin"
    target.write_bytes(b"old")
    its_a_me_chrome.download(f"{base}/file.bin", target, overwrite=True)
    assert target.read_bytes() == PAYLOAD


def test_download_http_error_writes_nothing(base, tmp_path: Path):
    with pytest.raises(HTTPError):
        its_a_me_chrome.download(f"{base}/missing", tmp_path / "x")
    assert list(tmp_path.iterdir()) == []


def test_http_error_carries_headers(base, tmp_path: Path):
    with pytest.raises(HTTPError) as info:
        its_a_me_chrome.download(f"{base}/limited", tmp_path / "x")
    assert info.value.status_code == 429
    assert info.value.response is None
    assert info.value.headers["Retry-After"] == "7"
    assert list(tmp_path.iterdir()) == []

    with pytest.raises(HTTPError) as info:
        its_a_me_chrome.get(f"{base}/limited")
    assert info.value.headers["retry-after"] == "7"


def test_http_error_carries_body(base, tmp_path: Path):
    for call in (
        lambda: its_a_me_chrome.download(f"{base}/blocked", tmp_path / "x"),
        lambda: its_a_me_chrome.get(f"{base}/blocked"),
    ):
        with pytest.raises(HTTPError) as info:
            call()
        err = info.value
        assert err.content == b"Rate limited - CIDR range blocked"
        assert err.text == "Rate limited - CIDR range blocked"
        assert not err.body_truncated
        assert str(err).endswith(": Rate limited - CIDR range blocked")
    assert list(tmp_path.iterdir()) == []


def test_download_error_body_is_capped(base, tmp_path: Path):
    with pytest.raises(HTTPError) as info:
        its_a_me_chrome.download(f"{base}/big-error", tmp_path / "x")
    assert len(info.value.content) == HTTPError.ERROR_BODY_LIMIT
    assert info.value.body_truncated
    assert str(info.value).endswith("...")


def test_html_error_body_kept_out_of_message(base):
    with pytest.raises(HTTPError) as info:
        its_a_me_chrome.get(f"{base}/html-error")
    assert "oops" in info.value.text
    assert "oops" not in str(info.value)


def test_download_result_raise_for_status_carries_body(base, tmp_path: Path):
    result = its_a_me_chrome.download(f"{base}/blocked", tmp_path / "x",
                                      raise_for_status=False)
    with pytest.raises(HTTPError) as info:
        result.raise_for_status()
    assert info.value.text == "Rate limited - CIDR range blocked"


def test_backwards_compatible_name():
    assert its_a_me_chrome.ChromeDownloader is Client
