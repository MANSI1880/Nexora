"""Client IP resolution that does not trust spoofable forwarding headers.

X-Forwarded-For is honoured only when the direct peer is one of TRUSTED_PROXIES (comma-separated
IPs or CIDR ranges, e.g. "10.0.0.5,172.18.0.0/16"). Unset means: trust no proxy, use the peer.
"""
import ipaddress
import os

from fastapi import Request

_Network = ipaddress.IPv4Network | ipaddress.IPv6Network

def trusted_proxies(raw: str | None = None) -> list[_Network]:
    value = raw if raw is not None else os.getenv("TRUSTED_PROXIES", "")
    networks = []
    for item in (part.strip() for part in value.split(",")):
        if item:
            # Fails loudly on a typo rather than silently trusting nothing or everything.
            networks.append(ipaddress.ip_network(item, strict=False))
    return networks

def _parse_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value.strip())
    except ValueError:
        return None

def _is_trusted(ip, networks: list[_Network]) -> bool:
    return ip is not None and any(ip in network for network in networks)

def resolve_client_ip(peer: str | None, forwarded_for: str | None, networks: list[_Network]) -> str:
    peer_ip = _parse_ip(peer or "")
    if not forwarded_for or not _is_trusted(peer_ip, networks):
        return peer or "unknown"
    hops = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
    parsed = [_parse_ip(hop) for hop in hops]
    if not hops or any(ip is None for ip in parsed):
        return peer or "unknown"  # malformed header from our own proxy chain: don't guess
    # Walk from the nearest hop outwards; the first address we don't trust is the client.
    for ip in reversed(parsed):
        if not _is_trusted(ip, networks):
            return str(ip)
    return str(parsed[0])

def get_client_ip(request: Request) -> str:
    peer = request.client.host if request.client else None
    return resolve_client_ip(peer, request.headers.get("x-forwarded-for"), trusted_proxies())
