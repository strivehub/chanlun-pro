"""
二十四节气工具

纯 Python 实现节气日期计算（无第三方依赖）：
太阳视黄经采用 Meeus 低精度算法（误差约 0.01°，折算时间误差约 15 分钟，足够按日标注），
先用逐日步进找到目标黄经的穿越区间，再二分收敛到分钟级时刻，最后转北京时间（UTC+8）取日期。

一年 24 个节气：太阳视黄经每 15° 一个，黄经 0° 为春分、90° 为夏至、180° 为秋分、270° 为冬至。

用法：
    from chanlun.tools import jieqi

    jieqi.jieqi_dates(2026)          # 2026 年全部节气 [{"date": "2026-12-07", "name": "大雪"}, ...]
    jieqi.jieqi_days(1765056000, 1796688000)  # unix 时间戳范围内的节气列表（供前端K线标注）
"""

import datetime
import math
import threading

# 24 节气（按公历年内出现顺序）与其对应太阳视黄经（度）
TERM_NAMES = [
    ("小寒", 285.0),
    ("大寒", 300.0),
    ("立春", 315.0),
    ("雨水", 330.0),
    ("惊蛰", 345.0),
    ("春分", 0.0),
    ("清明", 15.0),
    ("谷雨", 30.0),
    ("立夏", 45.0),
    ("小满", 60.0),
    ("芒种", 75.0),
    ("夏至", 90.0),
    ("小暑", 105.0),
    ("大暑", 120.0),
    ("立秋", 135.0),
    ("处暑", 150.0),
    ("白露", 165.0),
    ("秋分", 180.0),
    ("寒露", 195.0),
    ("霜降", 210.0),
    ("立冬", 225.0),
    ("小雪", 240.0),
    ("大雪", 255.0),
    ("冬至", 270.0),
]

_J2000 = 2451545.0  # 2000-01-01 12:00 UTC 的儒略日

_lock = threading.Lock()
# 按年缓存：{year: [{"date": "YYYY-MM-DD", "name": "小寒", "time": datetime}, ...]}
_year_terms_cache: dict[int, list[dict]] = {}


def sun_apparent_longitude(jd: float) -> float:
    """
    太阳视黄经（度，0~360）。Meeus 低精度算法（天文年历），输入儒略日。
    精度约 0.01°，对应时间误差约 15 分钟，按日标注绰绰有余。
    """
    n = jd - _J2000
    mean_l = (280.460 + 0.9856474 * n) % 360.0
    mean_g = (357.528 + 0.9856003 * n) % 360.0
    g = math.radians(mean_g)
    lam = mean_l + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)
    return lam % 360.0


def _jd_from_utc(dt: datetime.datetime) -> float:
    """UTC datetime → 儒略日"""
    return dt.timestamp() / 86400.0 + 2440587.5


def _utc_from_jd(jd: float) -> datetime.datetime:
    """儒略日 → UTC datetime"""
    return datetime.datetime.fromtimestamp((jd - 2440587.5) * 86400.0, datetime.timezone.utc)


def _find_term_time(year: int, target_deg: float) -> datetime.datetime:
    """
    求指定年份内太阳视黄经穿越 target_deg 的时刻（UTC）。
    先逐日步进找穿越区间（符号从负变正），再二分收敛。
    太阳黄经每日推进约 0.9856°（对应 15.2 天走完一个节气区间），逐日步进不会漏检。
    """
    start = datetime.datetime(year, 1, 1, tzinfo=datetime.timezone.utc) - datetime.timedelta(
        days=2
    )
    jd0 = _jd_from_utc(start)

    def angle_diff(jd: float) -> float:
        # 太阳黄经相对目标黄经的有符号差（-180~180），大于 0 表示已越过目标
        d = (sun_apparent_longitude(jd) - target_deg + 180.0) % 360.0 - 180.0
        return d

    prev_jd = jd0
    prev_d = angle_diff(jd0)
    cross_jd = None
    # 一年内必然穿越一次：最多步进 370 天
    for _ in range(370):
        jd = prev_jd + 1.0
        d = angle_diff(jd)
        if prev_d <= 0 < d or (prev_d < 0 <= d):
            cross_jd = jd
            break
        prev_jd, prev_d = jd, d
    if cross_jd is None:
        raise RuntimeError(f"未找到 {year} 年黄经 {target_deg}° 的穿越时刻")

    # 二分收敛（区间 1 天 → 误差 < 1e-7 天即可）
    lo, hi = prev_jd, cross_jd
    for _ in range(40):
        mid = (lo + hi) / 2.0
        if angle_diff(mid) < 0:
            lo = mid
        else:
            hi = mid
    return _utc_from_jd((lo + hi) / 2.0)


def jieqi_datetime(year: int) -> list[dict]:
    """
    返回指定公历年份的全部 24 个节气（北京时间 UTC+8）：
    [{"name": "小寒", "date": "YYYY-MM-DD", "time": datetime}, ...] 按日期升序
    """
    tz8 = datetime.timezone(datetime.timedelta(hours=8))
    terms = []
    for name, deg in TERM_NAMES:
        t = _find_term_time(year, deg)
        t_bj = t.astimezone(tz8)
        terms.append({"name": name, "date": t_bj.strftime("%Y-%m-%d"), "time": t_bj})
    terms.sort(key=lambda _t: _t["date"])
    return terms


def jieqi_dates(year: int) -> list[dict]:
    """
    返回指定年份全部节气 [{"date": "YYYY-MM-DD", "name": "大雪"}, ...]（带内存缓存）
    """
    with _lock:
        if year in _year_terms_cache:
            return _year_terms_cache[year]
    terms = [{"date": _t["date"], "name": _t["name"]} for _t in jieqi_datetime(year)]
    with _lock:
        _year_terms_cache[year] = terms
    return terms


def jieqi_days(from_ts: int, to_ts: int) -> list[dict]:
    """
    返回 unix 时间戳范围 [from_ts, to_ts]（秒）内的节气 [{"date": ..., "name": ...}]
    覆盖 from/to 涉及的所有公历年
    """
    tz_local = datetime.datetime.now().astimezone().tzinfo
    from_dt = datetime.datetime.fromtimestamp(from_ts, tz_local)
    to_dt = datetime.datetime.fromtimestamp(to_ts, tz_local)
    res: list[dict] = []
    for year in range(from_dt.year, to_dt.year + 1):
        for _t in jieqi_dates(year):
            # 起止都按日期字符串比较（节气按自然日标注，忽略日内时分秒）
            t_date = datetime.datetime.strptime(_t["date"], "%Y-%m-%d").date()
            if from_dt.date() <= t_date <= to_dt.date():
                res.append(_t)
    return res


def jieqi_name_by_date(date_str: str) -> str:
    """
    查询指定日期（YYYY-MM-DD）是否为节气日，是则返回节气名，否则返回空串
    """
    d = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
    for _t in jieqi_dates(d.year):
        if _t["date"] == date_str:
            return _t["name"]
    return ""


if __name__ == "__main__":
    for _y in (2025, 2026, 2027):
        print(_y, jieqi_dates(_y))
