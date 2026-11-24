"""WebSocket tunnel for Neon PostgreSQL when port 5432 is blocked by campus/corporate firewalls.

When connecting to Neon from restricted networks (e.g. university Wi-Fi) where outbound TCP
port 5432 is blocked, this module transparently bridges local TCP connections to Neon's official
WebSocket proxy at wss://<neon-host>/v2 on port 443 (standard HTTPS, never blocked).
"""
import asyncio
import os
import socket
import sys
import threading
import time
from sqlalchemy.engine import make_url

_tunnel_thread = None
_tunnel_ready = threading.Event()
_tunnel_port = 5434
_tunnel_host = "127.0.0.1"
_tunnel_target_ws = None
_server = None
_loop = None

_reachable_cache: dict[str, tuple[bool, float]] = {}
CACHE_TTL = 300.0  # Cache reachability for 5 minutes

def is_port_reachable(host: str, port: int, timeout: float = 1.5) -> bool:
    """Check if host:port can be reached via raw TCP, with caching."""
    cache_key = f"{host}:{port}"
    now = time.time()
    if cache_key in _reachable_cache:
        reachable, timestamp = _reachable_cache[cache_key]
        if now - timestamp < CACHE_TTL:
            return reachable

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((host, port))
        sock.close()
        _reachable_cache[cache_key] = (True, now)
        return True
    except Exception:
        _reachable_cache[cache_key] = (False, now)
        return False

async def _bridge_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, ws_uri: str):
    import websockets
    try:
        async with websockets.connect(ws_uri) as ws:
            async def tcp_to_ws():
                try:
                    while True:
                        data = await reader.read(8192)
                        if not data:
                            break
                        await ws.send(data)
                except Exception:
                    pass
                finally:
                    await ws.close()

            async def ws_to_tcp():
                try:
                    async for msg in ws:
                        if isinstance(msg, str):
                            writer.write(msg.encode("utf-8"))
                        else:
                            writer.write(msg)
                        await writer.drain()
                except Exception:
                    pass
                finally:
                    writer.close()

            await asyncio.gather(tcp_to_ws(), ws_to_tcp())
    except Exception:
        writer.close()

def _run_tunnel_loop(neon_host: str, local_port: int):
    global _server, _loop
    _loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_loop)
    ws_uri = f"wss://{neon_host}/v2"

    async def start():
        global _server
        async def handler(r, w):
            await _bridge_client(r, w, ws_uri)
        _server = await asyncio.start_server(handler, _tunnel_host, local_port)
        _tunnel_ready.set()
        async with _server:
            await _server.serve_forever()

    try:
        _loop.run_until_complete(start())
    except Exception:
        _tunnel_ready.set()

def ensure_tunnel_if_needed(database_url: str) -> str:
    """If database_url targets Neon and port 5432 is blocked, starts a local bridge and rewrites URL."""
    global _tunnel_thread, _tunnel_target_ws
    from app.runtime import is_test_process
    if is_test_process():
        return database_url

    parsed = make_url(database_url)
    host = parsed.host
    if not host or "neon.tech" not in host:
        return database_url

    remote_port = parsed.port or 5432
    # If direct TCP connection succeeds, use original URL
    if is_port_reachable(host, remote_port, timeout=2.0):
        return database_url

    # Port 5432 is blocked by firewall! Start WebSocket bridge on port 443
    print(f"[Nexora] Outbound port {remote_port} to {host} is blocked by local network firewall.")
    print(f"[Nexora] Starting automatic WebSocket tunnel to Neon via port 443...")

    if _tunnel_thread is None or not _tunnel_thread.is_alive():
        _tunnel_ready.clear()
        _tunnel_thread = threading.Thread(
            target=_run_tunnel_loop,
            args=(host, _tunnel_port),
            daemon=True,
            name="NeonWebSocketTunnel"
        )
        _tunnel_thread.start()
        _tunnel_ready.wait(timeout=5.0)

    # Return rewritten URL pointing to the local tunnel with ssl disabled (TLS handled by wss://)
    new_query = {k: v for k, v in parsed.query.items() if k not in ("ssl", "sslmode")}
    rewritten = parsed.set(host=_tunnel_host, port=_tunnel_port, query=new_query)
    clean_url = rewritten.render_as_string(hide_password=False)
    print(f"[Nexora] WebSocket tunnel active on {_tunnel_host}:{_tunnel_port}.")
    return clean_url
