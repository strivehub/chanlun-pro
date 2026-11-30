"""
行情服务器代理隧道支持

办公/企业网络通常会封锁通达信（7709/7711/7727）与 baostock（10030）等行情端口的
直连出站。本模块对直连探测失败的行情端口，自动改经 HTTP 代理的 CONNECT 隧道建立
TCP 连接，使行情数据源在代理网络内依然可用。

配置（config.py）：
    PROXY_TUNNEL_ENABLE = True   # 总开关
    PROXY_TUNNEL_HOST = ""       # 显式代理地址；留空自动读取系统代理（环境变量/注册表）
    PROXY_TUNNEL_PORT = 0
    PROXY_TUNNEL_PORTS = [7709, 7711, 7727, 10030]  # 参与直连探测、按需走隧道的行情端口

exchange.get_exchange() 在创建行情对象前会自动调用 setup_proxy_tunnel()（幂等）。
"""

import socket
import threading
import urllib.parse
import urllib.request

_lock = threading.Lock()
_installed = False

# 各行情端口用于直连探测的代表性服务器
_PROBE_HOSTS = {
    7709: "115.238.90.165",  # 通达信 沪深行情
    7711: "114.80.80.222",  # 通达信 扩展行情
    7727: "112.74.214.43",  # 通达信 扩展行情（期货/港美等）
    10030: "public-api.baostock.com",  # baostock
}

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def _system_http_proxy():
    """从环境变量或 Windows 注册表读取系统 HTTP 代理，返回 (host, port) 或 None"""
    proxies = urllib.request.getproxies()
    url = proxies.get("http") or proxies.get("https")
    if not url:
        return None
    if "//" not in url:
        url = "//" + url
    parsed = urllib.parse.urlparse(url)
    if not parsed.hostname:
        return None
    return parsed.hostname, parsed.port or 80


def _direct_ok(host: str, port: int, timeout: float = 3.0) -> bool:
    """直连探测行情服务器是否可达"""
    try:
        sock = socket.create_connection((host, port), timeout=timeout)
        sock.close()
        return True
    except Exception:
        return False


def setup_proxy_tunnel() -> bool:
    """
    对直连失败的行情端口启用 HTTP 代理 CONNECT 隧道。幂等，可重复调用。
    返回是否启用了隧道。
    """
    global _installed
    if _installed:
        return True

    from chanlun import config

    with _lock:
        if _installed:
            return True

        if not getattr(config, "PROXY_TUNNEL_ENABLE", True):
            return False

        host = getattr(config, "PROXY_TUNNEL_HOST", "") or ""
        port = int(getattr(config, "PROXY_TUNNEL_PORT", 0) or 0)
        if not host or not port:
            sys_proxy = _system_http_proxy()
            if sys_proxy is None:
                return False
            host, port = sys_proxy

        ports = set(getattr(config, "PROXY_TUNNEL_PORTS", None) or _PROBE_HOSTS.keys())
        # 只对直连失败的端口走隧道；直连正常的端口保持直连
        targets = {
            p for p in ports if not _direct_ok(_PROBE_HOSTS.get(p, host), p)
        }
        if not targets:
            return False

        proxy_addr = (host, port)
        _orig_connect = socket.socket.connect

        def _tunnel_connect(self, address):
            try:
                target_host, target_port = address[0], address[1]
            except Exception:
                return _orig_connect(self, address)
            if (
                isinstance(target_port, int)
                and target_port in targets
                and target_host not in _LOCAL_HOSTS
            ):
                _orig_connect(self, proxy_addr)
                req = (
                    f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n"
                    f"Host: {target_host}:{target_port}\r\n\r\n"
                ).encode()
                self.sendall(req)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    chunk = self.recv(1)
                    if not chunk:
                        raise ConnectionError("proxy closed during CONNECT")
                    buf += chunk
                status = buf.split(b"\r\n")[0]
                if b" 200 " not in status:
                    raise ConnectionError(f"proxy CONNECT refused: {status!r}")
                return None
            return _orig_connect(self, address)

        socket.socket.connect = _tunnel_connect
        _installed = True
        print(
            f"[net_proxy] 行情端口 {sorted(targets)} 直连失败，"
            f"已启用代理隧道 {host}:{port}"
        )
        return True
