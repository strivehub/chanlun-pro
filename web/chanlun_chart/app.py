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

def _get_lan_ip() -> str:
    """获取本机局域网 IP（UDP connect 不实际发包，无网络也能返回）"""
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as _s:
            _s.connect(("8.8.8.8", 80))
            return _s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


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
        "=" * 60,
        "缠论 Web 服务启动成功",
        "-" * 60,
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
        "=" * 60,
    ]
    for _line in _lines:
        print(_line)
    # 同步写入本地日志文件（logs/web_requests.log，与请求日志同一文件）
    _log = fun.get_logger("web_requests.log")
    _log.info("[startup] " + " | ".join(_lines[1:-1]))


if __name__ == "__main__":
    # 启动行同步写入日志文件（控制台 print 已在文件顶部耗时 import 之前完成）
    try:
        import time as _time

        _boot_line = f"[{_time.strftime('%Y-%m-%d %H:%M:%S')}] 缠论 Web 服务正在启动中，请稍候（初始化约需几十秒）..."
        fun.get_logger("web_requests.log").info("[startup] " + _boot_line)
    except Exception:  # noqa: BLE001
        pass

    try:
        app = create_app()

        s = HTTPServer(WSGIContainer(app, executor=ThreadPoolExecutor(10)))
        s.bind(9900, config.WEB_HOST)

        s.start(1)
        _print_startup_info(config.WEB_HOST, 9900)

        IOLoop.instance().start()

    except Exception as e:
        print(e)
        traceback.print_exc()

        if is_wpf_launcher is False:
            input("出现异常，按回车键退出")
