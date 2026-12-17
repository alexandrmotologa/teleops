"""Security helpers: Telegram secret verification, anti-SSRF validation, and IP hashing."""

import hashlib
import hmac
import ipaddress
import socket
from urllib.parse import urlparse

from pydantic import BaseModel

PRIVATE_HOSTNAMES = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "metadata.google.internal"}


class RateLimitDecision(BaseModel):
    """Outcome of checking per-IP and global AI extraction rate limits."""

    allowed: bool
    reason: str | None = None
    ip_2m_count: int = 0
    ip_day_count: int = 0
    global_day_count: int = 0


def verify_telegram_secret(header_value: str | None, expected_secret: str | None) -> bool:
    """Verify X-Telegram-Bot-Api-Secret-Token using constant-time comparison."""
    if not expected_secret or not header_value:
        return False
    return hmac.compare_digest(header_value.encode("utf-8"), expected_secret.encode("utf-8"))


def hash_client_ip(raw_ip: str, salt: str) -> str:
    """Return a non-reversible salted SHA-256 prefix for rate-limit bucketing."""
    payload = f"{salt}:{raw_ip}".encode()
    return hashlib.sha256(payload).hexdigest()[:24]


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_outbound_webhook_url(raw_url: str, resolve_dns: bool = True) -> str:
    """Validate an optional outbound webhook URL against SSRF and local network access."""
    cleaned = raw_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme != "https":
        raise ValueError("Escalation webhook URL must use https.")
    if not parsed.hostname:
        raise ValueError("Escalation webhook URL must include a valid hostname.")

    host = parsed.hostname.lower().rstrip(".")
    if host in PRIVATE_HOSTNAMES or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("Escalation webhook hostname points to a restricted local domain.")

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_forbidden_ip(ip_literal):
            raise ValueError("Escalation webhook IP address is in a restricted range.")
        return cleaned

    if resolve_dns:
        port = parsed.port or 443
        try:
            addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"Escalation webhook hostname could not be resolved: {host}") from exc
        if not addr_infos:
            raise ValueError(f"Escalation webhook hostname returned no addresses: {host}")
        for info in addr_infos:
            sockaddr = info[4]
            resolved_ip = ipaddress.ip_address(sockaddr[0])
            if _is_forbidden_ip(resolved_ip):
                raise ValueError("Escalation webhook hostname resolves to a restricted IP range.")

    return cleaned
