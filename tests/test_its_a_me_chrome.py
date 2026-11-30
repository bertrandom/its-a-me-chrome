"""Tests against a local HTTP/1.1 server (no internet needed)."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import its_a_me_chrome
from its_a_me_chrome import ChromeProfile, Client, HTTPError, build_headers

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


def test_backwards_compatible_name():
    assert its_a_me_chrome.ChromeDownloader is Client
