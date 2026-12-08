import pathlib
import sys

# 将项目中的 src 目录，添加到 sys.path 中
src_path = pathlib.Path(__file__).parent.parent / ".." / "src"
sys.path.append(str(src_path))
web_server_path = pathlib.Path(__file__).parent
sys.path.append(str(web_server_path))


is_wpf_launcher = False
try:
    # WPF 启动，每次 print 都 flush，并且将字符编码转为 GBK（避免乱码）
    if "wpf_launcher" in sys.argv:
        is_wpf_launcher = True

        class filter:
            def __init__(self, target):
                self.target = target

            def write(self, s):
                self.target.buffer.write(s.encode("gbk"))
                self.target.flush()

            def flush(self):
                self.target.flush()

            def close(self):
                self.target.close()

        sys.stdin = filter(sys.stdin)
        sys.stdout = filter(sys.stdout)
        sys.stderr = filter(sys.stderr)

except Exception:
    pass

# 启动即打印：必须在 chanlun/tornado/cl_app 等耗时 import 之前输出，
# 否则模块 import 需数秒，期间控制台静默会被误判为没启动
if __name__ == "__main__":
    import time as _time

    print(
        f"[{_time.strftime('%Y-%m-%d %H:%M:%S')}] "
        "缠论 Web 服务正在启动中，请稍候（初始化约需几十秒）..."
    )

import traceback
from concurrent.futures import ThreadPoolExecutor

from tornado.httpserver import HTTPServer
from tornado.ioloop import IOLoop
from tornado.web import Application as TornadoApplication
from tornado.web import FallbackHandler, StaticFileHandler
from tornado.wsgi import WSGIContainer

import chanlun.encodefix  # Fix Windows print 乱码问题  # noqa: F401
from chanlun import config, fun

try:
    from cl_app import create_app
except Exception as e:
    print(e)
    traceback.print_exc()

    if is_wpf_launcher is False:
        input("出现异常，按回车键退出")

def _free_web_port(port: int):
    """
    启动前端口检查（参照 tick-stock-panel dev.ps1 的 Free-Port）：
    发现端口已被监听（多为上一次启动的服务进程还在运行），kill 后再启动，
    避免重复启动时报 WinError 10048（端口只允许使用一次）。
    """
    import os
    import subprocess
    import time as _t

    _pids = _listening_pids(port)
    _pids = {_p for _p in _pids if _p > 0 and _p != os.getpid()}
    if not _pids:
        return

    # 获取进程名用于日志（进程已死仅剩内核僵尸 socket 时记 unknown）
    _alive = set()
    for _p in _pids:
        _name = "unknown"
        try:
            import psutil

            _name = psutil.Process(_p).name()
        except Exception:  # noqa: BLE001 psutil 未装或进程已死
            pass
        _alive.add((_p, _name))

    _msg = (
        f"检测到端口 {port} 已被占用（可能为上次启动的服务进程仍在运行），"
        f"自动结束进程: "
        + ", ".join(f"PID {_p} ({_n})" for _p, _n in sorted(_alive))
    )
    print(_msg)
    try:
        fun.get_logger("web_requests.log").info("[startup] " + _msg)
    except Exception:  # noqa: BLE001
        pass

    # 结束进程树：taskkill /F /T 对本工程服务进程实测不可靠
    # （报 "timeout period expired" 杀不掉且 capture_output 吞掉报错，
    # 表现为"已自动结束"但端口仍 LISTENING，新进程初始化几十秒后 bind 才失败）。
    # 首选 psutil 递归杀（先子进程后父进程），失败再降级 taskkill 兜底。
    for _p, _ in _alive:
        _killed = False
        try:
            import psutil

            _proc = psutil.Process(_p)
            for _child in _proc.children(recursive=True):
                try:
                    _child.kill()
                except psutil.Error:  # noqa: BLE001 子进程已退出
                    pass
            _proc.kill()
            psutil.wait_procs([_proc] + _proc.children(recursive=True), timeout=3)
            _killed = True
        except Exception:  # noqa: BLE001 psutil 未装或进程已死
            pass
        if not _killed:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(_p)],
                    capture_output=True,
                    timeout=10,
                )
            except Exception:  # noqa: BLE001
                pass

    # 等待内核释放端口（最多 5 秒）；仍未释放多为僵尸 socket，继续尝试启动
    for _ in range(10):
        if not _listening_pids(port):
            print(f"端口 {port} 已释放，继续启动新进程...")
            return
        _t.sleep(0.5)
    print(
        f"警告：端口 {port} 仍被占用（可能为已死进程的僵尸 socket），"
        f"继续尝试启动，若失败请检查: netstat -ano | findstr :{port}"
    )


def _listening_pids(port: int) -> set:
    """获取监听指定端口的 PID 集合（优先 psutil，未安装则解析 netstat）"""
    import subprocess

    try:
        import psutil

        return {
            _c.pid
            for _c in psutil.net_connections(kind="tcp")
            if _c.status == psutil.CONN_LISTEN
            and _c.laddr is not None
            and _c.laddr.port == port
            and _c.pid
        }
    except ImportError:
        try:
            _out = subprocess.run(
                ["netstat", "-ano", "-p", "tcp"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout
            _pids = set()
            for _line in _out.splitlines():
                _cols = _line.split()
                if (
                    len(_cols) >= 5
                    and _cols[0] == "TCP"
                    and _cols[3] == "LISTENING"
                    and _cols[1].endswith(f":{port}")
                ):
                    _pids.add(int(_cols[4]))
            return _pids
        except Exception:  # noqa: BLE001 兜底路径失败不阻断启动
            return set()
    except Exception:  # noqa: BLE001 psutil 调用异常不阻断启动
        return set()


def _get_lan_ip() -> str:
    """获取本机局域网 IP（UDP connect 不实际发包，无网络也能返回）"""
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as _s:
            _s.connect(("8.8.8.8", 80))
            return _s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _display_width(text: str) -> int:
    """计算字符串显示宽度（中日韩等全角字符按 2 列计）"""
    import unicodedata

    return sum(2 if unicodedata.east_asian_width(_ch) in ("W", "F") else 1 for _ch in text)


def _boxed_lines(lines: list) -> list:
    """用 +--+ 边框把多行内容框成一个整体（全角宽度对齐），返回框线后的行列表"""
    _inner = max(_display_width(_line) for _line in lines)
    _border = "+" + "-" * (_inner + 2) + "+"
    _boxed = [_border]
    for _line in lines:
        _boxed.append("| " + _line + " " * (_inner - _display_width(_line)) + " |")
    _boxed.append(_border)
    return _boxed


def _print_startup_info(host: str, port: int):
    """打印启动信息（控制台 + 写入 logs/web.log）：时间 / 主机名 / 监听地址 / 访问 URL 等"""
    import datetime
    import getpass
    import platform
    import socket

    _now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _hostname = platform.node() or socket.gethostname()
    try:
        _user = getpass.getuser()
    except Exception:  # noqa: BLE001
        _user = "-"
    _lan_ip = _get_lan_ip()
    _log_dir = fun.get_log_path()
    _lines = [
        "缠论 Web 服务启动成功",
        "",
        f"启动时间   : {_now}",
        f"主机名     : {_hostname}  (用户: {_user})",
        f"监听地址   : {host}:{port}",
        f"访问 URL   : http://127.0.0.1:{port}   (本机)",
    ]
    if _lan_ip not in ("127.0.0.1", "0.0.0.0"):
        _lines.append(f"             http://{_lan_ip}:{port}   (局域网)")
    _lines += [
        f"日志目录   : {_log_dir}",
        f"Python     : {platform.python_version()}",
    ]
    # 边框整体包裹、逐行输出（控制台与日志均为多行框显示）
    _boxed = _boxed_lines(_lines)
    for _line in _boxed:
        print(_line)
    # 同步写入本地日志文件（logs/web_requests.log，与请求日志同一文件）
    _log = fun.get_logger("web_requests.log")
    _log.info("[startup]\n" + "\n".join(_boxed))


if __name__ == "__main__":
    # 启动行同步写入日志文件（控制台 print 已在文件顶部耗时 import 之前完成）
    try:
        import time as _time

        _boot_line = f"[{_time.strftime('%Y-%m-%d %H:%M:%S')}] 缠论 Web 服务正在启动中，请稍候（初始化约需几十秒）..."
        fun.get_logger("web_requests.log").info("[startup] " + _boot_line)
    except Exception:  # noqa: BLE001
        pass

    try:
        # 启动前检查端口占用：已有服务进程在运行则先结束并打日志，再启动新进程
        _free_web_port(9900)

        app = create_app()

        # 静态资源（CSS/JS/webm 等）由 Tornado 原生异步直接服务，绕过 Flask 的
        # WSGI 线程池：计算任务占满 10 个 executor 线程时（如双窗口冷全量计算
        # 70-90s），静态请求不再排队——否则加载动画期间 webm 视频请求被卡住，
        # 牛人形象无法与文字同时出现。
        # 其余请求（页面/接口）仍走 WSGIContainer + ThreadPoolExecutor(10)。
        _static_dir = str(pathlib.Path(__file__).parent / "cl_app" / "static")
        _wsgi_fallback = WSGIContainer(app, executor=ThreadPoolExecutor(10))
        _tornado_app = TornadoApplication(
            [
                (r"/static/(.*)", StaticFileHandler, {"path": _static_dir}),
                (r".*", FallbackHandler, {"fallback": _wsgi_fallback}),
            ]
        )
        s = HTTPServer(_tornado_app)
        s.bind(9900, config.WEB_HOST)

        s.start(1)
        _print_startup_info(config.WEB_HOST, 9900)

        IOLoop.instance().start()

    except Exception as e:
        print(e)
        traceback.print_exc()

        if is_wpf_launcher is False:
            input("出现异常，按回车键退出")
