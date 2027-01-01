"""
Defensive Network, XML, Gzip, and Archive Security Guards.

Centralizes stdlib-only hardening primitives across HTTP fetchers, sitemap parsers,
Crawlberg/Kreuzberg web snapshotters, and OOXML (`.xlsx`) dataset loaders:
  1. HTTP/HTTPS-only scheme enforcement + SSRF private/loopback IP & redirect blocking.
  2. Bounded streaming gzip decompression (`safe_gunzip`) against `.xml.gz` bombs.
  3. DTD/Entity declaration rejection (`safe_xml_fromstring`) against XML Billion-Laughs / XXE.
  4. Bounded streaming ZIP member reads (`safe_zip_read`) with path-traversal rejection.
"""

from __future__ import annotations

import gzip
import io
import ipaddress
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from posixpath import normpath

_ALLOWED_HTTP_SCHEMES = frozenset({"http", "https"})
_BLOCKED_HOST_SUFFIXES = (".local", ".localhost", ".internal")
_UNSAFE_XML_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class SecurityViolationError(ValueError):
    """Raised when an untrusted URL, redirect, XML document, or archive violates a security bound."""


def _is_non_public_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_http_url(
    url: str,
    *,
    allow_private_hosts: bool = False,
    resolve_dns: bool = False,
) -> str:
    """
    Validate that `url` uses `http://` or `https://`, carries no embedded userinfo credentials,
    and (unless `allow_private_hosts=True` for local LLM endpoints) does not target loopback,
    link-local/metadata (`169.254.0.0/16`), or RFC-1918/ULA private addresses.
    """
    if not url or not isinstance(url, str):
        raise SecurityViolationError("URL must be a non-empty string.")
    cleaned = url.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise SecurityViolationError("URL contains forbidden control characters.")

    parsed = urllib.parse.urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_HTTP_SCHEMES:
        raise SecurityViolationError(
            f"Disallowed URL scheme {scheme!r}; only 'http' and 'https' are permitted."
        )
    if parsed.username is not None or parsed.password is not None:
        raise SecurityViolationError("Embedded URL userinfo credentials are not permitted.")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SecurityViolationError("URL must include a non-empty hostname.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SecurityViolationError(f"Invalid URL port: {exc}") from exc

    if allow_private_hosts:
        return cleaned

    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise SecurityViolationError(f"Blocked local/internal hostname {host!r}.")

    # Literal IPv4 / IPv6 check
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_non_public_ip(literal_ip):
            raise SecurityViolationError(
                f"Blocked non-public IP address target {str(literal_ip)!r}."
            )
        return cleaned

    if resolve_dns:
        resolved_port = port or (443 if scheme == "https" else 80)
        try:
            addr_infos = socket.getaddrinfo(host, resolved_port, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise urllib.error.URLError(f"DNS resolution failed for {host!r}: {exc}") from exc

        if not addr_infos:
            raise urllib.error.URLError(f"DNS resolution returned no addresses for {host!r}.")

        for info in addr_infos:
            sockaddr = info[4]
            ip_str = sockaddr[0].split("%", 1)[0]
            ip_obj = ipaddress.ip_address(ip_str)
            if _is_non_public_ip(ip_obj):
                raise SecurityViolationError(
                    f"Blocked hostname {host!r} resolving to non-public IP {ip_str!r}."
                )

    return cleaned


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validates every HTTP 30x redirect target against scheme & SSRF host policy before following."""

    def __init__(self, *, allow_private_hosts: bool, resolve_dns: bool) -> None:
        super().__init__()
        self._allow_private_hosts = allow_private_hosts
        self._resolve_dns = resolve_dns

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_target = urllib.parse.urljoin(req.full_url, newurl)
        validate_http_url(
            abs_target,
            allow_private_hosts=self._allow_private_hosts,
            resolve_dns=self._resolve_dns,
        )
        return super().redirect_request(req, fp, code, msg, headers, abs_target)


def safe_urlopen(
    req: urllib.request.Request,
    *,
    timeout: float,
    ssl_context: ssl.SSLContext | None = None,
    allow_private_hosts: bool = False,
    resolve_dns: bool = True,
):
    """
    Execute an HTTP/HTTPS request via a restricted `OpenerDirector` that supports ONLY
    `HTTPHandler` and `HTTPSHandler` (never `FileHandler` or `FTPHandler`) and validates
    both the initial target and every redirect hop against SSRF rules.
    """
    validate_http_url(
        req.full_url,
        allow_private_hosts=allow_private_hosts,
        resolve_dns=resolve_dns and not allow_private_hosts,
    )
    ctx = ssl_context or ssl.create_default_context()
    redirect_handler = _SafeRedirectHandler(
        allow_private_hosts=allow_private_hosts,
        resolve_dns=resolve_dns and not allow_private_hosts,
    )
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(context=ctx),
        redirect_handler,
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener.open(req, timeout=timeout)


def safe_gunzip(raw_bytes: bytes, *, max_decompressed_bytes: int = 16_000_000) -> bytes:
    """
    Decompress gzip bytes with a hard ceiling (`max_decompressed_bytes`) so `.xml.gz`
    decompression bombs abort before exhausting memory.
    """
    if max_decompressed_bytes <= 0:
        raise ValueError("max_decompressed_bytes must be positive.")
    with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes)) as gz:
        out = gz.read(max_decompressed_bytes + 1)
    if len(out) > max_decompressed_bytes:
        raise SecurityViolationError(
            f"Decompressed gzip payload exceeds ceiling of {max_decompressed_bytes} bytes."
        )
    return out


def safe_xml_fromstring(
    xml_payload: str | bytes,
    *,
    max_bytes: int = 16_000_000,
) -> ET.Element:
    """
    Parse XML strictly without `<!DOCTYPE` or `<!ENTITY` declarations to neutralize
    XML entity-expansion ("Billion Laughs") and external DTD attacks.
    """
    if isinstance(xml_payload, bytes):
        if len(xml_payload) > max_bytes:
            raise ET.ParseError(f"XML payload exceeds maximum allowed size ({max_bytes} bytes).")
        text = xml_payload.decode("utf-8", errors="replace")
    else:
        encoded_len = len(xml_payload.encode("utf-8", errors="replace"))
        if encoded_len > max_bytes:
            raise ET.ParseError(f"XML payload exceeds maximum allowed size ({max_bytes} bytes).")
        text = xml_payload

    if _UNSAFE_XML_DECL_RE.search(text):
        raise ET.ParseError("Unsafe XML rejected: DOCTYPE and ENTITY declarations are forbidden.")

    return ET.fromstring(text)  # nosec B314 - DOCTYPE and ENTITY declarations rejected above


def normalize_ooxml_member_path(target: str, *, default_prefix: str = "xl/") -> str:
    """
    Normalize an OOXML relationship target path (e.g. `worksheets/sheet1.xml` or `/xl/worksheets/sheet1.xml`)
    and reject directory traversal (`..`) outside the archive root.
    """
    raw = (target or "").replace("\\", "/").strip()
    if not raw:
        raise SecurityViolationError("Empty OOXML relationship target path.")
    stripped = raw.lstrip("/")
    candidate = stripped if stripped.startswith(default_prefix) else f"{default_prefix}{stripped}"
    normalized = normpath(candidate)
    if normalized.startswith("../") or normalized == ".." or normalized.startswith("/"):
        raise SecurityViolationError(f"Unsafe OOXML archive path traversal rejected: {target!r}.")
    return normalized


def safe_zip_read(
    zf: zipfile.ZipFile,
    member_name: str,
    *,
    max_member_bytes: int = 32_000_000,
) -> bytes:
    """
    Read a single ZIP archive member with traversal validation and both header + streaming
    uncompressed-byte limits against zip bombs.
    """
    if max_member_bytes <= 0:
        raise ValueError("max_member_bytes must be positive.")
    raw_name = (member_name or "").replace("\\", "/").strip()
    if not raw_name or raw_name.startswith("/"):
        raise SecurityViolationError(f"Unsafe absolute or empty ZIP member path: {member_name!r}.")
    normalized = normpath(raw_name)
    if normalized.startswith("../") or normalized == ".." or normalized != raw_name:
        raise SecurityViolationError(f"Unsafe ZIP member path traversal rejected: {member_name!r}.")

    info = zf.getinfo(normalized)
    if info.file_size > max_member_bytes:
        raise SecurityViolationError(
            f"ZIP member {normalized!r} declared size ({info.file_size} B) exceeds cap ({max_member_bytes} B)."
        )
    with zf.open(info, "r") as fp:
        data = fp.read(max_member_bytes + 1)
    if len(data) > max_member_bytes:
        raise SecurityViolationError(
            f"ZIP member {normalized!r} actual uncompressed size exceeds cap ({max_member_bytes} B)."
        )
    return data
