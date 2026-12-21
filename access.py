"""Access control for the exporter's own HTTP endpoints (RECORD-1543).

Same design as the other exporters (lw3/extronsis/pjlink: Basic auth; gude/pjlink:
allowlists), configured from the environment because this exporter has no config file.
All three are optional and default to off (open, with a startup warning):

``PEARL_AUTH_USERNAME`` / ``PEARL_AUTH_PASSWORD``
    HTTP Basic auth for ``/``, ``/probe`` and ``/metrics``. Both or neither.

``PEARL_ALLOWED_CLIENTS``
    Comma-separated IPs/CIDRs that may call ``/``, ``/probe`` and ``/metrics``. Checked
    against the TCP peer address; ``X-Forwarded-For`` is deliberately not trusted.

``PEARL_ALLOWED_HOSTS`` / ``PEARL_ALLOWED_PORTS``
    Comma-separated regexes the ``target`` hostname must ``fullmatch`` (literal string,
    no DNS), and the ports it may use (default ``80,443``). Checked before the OpenBao
    lookup, so the stored device password is never looked up for, or sent to, an
    arbitrary host. Patterns cannot contain commas.

``/healthz`` is never restricted.
"""

from __future__ import annotations

import base64
import hmac
import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_PORTS = {"http": 80, "https": 443}


@dataclass(frozen=True)
class AccessConfig:
    auth_header: bytes | None = None  # expected "Basic base64(user:pass)", None = off
    allowed_clients: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    allowed_hosts: tuple[re.Pattern[str], ...] = ()
    allowed_ports: tuple[int, ...] = (80, 443)


@dataclass(frozen=True)
class Target:
    url: str  # canonical scheme://host[:port], what the prober connects to
    hostname: str  # lower-cased, also the OpenBao key
    port: int  # explicit or the scheme's default


def _split(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def load(env: Mapping[str, str] = os.environ) -> AccessConfig:
    """Parse the PEARL_* access settings; raises ValueError on a bad value."""
    user = env.get("PEARL_AUTH_USERNAME") or None
    password = env.get("PEARL_AUTH_PASSWORD") or None
    if bool(user) != bool(password):
        raise ValueError("PEARL_AUTH_USERNAME and PEARL_AUTH_PASSWORD must be set together")
    auth_header = (
        b"Basic " + base64.b64encode(f"{user}:{password}".encode()) if user else None
    )

    clients = []
    for entry in _split(env.get("PEARL_ALLOWED_CLIENTS")):
        try:
            clients.append(ipaddress.ip_network(entry, strict=False))
        except ValueError as exc:
            raise ValueError(f"Invalid PEARL_ALLOWED_CLIENTS entry {entry!r}: {exc}") from exc

    hosts = []
    for pattern in _split(env.get("PEARL_ALLOWED_HOSTS")):
        try:
            hosts.append(re.compile(pattern))
        except re.error as exc:
            raise ValueError(f"Invalid PEARL_ALLOWED_HOSTS regex {pattern!r}: {exc}") from exc

    raw_ports = _split(env.get("PEARL_ALLOWED_PORTS"))
    try:
        ports = tuple(int(p) for p in raw_ports) if raw_ports else AccessConfig.allowed_ports
    except ValueError as exc:
        raise ValueError(f"Invalid PEARL_ALLOWED_PORTS: {exc}") from exc

    return AccessConfig(auth_header, tuple(clients), tuple(hosts), ports)


def client_allowed(cfg: AccessConfig, client_ip: str) -> bool:
    """True if the peer address is in allowed_clients (always True when it is empty)."""
    if not cfg.allowed_clients:
        return True
    try:
        addr = ipaddress.ip_address(client_ip.strip("[]").split("%", 1)[0])
    except ValueError:
        return False
    # Dual-stack sockets report IPv4 clients as ::ffff:a.b.c.d.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr.version == net.version and addr in net for net in cfg.allowed_clients)


def authorized(cfg: AccessConfig, header: str | None) -> bool:
    """Constant-time check of the Authorization header (always True when auth is off)."""
    if cfg.auth_header is None:
        return True
    return hmac.compare_digest((header or "").encode("utf-8"), cfg.auth_header)


def parse_target(target: str) -> Target:
    """Reduce ``target`` to ``scheme://host[:port]``; raises ValueError otherwise.

    The prober connects to the returned URL, and the allowlist and OpenBao lookup use
    the returned hostname, so both always agree on the host. Anything that could make
    them disagree (userinfo, query, fragment, a path) is rejected rather than parsed.
    A target without a scheme gets ``http://``.
    """
    raw = target.strip()
    if "://" not in raw:
        raw = f"http://{raw}"
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError("scheme must be http or https")
    if "@" in parts.netloc or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ValueError("target must be scheme://host[:port] only")
    if any(c.isspace() or c == "\\" for c in raw):
        raise ValueError("target contains invalid characters")
    host = parts.hostname
    if not host:
        raise ValueError("target has no host")
    port = parts.port  # raises ValueError for a non-numeric or out-of-range port
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return Target(f"{scheme}://{netloc}", host, port or DEFAULT_PORTS[scheme])


def target_allowed(cfg: AccessConfig, target: Target) -> bool:
    """True if the target matches allowed_hosts/allowed_ports (always when unset)."""
    if not cfg.allowed_hosts:
        return True
    return (
        any(p.fullmatch(target.hostname) for p in cfg.allowed_hosts)
        and target.port in cfg.allowed_ports
    )
