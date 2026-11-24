"""Bounded HTTP(S) GETs with direct, per-hop address validation and pinning."""

from __future__ import annotations

from dataclasses import dataclass
from email.message import Message
import http.client
import ipaddress
import socket
import ssl
from urllib.parse import SplitResult, urljoin, urlsplit

from lavender.constants import ROUTER_FETCH_BYTES as BODY_LIMIT

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network
MAX_REDIRECTS = 5
_REDIRECTS = {301, 302, 303, 307, 308}
# Limit native IPv6 to global unicast, excluding transition and documentation
# ranges even on Python versions whose is_global still includes them.
_GLOBAL_V6 = ipaddress.IPv6Network("2000::/3")
_SPECIAL_V6 = tuple(map(ipaddress.IPv6Network, ("2001::/32", "2002::/16", "3fff::/20")))


@dataclass(frozen=True)
class FetchResult:
    url: str
    headers: Message
    body: bytes
    truncated: bool
    not_modified: bool = False
    status: int = 200


def parse_url(url: str) -> SplitResult:
    if not isinstance(url, str) or not url:
        raise ValueError("url must be a non-empty string")
    if any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise ValueError("url must not contain spaces or control characters")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("url must use http or https")
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or any(char in parsed.hostname for char in "%\\")):
        raise ValueError("url must name a host without credentials or a scope identifier")
    if parsed.port == 0:
        raise ValueError("url must name a valid port")
    return parsed


def resolve_addresses(host: str, port: int) -> list[Address]:
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    return [ipaddress.ip_address(info[4][0]) for info in infos]


def _unmapped(address: Address) -> Address:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _allowed(address: Address, extra_networks: list[Network] | tuple[Network, ...]) -> bool:
    if getattr(address, "scope_id", None) is not None:
        return False
    address = _unmapped(address)
    public = (address.is_global and not address.is_multicast and not address.is_reserved
              and not address.is_unspecified and not address.is_loopback and not address.is_link_local)
    if isinstance(address, ipaddress.IPv6Address):
        public = public and address in _GLOBAL_V6 and not any(address in net for net in _SPECIAL_V6)
    return public or any(address in net for net in extra_networks)


def _origin(parsed: SplitResult) -> tuple[str, int]:
    host = parsed.hostname.encode("idna").decode("ascii")
    return host, parsed.port or (443 if parsed.scheme == "https" else 80)


def _validated_addresses(host: str, port: int, extra_networks) -> list[Address]:
    addresses = list(dict.fromkeys(resolve_addresses(host, port)))
    if not addresses:
        raise ValueError("host has no resolved addresses")
    if any(not _allowed(address, extra_networks) for address in addresses):
        raise ValueError("refusing to fetch a private or local address")
    return addresses


def _connect(addresses: list[Address], port: int, timeout: float) -> socket.socket:
    # Do not pass the hostname to any dialing API after validation. Verify the
    # connected peer before even a TLS handshake or HTTP request is sent.
    last_error = OSError("no validated address could be reached")
    for address in addresses:
        ipv6 = address.version == 6
        try:
            sock = socket.socket(socket.AF_INET6 if ipv6 else socket.AF_INET, socket.SOCK_STREAM)
        except OSError as exc:
            last_error = exc
            continue
        try:
            sock.settimeout(timeout)
            endpoint = (str(address), port, 0, 0) if ipv6 else (str(address), port)
            sock.connect(endpoint)
            peer = sock.getpeername()
            if ipaddress.ip_address(peer[0]) != address or peer[1] != port or (ipv6 and peer[3]):
                raise ValueError("connection peer does not match the validated address")
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
        except BaseException:
            sock.close()
            raise
    raise last_error


class _Response(http.client.HTTPResponse):
    def _read_and_discard_trailer(self):
        # http.client otherwise accepts EOF in lieu of the final delimiter.
        for _ in range(100):
            line = self.fp.readline(65537)
            if line == b"\r\n":
                return
            if len(line) > 65536 or not line.endswith(b"\r\n"):
                break
        raise http.client.IncompleteRead(b"")


def _read_body(response: http.client.HTTPResponse, max_bytes: int, truncate: bool) -> tuple[bytes, bool]:
    transfer = response.headers.get_all("Transfer-Encoding", [])
    lengths = response.headers.get_all("Content-Length", [])
    if transfer and (len(transfer) != 1 or not response.chunked or lengths):
        raise ValueError("unsupported or ambiguous response framing")
    length = lengths[0].strip(" \t") if lengths else ""
    if lengths and (len(lengths) != 1 or not length.isascii() or not length.isdigit()
                    or response.length is None):
        raise ValueError("invalid response Content-Length")
    expected = response.length
    if not truncate and expected is not None and expected > max_bytes:
        raise ValueError(f"response exceeds the {max_bytes} byte limit")
    try:
        body = response.read(max_bytes + 1)
    except http.client.IncompleteRead:
        raise ValueError("incomplete HTTP response body") from None
    if len(body) > max_bytes:
        if truncate:
            return body[:max_bytes], True
        raise ValueError(f"response exceeds the {max_bytes} byte limit")
    if expected is not None and len(body) != expected:
        raise ValueError("incomplete HTTP response body")
    return body, False


def _get(url: str, timeout: float, max_bytes: int, truncate: bool, extra_networks,
         headers: dict[str, str] | None, *, allow_not_modified: bool = False,
         return_statuses: frozenset[int] = frozenset(), form: bytes | None = None,
         read_error_statuses: frozenset[int] = frozenset()) -> FetchResult | str:
    parsed = parse_url(url)
    host, port = _origin(parsed)
    addresses = _validated_addresses(host, port, extra_networks)
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    if parsed.scheme == "https":
        conn.default_port = 443  # Keep the origin Host header, independent of the pinned peer.
    conn.auto_open = False
    conn.response_class = _Response
    sock = _connect(addresses, port, timeout)
    conn.sock = sock
    try:
        if parsed.scheme == "https":
            conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        conn.request("GET" if form is None else "POST", target, body=form,
                     headers={"User-Agent": "Lavender/0.1", "Connection": "close", **(headers or {})})
        with conn.getresponse() as response:
            if response.status == 304 and allow_not_modified:
                return FetchResult(url, response.headers, b"", False, not_modified=True, status=304)
            returned_error = response.status in return_statuses
            if returned_error and response.status not in read_error_statuses:
                return FetchResult(url, response.headers, b"", False, status=response.status)
            if response.status in _REDIRECTS:
                locations = response.headers.get_all("Location", [])
                if len(locations) != 1 or not locations[0] or any(
                        ord(char) <= 32 or ord(char) == 127 for char in locations[0]):
                    raise ValueError("redirect requires one valid Location")
                return urljoin(url, locations[0])
            if not returned_error and not 200 <= response.status < 300:
                raise OSError(f"HTTP {response.status}")
            if not truncate and (response.status == 206 or "Content-Range" in response.headers):
                raise ValueError("partial HTTP response is not allowed")
            unsupported = not truncate and any(value.lower().strip() != "identity" for value in
                                               response.headers.get_all("Content-Encoding", []))
            if unsupported:
                if returned_error:
                    return FetchResult(url, response.headers, b"", True, status=response.status)
                raise ValueError("unsupported response content encoding")
            if returned_error:
                # Preserve status and Retry-After even if the optional error body is too large or malformed.
                try:
                    body, truncated = _read_body(response, max_bytes, truncate)
                except (OSError, ValueError, http.client.HTTPException):
                    body, truncated = b"", True
            else:
                body, truncated = _read_body(response, max_bytes, truncate)
            return FetchResult(url, response.headers, body, truncated, status=response.status)
    finally:
        conn.close()


def fetch_bytes(url: str, *, timeout: float, max_bytes: int = BODY_LIMIT, truncate: bool = False,
                extra_networks: list[Network] | tuple[Network, ...] = (),
                conditional: tuple[str, dict[str, str]] | None = None) -> FetchResult:
    """Public-only by default. No ambient HTTP proxy, URI auth or automatic redirects.

    Conditional validators apply only to the exact URL that supplied them.
    """
    for _ in range(MAX_REDIRECTS + 1):
        headers = conditional[1] if conditional and conditional[0] == url else None
        result = _get(url, timeout, max_bytes, truncate, extra_networks, headers, allow_not_modified=bool(headers))
        if isinstance(result, FetchResult):
            return result
        url = result
    raise ValueError("too many redirects")


def fetch_authenticated(url: str, *, timeout: float, max_bytes: int, headers: dict[str, str],
                        return_statuses: frozenset[int], form: bytes | None = None,
                        read_error_statuses: frozenset[int] = frozenset()) -> FetchResult:
    """Direct HTTPS GET (or a connector's explicit form POST), without redirects or proxies."""
    if parse_url(url).scheme != "https":
        raise ValueError("authenticated fetch requires HTTPS")
    result = _get(url, timeout, max_bytes, False, (), headers,
                  allow_not_modified="If-Modified-Since" in headers, return_statuses=return_statuses,
                  form=form, read_error_statuses=read_error_statuses)
    if isinstance(result, str):
        raise ValueError("authenticated fetch does not follow redirects")
    return result
