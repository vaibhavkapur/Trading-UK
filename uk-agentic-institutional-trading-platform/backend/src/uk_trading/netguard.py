"""In-process egress guard for the offline runtime.

``install()`` replaces ``socket.socket.connect``/``connect_ex`` so the process
can only open connections to loopback addresses, Unix sockets and explicitly
allowlisted database hosts. Anything else raises ``EgressDenied`` and is
counted. This is defence in depth alongside the container network policy
(``docker-compose.yml`` puts the backend on an internal-only network); it does
not stop a subprocess or native code from opening its own sockets.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
from typing import Any, FrozenSet, List, Optional, Tuple

_lock = threading.Lock()
_installed = False
_allowed_hosts: FrozenSet[str] = frozenset()
_denied: List[Tuple[str, int]] = []
_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex


class EgressDenied(OSError):
    """Raised when offline code attempts a non-loopback network connection."""


def _is_local(host: str) -> bool:
    if host in ("localhost", "") or host in _allowed_hosts:
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _check(sock: socket.socket, address: Any) -> None:
    if sock.family == getattr(socket, "AF_UNIX", object()):
        return
    if isinstance(address, tuple) and len(address) >= 2:
        host, port = str(address[0]), int(address[1])
        if _is_local(host):
            return
        with _lock:
            _denied.append((host, port))
        raise EgressDenied(f"offline simulation: outbound connection to {host}:{port} is denied")
    raise EgressDenied("offline simulation: unsupported socket address is denied")


def _guarded_connect(self: socket.socket, address: Any) -> Any:
    _check(self, address)
    return _original_connect(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any) -> Any:
    _check(self, address)
    return _original_connect_ex(self, address)


def install(allowed_hosts: Optional[FrozenSet[str]] = None) -> None:
    """Install the guard (idempotent). ``allowed_hosts`` is for the database host only."""
    global _installed, _allowed_hosts
    with _lock:
        _allowed_hosts = frozenset(allowed_hosts or ())
        if _installed:
            return
        socket.socket.connect = _guarded_connect  # type: ignore[method-assign,assignment]
        socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign,assignment]
        _installed = True


def uninstall() -> None:
    global _installed
    with _lock:
        if not _installed:
            return
        socket.socket.connect = _original_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = _original_connect_ex  # type: ignore[method-assign]
        _installed = False


def is_installed() -> bool:
    return _installed


def denied_attempts() -> List[Tuple[str, int]]:
    with _lock:
        return list(_denied)


def database_host(database_url: str) -> Optional[str]:
    """Host of a PostgreSQL URL (the only non-loopback host that may be allowlisted)."""
    if not database_url.startswith("postgresql"):
        return None
    rest = database_url.split("://", 1)[1]
    authority = rest.split("/", 1)[0].rsplit("@", 1)[-1]
    host = authority.rsplit(":", 1)[0] if ":" in authority else authority
    return host or None
