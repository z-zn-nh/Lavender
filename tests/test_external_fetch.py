"""Offline coverage of the shared outbound fetch boundary."""

from collections import deque
from io import BytesIO
import socket
from types import SimpleNamespace

import pytest

from lavender import external_fetch as wire

PUBLIC = "93.184.216.34"
PUBLIC_V6 = "2606:4700::1111"


def response(body=b"", *, status=200, headers=(), framed=True):
    fields = [("Connection", "close"), *headers]
    if framed:
        fields.append(("Content-Length", str(len(body))))
    head = f"HTTP/1.1 {status} test\r\n" + "".join(f"{key}: {value}\r\n" for key, value in fields)
    return head.encode("ascii") + b"\r\n" + body


@pytest.fixture
def fake_http(monkeypatch):
    calls = SimpleNamespace(answers={}, responses=deque(), resolved=[], connected=[], sent=[],
                            tls=[], closed=[], peer=None)

    def getaddrinfo(host, port, **kwargs):
        calls.resolved.append((host, port))
        return [(None, None, None, None, (address, port)) for address in calls.answers[host]]

    class FakeSocket:
        def __init__(self, family, kind):
            self.family = family

        def settimeout(self, timeout):
            self.timeout = timeout

        def connect(self, endpoint):
            self.endpoint = endpoint
            calls.connected.append((self.family, endpoint, self.timeout))

        def getpeername(self):
            return calls.peer or self.endpoint

        def sendall(self, data):
            calls.sent.append(data)

        def makefile(self, mode):
            return BytesIO(calls.responses.popleft())

        def close(self):
            calls.closed.append(self.endpoint)

    def wrap_socket(sock, *, server_hostname):
        calls.tls.append((sock.endpoint, server_hostname))
        return sock

    # Patch only this module: the asyncio and TestClient sockets stay untouched.
    monkeypatch.setattr(wire, "socket", SimpleNamespace(
        getaddrinfo=getaddrinfo, socket=FakeSocket, SOCK_STREAM=socket.SOCK_STREAM,
        IPPROTO_TCP=socket.IPPROTO_TCP, AF_INET=socket.AF_INET, AF_INET6=socket.AF_INET6,
    ))
    monkeypatch.setattr(wire, "ssl", SimpleNamespace(create_default_context=lambda: SimpleNamespace(
        wrap_socket=wrap_socket)))
    return calls


@pytest.mark.parametrize("answers", [[], ["127.0.0.1"], ["100.64.0.1"], ["224.0.0.1"],
                                     ["::ffff:10.0.0.1"], ["ff02::1"], ["64:ff9b::a00:1"],
                                     [PUBLIC, "fd00::1"], ["198.18.0.45"]])
def test_initial_dns_answers_are_all_checked_before_connect(fake_http, answers):
    fake_http.answers["feed.test"] = answers
    with pytest.raises(ValueError, match="private or local|no resolved addresses"):
        wire.fetch_bytes("https://feed.test/", timeout=3)
    assert fake_http.resolved == [("feed.test", 443)]
    assert not (fake_http.connected or fake_http.tls or fake_http.sent)


def test_connect_pins_each_hop_and_preserves_host_and_tls_name(fake_http, monkeypatch):
    fake_http.answers.update({"feed.test": [PUBLIC], "cdn.test": [PUBLIC_V6]})
    fake_http.responses.extend([
        response(status=302, headers=[("Location", "https://cdn.test:8443/new?q=1#ignored")]),
        response(b"data"),
    ])
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")
    result = wire.fetch_bytes("https://feed.test/start", timeout=3)
    assert result.body == b"data" and result.url == "https://cdn.test:8443/new?q=1#ignored"
    assert fake_http.resolved == [("feed.test", 443), ("cdn.test", 8443)]
    assert fake_http.connected == [(socket.AF_INET, (PUBLIC, 443), 3),
                                   (socket.AF_INET6, (PUBLIC_V6, 8443, 0, 0), 3)]
    assert fake_http.tls == [((PUBLIC, 443), "feed.test"), ((PUBLIC_V6, 8443, 0, 0), "cdn.test")]
    assert b"Host: feed.test\r\n" in fake_http.sent[0]
    assert fake_http.sent[1].startswith(b"GET /new?q=1 HTTP/1.1\r\nHost: cdn.test:8443\r\n")
    assert fake_http.closed == [endpoint for _, endpoint, _ in fake_http.connected]


@pytest.mark.parametrize("peer", [("127.0.0.1", 443), ("8.8.8.8", 443), (PUBLIC, 80)])
def test_unvalidated_peer_is_closed_before_tls_or_request(fake_http, peer):
    fake_http.answers["feed.test"] = [PUBLIC]
    fake_http.peer = peer
    with pytest.raises(ValueError, match="peer does not match"):
        wire.fetch_bytes("https://feed.test/", timeout=3)
    assert not (fake_http.tls or fake_http.sent)
    assert fake_http.closed == [(PUBLIC, 443)]


def test_relative_redirect_resolves_again_and_blocks_changed_answer(fake_http, monkeypatch):
    answers = iter([[wire.ipaddress.ip_address(PUBLIC)], [wire.ipaddress.ip_address("10.0.0.1")]])
    monkeypatch.setattr(wire, "resolve_addresses", lambda host, port: next(answers))
    fake_http.responses.append(response(status=307, headers=[("Location", "../next")]))
    with pytest.raises(ValueError, match="private or local"):
        wire.fetch_bytes("http://feed.test/a/start", timeout=3)
    assert len(fake_http.connected) == len(fake_http.sent) == 1


@pytest.mark.parametrize("headers", [[], [("Location", "file:///unused")],
                                     [("Location", "/x"), ("Location", "/y")],
                                     [("Location", "http://@feed.test/next")]])
def test_invalid_redirect_is_never_dialed(fake_http, headers):
    fake_http.responses.append(response(status=302, headers=headers))
    with pytest.raises(ValueError):
        wire.fetch_bytes(f"http://{PUBLIC}/", timeout=3)
    assert len(fake_http.connected) == len(fake_http.sent) == 1


def test_conditional_headers_do_not_follow_redirect_target(fake_http):
    fake_http.answers.update({"feed.test": [PUBLIC], "cdn.test": [PUBLIC_V6]})
    fake_http.responses.extend([
        response(status=302, headers=[("Location", "https://cdn.test/new")]),
        response(b"feed"),
    ])
    result = wire.fetch_bytes("https://feed.test/start", timeout=1,
                              conditional=("https://feed.test/start", {"If-None-Match": '"v1"'}))
    assert result.body == b"feed"
    assert b'If-None-Match: "v1"' in fake_http.sent[0]
    assert b"If-None-Match" not in fake_http.sent[1]


def test_redirect_limit(fake_http):
    redirect = response(status=308, headers=[("Location", "/again")])
    fake_http.responses.extend([redirect] * (wire.MAX_REDIRECTS + 1))
    with pytest.raises(ValueError, match="too many redirects"):
        wire.fetch_bytes(f"http://{PUBLIC}/", timeout=3)
    assert len(fake_http.sent) == wire.MAX_REDIRECTS + 1
