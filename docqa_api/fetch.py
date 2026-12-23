"""Download caller-supplied URLs without letting them reach internal networks."""
import ipaddress
import socket
import time
from urllib.parse import urljoin, urlsplit

import httpx

from .config import ApiError

PORTS = {80, 443, 8080, 8443}


def resolve(url, allow_private):
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        host = parts.hostname
    except ValueError:
        host = None
    if not host or parts.scheme not in ("http", "https") or parts.username or parts.password:
        raise ApiError("invalid_url", "链接必须是有效的 HTTP 或 HTTPS 地址。")
    try:
        found = [item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        raise ApiError("url_unreachable", "无法解析链接的域名。") from None
    if not allow_private:
        # Every address must be public, and the connection is pinned to one of them,
        # so a second DNS answer cannot redirect it to an internal host.
        if port not in PORTS or not all(is_public(address) for address in found):
            raise ApiError("url_forbidden", "不允许访问该链接的地址或端口。")
    return parts, host, port, found[0]


def is_public(address):
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast


def download(url, target, *, max_bytes, allow_private=False, timeout=120):
    """Stream url to target. Returns (content_type, final_url)."""
    deadline = time.monotonic() + timeout
    with httpx.Client(trust_env=False, timeout=httpx.Timeout(20, connect=10)) as client:
        for _ in range(6):
            parts, host, port, address = resolve(url, allow_private)
            literal = f"[{address}]" if ":" in address else address
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            default = port == (443 if parts.scheme == "https" else 80)
            shown = f"[{host}]" if ":" in host else host
            headers = {"Host": shown if default else f"{shown}:{port}",
                       "User-Agent": "Mozilla/5.0 (compatible; DocumentQA/1.0)", "Accept": "*/*"}
            try:
                with client.stream("GET", f"{parts.scheme}://{literal}:{port}{path}", headers=headers,
                                   extensions={"sni_hostname": host}) as response:
                    if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
                        url = urljoin(url, response.headers["location"])
                        continue
                    if response.status_code != 200:
                        raise ApiError("url_unreachable", f"链接返回 HTTP {response.status_code}。")
                    size = 0
                    with open(target, "wb") as output:
                        for block in response.iter_bytes(1 << 16):
                            size += len(block)
                            if size > max_bytes:
                                raise ApiError("file_too_large", f"文件超过 {max_bytes // 1048576} MB 上限。", 413)
                            if time.monotonic() > deadline:
                                raise ApiError("url_timeout", "下载链接超时。")
                            output.write(block)
                    if not size:
                        raise ApiError("file_empty", "链接内容为空。")
                    return response.headers.get("content-type", ""), url
            except (httpx.HTTPError, httpx.InvalidURL):
                raise ApiError("url_unreachable", "无法下载该链接。") from None
    raise ApiError("url_unreachable", "链接重定向次数过多。")
