import datetime
import logging
import os
import pathlib
import time
from functools import wraps
from threading import Lock

import pytz
from tzlocal import get_localzone

from chanlun.config import get_data_path

# 统一时区
__tz = pytz.timezone(str(get_localzone()))

# 日志统一存放于工程运行目录下的 logs/（而非用户数据目录），
# 已在 .gitignore 中忽略，不入版本库
_LOG_PATH = pathlib.Path(__file__).resolve().parents[2] / "logs"


def get_log_path() -> pathlib.Path:
    """日志存放目录：工程运行目录下的 logs/"""
    return _LOG_PATH


class DailyDirFileHandler(logging.FileHandler):
    """
    按天新建日志文件、按月归档目录的 FileHandler：
    logs/YYYY-MM/<name去掉.log>.YYYY-MM-DD.log，跨天写入时自动切换新文件
    """

    def __init__(self, log_dir, filename, encoding=None):
        self._log_dir = log_dir
        self._base_name = filename
        if filename.endswith(".log"):
            self._base_name = filename[: -len(".log")]
        self._cur_date = None
        super().__init__(
            self._build_path(), encoding=encoding, mode="a", delay=True
        )

    def _build_path(self) -> str:
        self._cur_date = datetime.date.today()
        month_dir = self._log_dir / self._cur_date.strftime("%Y-%m")
        month_dir.mkdir(parents=True, exist_ok=True)
        return str(
            month_dir / f"{self._base_name}.{self._cur_date.strftime('%Y-%m-%d')}.log"
        )

    def emit(self, record):
        # 跨天：关闭当前文件，切换到新日期的文件（FileHandler.emit 会自动重开）
        if datetime.date.today() != self._cur_date:
            self.close()
            self.baseFilename = os.path.abspath(self._build_path())
        super().emit(record)


def get_logger(filename=None, level=logging.INFO) -> logging.Logger:
    """
    获取一个日志记录的对象
    文件日志按天新建、按月归档：logs/YYYY-MM/<name>.YYYY-MM-DD.log
    """
    log_path = get_log_path()
    if log_path.is_dir() is False:
        try:
            log_path.mkdir(parents=True)
        except OSError as e:
            print(f"无法创建日志目录 {log_path}，日志仅输出到控制台：{e}")
    logger = logging.getLogger(f"{filename}")
    logger.setLevel(level)
    fmt = logging.Formatter("%(asctime)s - %(levelname)s : %(message)s")
    stream_handler = logging.StreamHandler()

    # 判断之前的handle 是否存在，不存在添加
    stream_exists = False
    file_exists = False
    for _h in logger.handlers:
        if isinstance(_h, logging.StreamHandler):
            stream_exists = True
        if isinstance(_h, DailyDirFileHandler):
            file_exists = True
    if stream_exists is False:
        stream_handler.setFormatter(fmt)
        logger.addHandler(stream_handler)

    if filename and file_exists is False:
        try:
            file_handler = DailyDirFileHandler(
                log_path, filename, encoding="utf-8"
            )
        except OSError as e:
            # 数据目录不可写时不能让日志初始化阻断程序启动
            logger.warning(
                f"无法写入日志文件 {log_path / filename}，日志仅输出到控制台：{e}"
            )
        else:
            file_handler.setFormatter(fmt)
            logger.addHandler(file_handler)

    return logger


def singleton(cls):
    # 加锁保证线程安全：两个线程同时首次调用时，
    # 原实现会各自构造一次实例（DB 这类重量级单例会双建引擎）
    lock = Lock()
    instance = {}

    @wraps(cls)
    def wrapper(*args, **kwargs):
        if cls not in instance:
            with lock:
                if cls not in instance:
                    instance[cls] = cls(*args, **kwargs)
        return instance[cls]

    return wrapper


def timeint_to_str(_t, _format="%Y-%m-%d %H:%M:%S", tz=__tz):
    """
    时间戳转字符串
    :param _t:
    :param _format:
    :return:
    """
    time_arr = time.localtime(int(_t))
    return time.strftime(_format, time_arr)


def timeint_to_datetime(_t, _format="%Y-%m-%d %H:%M:%S", tz=__tz):
    """
    时间戳转日期
    :param _t:
    :param _format:
    :return:
    """
    time_arr = time.localtime(int(_t))
    return str_to_datetime(time.strftime(_format, time_arr), _format, tz=tz)


def str_to_timeint(_t, _format="%Y-%m-%d %H:%M:%S"):
    """
    字符串转时间戳
    :param _t:
    :param _format:
    :return:
    """
    return int(time.mktime(time.strptime(_t, _format)))


def str_to_datetime(_s, _format="%Y-%m-%d %H:%M:%S", tz=__tz):
    """
    字符串转datetime类型
    :param _s:
    :param _format: 指定格式解析失败时，自动尝试常见格式（%Y-%m-%d 等）
    :return:
    """
    try:
        return datetime.datetime.strptime(_s, _format).astimezone(tz)
    except ValueError:
        for _fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
            if _fmt == _format:
                continue
            try:
                return datetime.datetime.strptime(_s, _fmt).astimezone(tz)
            except ValueError:
                continue
        raise


def datetime_to_str(_dt: datetime.datetime, _format="%Y-%m-%d %H:%M:%S"):
    """
    datetime转字符串
    :param _dt:
    :param _format:
    :return:
    """
    return _dt.strftime(_format)


def datetime_to_int(_dt: datetime.datetime):
    """
    datetime转时间戳
    :param _dt:
    :return:
    """
    return int(_dt.timestamp())


def str_add_seconds_to_str(_s, _seconds, _format="%Y-%m-%d %H:%M:%S"):
    """
    字符串日期时间，加上秒数，在返回新的字符串日期
    """
    _time = int(time.mktime(time.strptime(_s, _format)))
    _time += _seconds
    _time = time.localtime(int(_time))
    return time.strftime(_format, _time)


def now_dt():
    """
    返回当前日期字符串
    """
    return datetime_to_str(datetime.datetime.now(tz=__tz))


def reverse_decimal_to_power_of_ten(decimal_number):
    """
    将小数转换为对应的小数点后几位的 10 的幂次方。
    参数:
        decimal_number (float): 输入的小数。
    返回:
        int: 对应的小数点后几位的 10 的幂次方。
    """
    # 检查输入是否为正数且小于 1 的小数
    if decimal_number <= 0 or decimal_number >= 1:
        return 1000
    # 转换成 str
    decimal_str = str(decimal_number)
    # 如果其中包括 . 则说明有小数点，否则没有小数点
    if "." in decimal_str:
        num_zeros = len(decimal_str) - decimal_str.index(".") - 1
    if "e-" in decimal_str:
        num_zeros = int(decimal_str[decimal_str.index("e-") + 2 :])
    # 返回对应的 10 的幂次方
    return 10**num_zeros


if __name__ == "__main__":
    # nowdt = now_dt()
    # print(nowdt)

    # print(str_to_datetime(nowdt))

    # dtint = str_to_timeint(nowdt)
    # print(dtint)

    # print(timeint_to_datetime(int(1745550739000 / 1000)))

    # print(timeint_to_str(dtint))

    for i in range(1, 10):
        dn = 1 / (10**i)
        print(dn, reverse_decimal_to_power_of_ten(dn))
