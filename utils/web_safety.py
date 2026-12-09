"""SSRF-safe, size-capped outbound HTTP fetching.

The URLs handled here can be attacker-influenced: web links surfaced by the LLM,
search results, or image URLs echoed back from untrusted content (a scraped page,
a database value, a third-party MCP reply). Every outbound request is therefore
treated as hostile:

* only ``http``/``https`` is allowed;
* the host is resolved and refused when any resolved address is private,
  loopback, link-local, multicast, reserved or unspecified (IPv4 and IPv6,
  including IPv4-mapped / 6to4 embeds); the check is repeated for every redirect
  hop, and redirects are followed manually and bounded;
* the response body is read in chunks and refused once it exceeds a byte cap, so
  a huge or endless response (or a gzip bomb) cannot exhaust memory. ``iter_bytes``
  yields DECODED bytes, so the cap applies after decompression.

Residual risk: this validates the address returned by the resolver, then lets
httpx resolve again to connect — a DNS-rebinding attacker controlling the
authoritative DNS could in principle return a public IP to the check and a
private IP to the connect. Pinning the checked IP into the connect would need
custom transport/TLS wiring; the resolve-and-check (plus per-hop re-check) here
is the practical, dependency-free mitigation.
"""

import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
_ALLOWED_SCHEMES = ("http", "https")


class URLNotAllowed(ValueError):
    """Raised when a URL is refused (bad scheme/host/address) or is too large."""


def _forbidden_ip(ip):
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    # ``::ffff:127.0.0.1`` and friends: an IPv6 literal wrapping a private IPv4.
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None and _forbidden_ip(mapped):
        return True
    # 6to4 (``2002::/16``) embeds an IPv4 address that may itself be private.
    sixtofour = getattr(ip, "sixtofour", None)
    if sixtofour is not None and _forbidden_ip(sixtofour):
        return True
    return False


def _normalize_host(host):
    host = str(host or "").strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host


def check_url(url):
    """Validate a URL's scheme and host; raise :class:`URLNotAllowed` to refuse.

    Returns the parsed split so callers can reuse the hostname/port. Refuses any
    host that resolves (partly) to a non-public address, so internal services
    (127.0.0.1, RFC1918, link-local cloud metadata at 169.254.169.254, ...) can
    never be reached by an attacker-supplied URL.
    """
    parsed = urlsplit(str(url or ""))
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise URLNotAllowed(f"URL scheme {parsed.scheme!r} is not allowed")
    host = _normalize_host(parsed.hostname)
    if not host:
        raise URLNotAllowed("URL has no host")
    port = parsed.port
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise URLNotAllowed(f"cannot resolve host {host!r}: {exc}") from exc
    if not infos:
        raise URLNotAllowed(f"host {host!r} did not resolve to any address")
    for info in infos:
        addr = str(info[4][0])
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise URLNotAllowed(f"unparsable address {addr!r}") from exc
        if _forbidden_ip(ip):
            raise URLNotAllowed(
                f"host {host!r} resolves to a restricted address {addr}"
            )
    return parsed


def fetch_bytes(client, url, *, headers=None, max_bytes=DEFAULT_MAX_BYTES,
                max_redirects=DEFAULT_MAX_REDIRECTS):
    """GET ``url`` with per-hop SSRF checks and a streamed body cap.

    ``client`` should be an ``httpx.Client``; redirects are handled HERE (with
    ``follow_redirects=False`` on the request) so every hop is re-validated
    before it is requested. Returns the response body as ``bytes``.

    Raises :class:`URLNotAllowed` when a hop is refused, a redirect chain is too
    long, or the body exceeds ``max_bytes``; httpx transport/status errors
    propagate unchanged for the caller to classify.
    """
    current = str(url or "")
    for _ in range(int(max_redirects) + 1):
        check_url(current)
        with client.stream("GET", current, headers=headers, follow_redirects=False) as resp:
            if resp.is_redirect:
                location = resp.headers.get("location")
                if not location:
                    raise URLNotAllowed("redirect response without a Location header")
                current = urljoin(current, location)
                continue
            resp.raise_for_status()
            body = bytearray()
            for chunk in resp.iter_bytes():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise URLNotAllowed(
                        f"response body exceeded the {max_bytes} byte limit"
                    )
            return bytes(body)
    raise URLNotAllowed(f"redirected too many times (limit {max_redirects})")
