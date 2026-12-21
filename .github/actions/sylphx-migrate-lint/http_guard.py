"""Fail-closed URL validation and SSRF-hardened HTTP fetch helpers."""

from __future__ import annotations

import errno
import functools
import http.client
import ipaddress
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

GITHUB_RELEASE_ALLOWED_REDIRECT_HOSTS: tuple[str, ...] = (
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)
LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
CGNAT_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")
BENCHMARK_NETWORK = ipaddress.IPv4Network("198.18.0.0/15")
INTERNAL_HOST_SUFFIXES: tuple[str, ...] = (
    ".svc",
    ".cluster.local",
    ".internal",
    ".local",
    ".localhost",
    ".home.arpa",
)
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024


def _sanitize_url(url: str) -> str:
    s = urllib.parse.urlsplit(url)
    host = s.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{s.port}" if s.port is not None else host
    return urllib.parse.urlunsplit((s.scheme, netloc, s.path, "", ""))


def _is_non_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_non_public_ip(ip.ipv4_mapped)
        if ip.is_site_local or ip.sixtofour is not None or ip.teredo is not None:
            return True
    elif ip in CGNAT_NETWORK or ip in BENCHMARK_NETWORK:
        return True
    return (
        not ip.is_global
        or ip.is_private
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_loopback
    )


def _is_internal_hostname(host_norm: str) -> bool:
    return "." not in host_norm or any(
        host_norm == suffix.lstrip(".") or host_norm.endswith(suffix)
        for suffix in INTERNAL_HOST_SUFFIXES
    )


def _validate_resolved_ip(
    ip_str: str,
    *,
    allow_loopback: bool,
    require_loopback_only: bool = False,
) -> None:
    if not ip_str or "%" in ip_str:
        raise ValueError(f"resolved IP refused scoped or empty address {ip_str!r}.")
    parsed_ip = ipaddress.ip_address(ip_str)
    if isinstance(parsed_ip, ipaddress.IPv6Address) and parsed_ip.ipv4_mapped is not None:
        parsed_ip = parsed_ip.ipv4_mapped
    if parsed_ip.is_loopback:
        if not allow_loopback:
            raise ValueError(f"resolved IP refused loopback address {ip_str!r}.")
        return
    if require_loopback_only:
        raise ValueError(f"resolved IP refused non-loopback HTTP address {ip_str!r}.")
    if _is_non_public_ip(parsed_ip):
        raise ValueError(f"resolved IP refused non-public address {ip_str!r}.")


def _create_validated_connection(
    address: tuple[str, int],
    timeout: float | None = socket._GLOBAL_DEFAULT_TIMEOUT,
    source_address: tuple[str, int] | None = None,
    *,
    allow_loopback: bool,
    require_loopback_only: bool = False,
) -> socket.socket:
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"getaddrinfo returned an empty list for {host!r}")
    for _, _, _, _, sockaddr in infos:
        _validate_resolved_ip(
            str(sockaddr[0]),
            allow_loopback=allow_loopback,
            require_loopback_only=require_loopback_only,
        )
    last_err: OSError | None = None
    for af, socktype, proto, _, sockaddr in infos:
        sock: socket.socket | None = None
        try:
            sock = socket.socket(af, socktype, proto)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                sock.close()
    assert last_err is not None
    raise last_err


class _SafeHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, require_loopback_only: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        self._require_loopback_only = require_loopback_only

    def connect(self):
        raw_sock = _create_validated_connection(
            (self.host, self.port),
            self.timeout,
            self.source_address,
            allow_loopback=True,
            require_loopback_only=self._require_loopback_only,
        )
        try:
            try:
                raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError as exc:
                if exc.errno != errno.ENOPROTOOPT:
                    raise
            self.sock = raw_sock
        except BaseException:
            raw_sock.close()
            raise


class _SafeHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, allow_loopback: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self._allow_loopback = allow_loopback

    def connect(self):
        raw_sock = _create_validated_connection(
            (self.host, self.port),
            self.timeout,
            self.source_address,
            allow_loopback=self._allow_loopback,
            require_loopback_only=False,
        )
        try:
            try:
                raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError as exc:
                if exc.errno != errno.ENOPROTOOPT:
                    raise
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)
        except BaseException:
            raw_sock.close()
            raise


class _SafeHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, *, allow_loopback: bool = False):
        super().__init__()
        self._allow_loopback = allow_loopback

    def http_open(self, req):
        if not self._allow_loopback:
            raise ValueError("HTTP connections are refused when loopback is disabled.")
        return self.do_open(_SafeHTTPConnection, req, require_loopback_only=True)


class _SafeHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, *, allow_loopback: bool = False, context=None):
        super().__init__(context=context)
        self._allow_loopback = allow_loopback

    def https_open(self, req):
        return self.do_open(
            _SafeHTTPSConnection,
            req,
            context=self._context,
            allow_loopback=self._allow_loopback,
        )


def _validate_url(
    url: str,
    *,
    label: str,
    allow_loopback: bool,
    forbid_query: bool = False,
    allowed_remote_hosts: tuple[str, ...] | None = None,
    required_remote_path: str | None = None,
) -> tuple[str, bool]:
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in url):
        raise ValueError(f"{label} must not contain control characters.")
    raw = url.strip()
    if "#" in raw or (forbid_query and "?" in raw):
        raise ValueError(f"{label} must not contain query or fragment components.")
    s = urllib.parse.urlsplit(raw)
    port = s.port
    if s.username is not None or s.password is not None:
        raise ValueError(f"{label} must not contain credentials/userinfo.")
    if s.fragment or (forbid_query and s.query):
        raise ValueError(f"{label} must not contain query or fragment components.")
    if not s.hostname:
        raise ValueError(f"{label} is missing a hostname.")
    host = s.hostname.lower()
    if not host.isascii() or "%" in host or any(c.isspace() for c in host):
        raise ValueError(f"{label} refused invalid or non-ASCII host {host!r}.")
    host_norm = host.rstrip(".")
    if not host_norm:
        raise ValueError(f"{label} is missing a hostname.")
    parsed_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        parsed_ip = ipaddress.ip_address(host_norm)
    except ValueError:
        try:
            socket.inet_aton(host_norm)
        except OSError:
            parsed_ip = None
        else:
            raise ValueError(f"{label} refused non-canonical IP literal {host!r}.") from None
    if isinstance(parsed_ip, ipaddress.IPv6Address) and parsed_ip.ipv4_mapped is not None:
        parsed_ip = parsed_ip.ipv4_mapped
    is_loopback = host_norm in LOOPBACK_HOSTS or (parsed_ip is not None and parsed_ip.is_loopback)
    if is_loopback:
        if not allow_loopback or s.scheme not in ("http", "https"):
            raise ValueError(f"{label} refused loopback URL ({s.scheme!r}) for {host!r}.")
        return raw.rstrip("/") if forbid_query else raw, True
    if parsed_ip is not None:
        if host != host_norm or _is_non_public_ip(parsed_ip):
            raise ValueError(f"{label} refused non-public IP host {host!r}.")
    elif _is_internal_hostname(host_norm):
        raise ValueError(f"{label} refused internal hostname {host!r}.")
    if s.scheme != "https":
        raise ValueError(f"{label} must use https for non-loopback hosts, got {s.scheme!r}.")
    if allowed_remote_hosts is not None:
        if host != host_norm or host not in allowed_remote_hosts:
            raise ValueError(
                f"{label} host {host!r} is not allowlisted (expected {', '.join(allowed_remote_hosts)})."
            )
        if port not in (None, 443):
            raise ValueError(f"{label} port {port!r} is not allowed on {host!r}.")
    if required_remote_path is not None and s.path.rstrip("/") != required_remote_path:
        raise ValueError(f"{label} path {s.path!r} must match {required_remote_path!r}.")
    return raw.rstrip("/") if forbid_query else raw, False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(
        self,
        *,
        allow_loopback: bool = False,
        allowed_remote_hosts: tuple[str, ...] | None = None,
    ):
        super().__init__()
        self._allow_loopback = allow_loopback
        self._allowed_remote_hosts = allowed_remote_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            if any(ord(c) < 0x20 or ord(c) == 0x7F for c in newurl):
                raise ValueError("redirect URL must not contain control characters.")
            target = urllib.parse.urljoin(req.full_url, newurl)
            validated, _ = _validate_url(
                target,
                label="redirect URL",
                allow_loopback=self._allow_loopback,
                allowed_remote_hosts=self._allowed_remote_hosts,
            )
            return super().redirect_request(req, fp, code, msg, headers, validated)
        except BaseException:
            if fp is not None:
                fp.close()
            raise


def _build_safe_opener(
    *,
    allow_loopback: bool,
    allowed_remote_hosts: tuple[str, ...] | None = None,
) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _SafeHTTPHandler(allow_loopback=allow_loopback),
        _SafeHTTPSHandler(allow_loopback=allow_loopback),
        _SafeRedirectHandler(
            allow_loopback=allow_loopback,
            allowed_remote_hosts=allowed_remote_hosts,
        ),
    )


_HTTP_OPENERS: dict[bool, urllib.request.OpenerDirector] = {
    False: _build_safe_opener(allow_loopback=False),
    True: _build_safe_opener(allow_loopback=True),
}


@functools.lru_cache(maxsize=16)
def _get_scoped_http_opener(
    allow_loopback: bool,
    allowed_remote_hosts: tuple[str, ...],
) -> urllib.request.OpenerDirector:
    return _build_safe_opener(
        allow_loopback=allow_loopback,
        allowed_remote_hosts=allowed_remote_hosts,
    )


def _get_http_opener(
    *,
    allow_loopback: bool,
    allowed_remote_hosts: tuple[str, ...] | None = None,
) -> urllib.request.OpenerDirector:
    if allowed_remote_hosts is None:
        return _HTTP_OPENERS[allow_loopback]
    return _get_scoped_http_opener(allow_loopback, tuple(allowed_remote_hosts))


def _http_get_bytes(
    url: str,
    *,
    allow_loopback: bool,
    allowed_remote_hosts: tuple[str, ...] | None = None,
    timeout: float = 60.0,
    attempts: int = 3,
) -> bytes:
    validated, _ = _validate_url(
        url,
        label="fetch URL",
        allow_loopback=allow_loopback,
        allowed_remote_hosts=allowed_remote_hosts,
    )
    safe_url = _sanitize_url(validated)
    opener = _get_http_opener(
        allow_loopback=allow_loopback,
        allowed_remote_hosts=allowed_remote_hosts,
    )
    last_err: Exception | None = None
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(validated, headers={"User-Agent": "sylphx-migrate-lint/1.0"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = resp.read(MAX_ARTIFACT_BYTES + 1)
            if len(data) > MAX_ARTIFACT_BYTES:
                raise RuntimeError(f"Artifact from {safe_url} exceeded {MAX_ARTIFACT_BYTES} byte limit.")
            return data
        except ValueError:
            raise
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last_err = exc
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
                if 400 <= exc.code < 500 and exc.code != 429:
                    break
            if attempt < attempts:
                time.sleep(attempt * 2)
    raise RuntimeError(f"Failed to fetch {safe_url}: {last_err}")
