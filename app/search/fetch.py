"""Bound public HTML retrieval. Check the actual destination of each socket."""
import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp
import trafilatura

MAX_BYTES = 1024 * 1024


def public_socket(addrinfo: tuple) -> socket.socket:
    family, kind, proto, _, address = addrinfo
    ip = ipaddress.ip_address(address[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"):
            raise OSError("unsupported transition address")
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise OSError("non-public destination")
    return socket.socket(family, kind, proto)


def public_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return bool(parts.scheme in ("http", "https") and parts.hostname and
                    parts.username is None and parts.password is None and parts.port in (None, 80, 443))
    except ValueError:
        return False


async def article(session: aiohttp.ClientSession, url: str) -> str:
    try:
        async with asyncio.timeout(10):
            for _ in range(5):
                if not public_url(url):
                    return ""
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            return ""
                        url = urljoin(url, location)
                        continue
                    if response.status != 200 or response.content_type not in (
                        "text/html", "application/xhtml+xml", "text/plain"
                    ) or response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        return ""
                    data = bytearray()
                    async for part in response.content.iter_chunked(32768):
                        data.extend(part)
                        if len(data) > MAX_BYTES:
                            return ""
                    if response.content_type == "text/plain":
                        return data.decode(response.charset or "utf-8", errors="replace")[:4000]
                    text = await asyncio.to_thread(trafilatura.extract, bytes(data), output_format="markdown")
                    return (text or "")[:4000]
    except (ValueError, LookupError, aiohttp.ClientError, OSError, TimeoutError):
        pass
    return ""


def page_session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(socket_factory=public_socket, limit=12, limit_per_host=3),
        cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, auto_decompress=False,
        headers={"Accept-Encoding": "identity", "User-Agent": "AgentToolConsole/1.0"},
        timeout=aiohttp.ClientTimeout(total=8),
    )

