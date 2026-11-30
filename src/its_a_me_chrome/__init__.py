"""its-a-me-chrome -- fetch URLs with a real-Chrome network fingerprint.

Download a file::

    import its_a_me_chrome

    result = its_a_me_chrome.download("https://example.com/cat.jpg", "cat.jpg")
    print(result.path, result.size)

Retrieve a page or call a JSON API::

    page = its_a_me_chrome.get("https://example.com", context="document")
    print(page.status_code, page.text[:15])

    data = its_a_me_chrome.post("https://api.example.com/search",
                         json={"q": "cats"}).json()

Reuse one session across many requests::

    with its_a_me_chrome.Client(referer="https://example.com/") as client:
        client.download(url1, "a.jpg")
        client.download(url2, "downloads/")      # name from the server/URL
        data = client.get(api_url).json()
"""

from importlib.metadata import PackageNotFoundError, version as _version

from .client import (
    ChromeDownloader,
    Client,
    DownloadResult,
    HTTPError,
    RequestError,
    Response,
    ItsAMeChromeError,
    Timeout,
    delete,
    download,
    fetch,
    get,
    head,
    options,
    patch,
    post,
    put,
    request,
)
from .profile import (
    CONTEXTS,
    DEFAULT_IMPERSONATE,
    DEFAULT_VERSION,
    LATEST_SNAPSHOT,
    SNAPSHOTS,
    URGENCY_WEIGHT,
    ChromeProfile,
    Context,
    TLS_PATCH_AVAILABLE,
    SnapshotAgeWarning,
    TLSFingerprintWarning,
    get_snapshot,
    tls_curl_options,
    build_extra_fingerprint,
    build_headers,
    header_order,
    weight_for_priority,
)

try:
    __version__ = _version("its-a-me-chrome")
except PackageNotFoundError:  # running from a source checkout
    __version__ = "0.0.0"

__all__ = [
    # sessions and one-shot helpers
    "Client",
    "ChromeDownloader",
    "download",
    "fetch",
    "request",
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "head",
    "options",
    # results
    "DownloadResult",
    "Response",
    # errors
    "ItsAMeChromeError",
    "RequestError",
    "Timeout",
    "HTTPError",
    # fingerprint profile
    "ChromeProfile",
    "Context",
    "CONTEXTS",
    "DEFAULT_IMPERSONATE",
    "DEFAULT_VERSION",
    # snapshots
    "LATEST_SNAPSHOT",
    "SNAPSHOTS",
    "SnapshotAgeWarning",
    "TLSFingerprintWarning",
    "TLS_PATCH_AVAILABLE",
    "tls_curl_options",
    "get_snapshot",
    # low-level header building
    "URGENCY_WEIGHT",
    "build_extra_fingerprint",
    "build_headers",
    "header_order",
    "weight_for_priority",
    "__version__",
]
