"""Every Postgres connection Atlas opens (the Atlas store, the vendor's database), over IPv4.

Why: Azure Container Apps has no IPv6 outbound, and Neon's hosts resolve to IPv6 first. Production
run 2 (2026-12-12): "connection to server at 2600:... port 5432 failed: Cannot assign requested
address" from the vendor tools. So the host's IPv4 (A record) is looked up here and given to libpq
as `hostaddr`, while `host` stays the name: libpq still uses the NAME for TLS (SNI, which Neon
routes by, and certificate checks), and connects to the address.

If there's no IPv4 address (or the host is already an IP address, or a Unix socket), the connection
is opened exactly as given. Nothing else changes: the URL, its password and options stay as they are.
"""

from __future__ import annotations

import ipaddress
import socket


def ipv4_of(host: str | None, port, resolve=socket.getaddrinfo) -> str | None:
    """The host's first IPv4 address, or None (no A record, an IP literal, a socket path, no host)."""
    if not host or host.startswith("/") or "," in host:          # a Unix socket, or several hosts: leave it
        return None
    try:
        ipaddress.ip_address(host)                                # already an address: nothing to resolve
        return None
    except ValueError:
        pass
    try:
        found = resolve(host, int(port or 5432), socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, ValueError):
        return None
    return found[0][4][0] if found else None


def connect(conninfo: str, resolve=socket.getaddrinfo, **options):
    """psycopg.connect, over IPv4 when the host has an IPv4 address. options: connect_timeout, ..."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    params = conninfo_to_dict(conninfo)
    if not params.get("hostaddr") and "hostaddr" not in options:
        address = ipv4_of(params.get("host"), params.get("port"), resolve)
        if address:
            options["hostaddr"] = address
    return psycopg.connect(conninfo, **options)
