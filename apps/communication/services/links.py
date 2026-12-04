"""Link previews for chat messages (C1): the title, description and site name of the first
link in a message, fetched in the background (tasks.fetch_link_preview). No pictures are
fetched or shown.

The server fetches a page someone typed, so it must not be tricked into reaching inside the
network it runs in (server-side request forgery):

- http and https only, on ports 80 and 443, no user name or password in the address;
- every address the name resolves to must be public (no private, loopback, link-local,
  reserved or multicast addresses, IPv4 or IPv6), and the connection goes to the address
  that was checked (not a second lookup);
- redirects are followed by hand, at most three, each checked the same way;
- short timeouts, at most 512 KB read, HTML only.
"""

import html
import ipaddress
import logging
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

logger = logging.getLogger(__name__)

TIMEOUT = 4.0  # seconds, to connect and for each read
MAX_BYTES = 512 * 1024
MAX_REDIRECTS = 3
USER_AGENT = "KenteEduLinkPreview/1.0 (+https://kenteedu.com)"


class Refused(Exception):
    """The address isn't one we fetch."""


def check_url(url: str) -> tuple[str, str, int, str]:
    """(scheme, host, port, path?query) for an address we may fetch, or Refused."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise Refused("scheme")
    if parts.username or parts.password:
        raise Refused("credentials")
    host = parts.hostname
    if not host:
        raise Refused("host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (80, 443):
        raise Refused("port")
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return parts.scheme, host, port, path


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def resolve(host: str, port: int) -> str:
    """One checked public address for the name (all of them must be public)."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise Refused("dns") from error
    addresses = [item[4][0] for item in found]
    if not addresses or not all(is_public(a) for a in addresses):
        raise Refused("private address")
    return addresses[0]


def _get(url: str):
    """One request to a checked address, without following redirects."""
    import certifi
    import urllib3

    scheme, host, port, path = check_url(url)
    address = resolve(host, port)
    timeout = urllib3.Timeout(connect=TIMEOUT, read=TIMEOUT)
    if scheme == "https":
        pool = urllib3.HTTPSConnectionPool(
            address,
            port,
            server_hostname=host,
            assert_hostname=host,
            cert_reqs="CERT_REQUIRED",
            ca_certs=certifi.where(),
            timeout=timeout,
            retries=False,
            maxsize=1,
        )
    else:
        pool = urllib3.HTTPConnectionPool(address, port, timeout=timeout, retries=False, maxsize=1)
    headers = {
        "Host": host if port in (80, 443) else f"{host}:{port}",
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en",
    }
    return pool.urlopen(
        "GET", path, headers=headers, redirect=False, preload_content=False, retries=False
    )


def fetch(url: str) -> dict | None:
    """{"url", "title", "description", "site"} or None (not a page, refused, no title)."""
    current = url
    try:
        for _ in range(MAX_REDIRECTS + 1):
            response = _get(current)
            try:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    if not location:
                        return None
                    current = urljoin(current, location)
                    continue
                if response.status != 200:
                    return None
                kind = response.headers.get("Content-Type", "").lower()
                if "html" not in kind:
                    return None
                data = b""
                for chunk in response.stream(16 * 1024, decode_content=True):
                    data += chunk
                    if len(data) >= MAX_BYTES:
                        break
            finally:
                response.release_conn()
            found = parse(data[:MAX_BYTES].decode(_charset(kind), errors="replace"), current)
            if found is not None:
                found["url"] = url  # the link as written opens; the site is where it led
            return found
        return None
    except Refused:
        return None
    except Exception:  # the page is slow, broken or gone: no preview
        logger.info("No link preview for %s", url, exc_info=True)
        return None


def _charset(content_type: str) -> str:
    for part in content_type.split(";"):
        name, _, value = part.strip().partition("=")
        if name == "charset" and value:
            try:
                "".encode(value.strip('"'))
                return value.strip('"')
            except LookupError:
                return "utf-8"
    return "utf-8"


class _Meta(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self._in_title = False
        self.done = False

    def handle_starttag(self, tag, attrs):
        values = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (values.get("property") or values.get("name") or "").lower()
            if key and "content" in values and key not in self.meta:
                self.meta[key] = values["content"]
        elif tag == "body":
            self.done = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "head":
            self.done = True

    def handle_data(self, data):
        if self._in_title and len(self.title) < 300:
            self.title += data


def _clean(text: str, length: int) -> str:
    text = " ".join(html.unescape(text or "").split())
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def parse(page: str, url: str) -> dict | None:
    parser = _Meta()
    try:
        parser.feed(page)
    except Exception:  # broken HTML: whatever was read so far
        logger.debug("Couldn't parse all of %s", url)
    meta = parser.meta
    title = _clean(meta.get("og:title") or meta.get("twitter:title") or parser.title, 150)
    if not title:
        return None
    description = _clean(
        meta.get("og:description")
        or meta.get("twitter:description")
        or meta.get("description", ""),
        240,
    )
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    site = _clean(meta.get("og:site_name", "") or host, 60)
    return {"url": url, "title": title, "description": description, "site": site}
