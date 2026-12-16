"""Find a reference photo for a dish and fetch its bytes.

Uses Wikimedia only: an en.wikipedia article's lead image first (best
relevance for dish names), Wikimedia Commons search second. No API key.
Nothing is written here - the caller stores the bytes.
"""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "MealPlanner/1.0 (local home meal planner; no-auth; low volume)"
TIMEOUT = 12
MAX_BYTES = 8 * 1024 * 1024
ALLOWED_SUFFIXES = (".wikipedia.org", ".wikimedia.org")

MAGIC = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF8", "gif"),
)


class ImageError(Exception):
    pass


def _allowed(url: str) -> bool:
    host = urllib.parse.urlparse(url).hostname or ""
    return any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in ALLOWED_SUFFIXES)


def _host_allowed(host: str, suffixes: list[str] | tuple[str, ...]) -> bool:
    host = (host or "").lower()
    for raw in suffixes:
        suffix = str(raw).strip().lower().lstrip(".")
        if not suffix:
            continue
        if host == suffix or host.endswith("." + suffix):
            return True
    return False


def _api(host: str, params: dict) -> dict:
    query = {**params, "format": "json", "formatversion": "2"}
    url = f"https://{host}/w/api.php?{urllib.parse.urlencode(query)}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ImageError(f"lookup failed: {exc}") from exc


def _clean(value: str | None) -> str:
    if not value:
        return ""
    text = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _first_page(payload: dict) -> dict | None:
    pages = (payload.get("query") or {}).get("pages") or []
    if isinstance(pages, dict):  # older formatversion fallback
        pages = list(pages.values())
    for page in pages:
        if page.get("thumbnail") or page.get("imageinfo"):
            return page
    return pages[0] if pages else None


def _file_info(file_name: str) -> dict | None:
    if not file_name:
        return None
    payload = _api(
        "commons.wikimedia.org",
        {
            "action": "query",
            "titles": f"File:{file_name}",
            "prop": "imageinfo",
            "iiprop": "url|extmetadata",
            "iiurlwidth": "1000",
        },
    )
    page = _first_page(payload)
    if not page:
        return None
    info = (page.get("imageinfo") or [{}])[0]
    url = info.get("thumburl") or info.get("url")
    if not url:
        return None
    meta = info.get("extmetadata") or {}
    return {
        "url": url,
        "source": info.get("descriptionurl") or info.get("descriptionshorturl") or url,
        "credit": _clean((meta.get("Artist") or {}).get("value")),
        "license": _clean((meta.get("LicenseShortName") or {}).get("value")),
        "title": page.get("title", ""),
    }


def _from_wikipedia(query: str) -> dict | None:
    payload = _api(
        "en.wikipedia.org",
        {
            "action": "query",
            "generator": "search",
            "gsrsearch": query,
            "gsrnamespace": "0",
            "gsrlimit": "3",
            "prop": "pageimages",
            "piprop": "name|thumbnail",
            "pithumbsize": "1000",
        },
    )
    pages = (payload.get("query") or {}).get("pages") or []
    for page in pages:
        file_name = page.get("pageimage")
        if not file_name:
            continue
        found = _file_info(file_name)
        if found:
            found["origin"] = "wikipedia"
            return found
    return None


def _from_commons(query: str) -> dict | None:
    payload = _api(
        "commons.wikimedia.org",
        {
            "action": "query",
            "generator": "search",
            "gsrsearch": f"filetype:bitmap {query}",
            "gsrnamespace": "6",
            "gsrlimit": "3",
            "prop": "imageinfo",
            "iiprop": "url|extmetadata",
            "iiurlwidth": "1000",
        },
    )
    for page in (payload.get("query") or {}).get("pages") or []:
        info = (page.get("imageinfo") or [{}])[0]
        url = info.get("thumburl") or info.get("url")
        if not url:
            continue
        meta = info.get("extmetadata") or {}
        return {
            "url": url,
            "source": info.get("descriptionurl") or url,
            "credit": _clean((meta.get("Artist") or {}).get("value")),
            "license": _clean((meta.get("LicenseShortName") or {}).get("value")),
            "title": page.get("title", ""),
            "origin": "commons",
        }
    return None


def find(query: str) -> dict:
    """Return {url, source, credit, license, title, origin} or raise ImageError."""
    cleaned = " ".join(str(query or "").split())
    if not cleaned:
        raise ImageError("give something to search for, e.g. 'tomato soup'")

    last_error: Exception | None = None
    for finder in (_from_wikipedia, _from_commons):
        try:
            found = finder(cleaned)
        except ImageError as exc:
            last_error = exc
            continue
        if found and _allowed(found["url"]):
            found["query"] = cleaned
            return found

    hint = f" ({last_error})" if last_error else ""
    raise ImageError(f"no image found for '{cleaned}'{hint}")


def download(
    url: str,
    allow_any: bool = False,
    allowed_hosts: list[str] | tuple[str, ...] | None = None,
) -> tuple[bytes, str]:
    """Fetch image bytes and return (data, extension). Validates type and size.

    allow_any lets the caller fetch a user-supplied URL instead of a Wikimedia
    one; scheme, content type, magic bytes and the size cap are still enforced.
    allowed_hosts, when non-empty, restricts a manual URL to those host suffixes.
    """
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ImageError("image URL must start with http:// or https://")
    if not allow_any and not _allowed(url):
        raise ImageError("refusing to fetch a URL outside Wikimedia")
    if allow_any and allowed_hosts:
        host = urllib.parse.urlparse(url).hostname or ""
        if not _host_allowed(host, allowed_hosts):
            raise ImageError("image URL host is not in image_hosts")

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            content_type = response.headers.get("Content-Type", "")
            data = response.read(MAX_BYTES + 1)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ImageError(f"download failed: {exc}") from exc

    if len(data) > MAX_BYTES:
        raise ImageError("image is too large")
    if not content_type.startswith("image/"):
        raise ImageError(f"not an image ({content_type or 'unknown type'})")

    for signature, extension in MAGIC:
        if data.startswith(signature):
            return data, extension
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "webp"
    raise ImageError("unsupported image format")
