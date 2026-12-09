import copy
import datetime
import traceback
import warnings

import pandas as pd
import pytz
from pytdx.errors import TdxConnectionError, TdxFunctionCallError
from pytdx.hq import TdxHq_API
from tenacity import retry, retry_if_result, stop_after_attempt, wait_random

from chanlun import fun
from chanlun.base import Market
from chanlun.config import get_data_path
from chanlun.db import db
from chanlun.exchange.exchange import Exchange, Tick, convert_stock_kline_frequency
from chanlun.exchange.stocks_bkgn import StocksBKGN
from chanlun.exchange.tdx_a_codes import tdx_codes_by_bj, tdx_codes_by_error
from chanlun.file_db import FileCacheDB
from chanlun.tools import tdx_best_ip as best_ip


@fun.singleton
class ExchangeTDX(Exchange):
    """
    通达信行情接口
    """

    g_all_stocks = []

    def __init__(self):
        # super().__init__()

        try:
            # 选择最优的服务器，并保存到 cache 中
            self.connect_info = db.cache_get("tdx_connect_ip")
            # self.connect_info = None  # 手动重新选择最优服务器
            # self.connect_info = {"ip": "180.153.18.170", "port": 7709}  # 手动指定服务器
            if self.connect_info is None:
                self.connect_info = self.reset_tdx_ip()
            # print(f"最优服务器：{self.connect_info}")
        except Exception:
            print(traceback.format_exc())
            print("通达信 沪深行情接口初始化失败，沪深行情不可用")

        # 板块概念信息
        self.stock_bkgn = StocksBKGN()

        # 文件缓存
        self.fdb = FileCacheDB()

        # 设置时区
        self.tz = pytz.timezone("Asia/Shanghai")

    def reset_tdx_ip(self):
        """
        重新选择tdx最优ip，并返回。
        探测失败（网络/代理不可用，如 MWG 网关 407）时保留现有 IP 不动：
        原先失败会把 connect_info 置换逻辑打断甚至抛裸 IndexError，
        现在保留原 IP，网络恢复后无需重启服务即可继续使用。
        """
        try:
            connect_info = best_ip.select_best_ip("stock")
        except Exception as e:  # noqa: BLE001
            if getattr(self, "connect_info", None) is not None:
                print(f"通达信重新选优 IP 失败，保留现有 IP 继续：{e!s}")
                return self.connect_info
            raise
        connect_info = {"ip": connect_info["ip"], "port": int(connect_info["port"])}
        db.cache_set("tdx_connect_ip", connect_info)
        self.connect_info = connect_info
        return connect_info

    def default_code(self):
        return "SH.000001"

    def support_frequencys(self):
        return {
            "y": "Y",
            "m": "M",
            "w": "W",
            "d": "D",
            "60m": "60m",
            "30m": "30m",
            "15m": "15m",
            "5m": "5m",
            "1m": "1m",
        }

    def all_stocks(self, _retry: int = 0):
        """
        使用 通达信的方式获取所有股票代码
        _retry: 内部参数，连接失败重试计数（防 TDX 不可达时无限递归——
        健康检查/get_exchange 的兜底切换需要本调用能失败返回）
        """
        if len(self.g_all_stocks) > 0:
            return self.g_all_stocks
        if _retry >= 3:
            raise TdxConnectionError(
                "通达信连续 %d 次连接失败，放弃获取股票列表（检查网络/代理）" % _retry
            )

        __all_stocks = []
        __codes = []
        try:
            for market in range(2):
                client = TdxHq_API(raise_exception=True, auto_retry=True)
                with client.connect(self.connect_info["ip"], self.connect_info["port"]):
                    count = None
                    for _attempt in range(2):
                        try:
                            count = client.get_security_count(market)
                            break
                        except TdxFunctionCallError:
                            if _attempt == 0:
                                continue
                            raise
                    # 分页拉取容错：代理隧道下偶发单页失败（TdxFunctionCallError），
                    # 每页失败重试 1 次，仍失败则跳过该页，避免一页抖动导致整个行情源不可用
                    page_dfs = []
                    for i in range(int(count / 1000) + 1):
                        for _attempt in range(2):
                            try:
                                page_dfs.append(
                                    client.to_df(
                                        client.get_security_list(market, i * 1000)
                                    )
                                )
                                break
                            except TdxFunctionCallError:
                                if _attempt == 0:
                                    continue
                                print(
                                    f"通达信获取股票列表失败，跳过: market={market}, page={i}"
                                )
                    data = pd.concat(page_dfs, axis=0, sort=False)
                    for _d in data.iterrows():
                        code = _d[1]["code"]
                        name = _d[1]["name"]
                        sse = "SZ" if market == 0 else "SH"
                        _type = self.for_sz(code) if market == 0 else self.for_sh(code)
                        if _type in ["bond_cn", "undefined", "stockB_cn"]:
                            continue
                        code = f"{sse}.{code!s}"
                        if code in __codes:
                            continue
                        __codes.append(code)
                        precision = 100 if _type == "stock_cn" else 1000
                        __all_stocks.append(
                            {
                                "code": code,
                                "name": name,
                                "type": _type,
                                "precision": precision,
                            }
                        )
        except TdxConnectionError:
            print("连接失败，重新选择最优服务器")
            self.reset_tdx_ip()
            return self.all_stocks(_retry=_retry + 1)

        # 添加北京A股的股票
        for _c, _n in tdx_codes_by_bj.items():
            __all_stocks.append(
                {
                    "code": _c,
                    "name": _n,
                    "type": "stock_cn",
                    "precision": 100,
                }
            )

        # 错误的代码过滤
        __all_stocks = [
            _s for _s in __all_stocks if _s["code"] not in tdx_codes_by_error
        ]

        self.g_all_stocks = __all_stocks
        # 构建 code -> 股票信息 的字典索引，
        # 供 to_tdx_code/stock_info O(1) 查找（原为 5000+ 股票线性扫描）
        self.g_all_stocks_index = {_s["code"]: _s for _s in __all_stocks}
        # print(f"股票共获取数量：{len(self.g_all_stocks)}")
        return self.g_all_stocks

    def to_tdx_code(self, code):
        """
        转换为 tdx 对应的代码
        """
        # 富途代码对 tdx 代码的对照修正表
        tdx_code_maps = {"SH.000001": "SH.999999"}
        if code in tdx_code_maps:
            code = tdx_code_maps[code]

        market = code[:3]
        if market == "SH.":
            market = 1
        elif market == "SZ.":
            market = 0
        elif market == "BJ.":
            market = 2
        else:
            market = None

        if market == 2:
            _type = "stock_cn"
        else:
            all_stocks = self.all_stocks()
            stock = self.g_all_stocks_index.get(code)
            if stock:
                _type = stock["type"]
            else:
                # 列表中查不到（如代理网络下部分列表页拉取失败被跳过），
                # 按代码规则兜底分类，避免类型为 None 导致行情完全不可用
                _type = self.for_sz(code[-6:]) if market == 0 else self.for_sh(code[-6:])
                if _type == "undefined":
                    _type = None
        return market, code[-6:], _type

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_random(min=1, max=5),
        retry=retry_if_result(lambda _r: _r is None),
    )
    def klines(
        self,
        code: str,
        frequency: str,
        start_date: str = None,
        end_date: str = None,
        args=None,
    ) -> pd.DataFrame | None:
        """
        通达信，不支持按照时间查找
        """
        if args is None:
            args = {}
        if "fq" not in args.keys():
            args["fq"] = "qfq"
        if "use_cache" not in args.keys():
            args["use_cache"] = True
        if "pages" not in args.keys():
            args["pages"] = 8
        else:
            args["pages"] = int(args["pages"])

        frequency_map = {
            "y": 11,
            "m": 6,
            "w": 9,
            "d": 9,
            "120m": 3,
            "60m": 3,
            "30m": 2,
            "15m": 1,
            "10m": 0,
            "5m": 0,
            "2m": 8,
            "1m": 8,
        }
        # 周线数据，使用日线复权后的数据进行合并，所以多请求点数据
        if frequency == "w":
            args["pages"] = 12
        # 日线数据从上市日开始获取（TDX 服务器保存全部历史日线，约 8000 根以内，
        # 12*700=8400 可覆盖 A 股全部上市历史），与官方站从上市起算的口径一致
        if frequency == "d":
            args["pages"] = 12

        market, tdx_code, _type = self.to_tdx_code(code)
        if market is None or _type is None:
            return None

        try:
            client = TdxHq_API(raise_exception=True, auto_retry=True)
            with client.connect(self.connect_info["ip"], self.connect_info["port"]):
                if "index" in _type:
                    get_bars = client.get_index_bars
                else:
                    get_bars = client.get_security_bars

                ks: pd.DataFrame = self.fdb.get_tdx_klines(
                    Market.A.value, code, frequency
                )
                if ks is None or len(ks) == 0:
                    # 获取 8*700 = 5600 条数据
                    # 逐页拉取容错：代理隧道下单页偶发失败（TdxFunctionCallError），
                    # 失败即停止继续拉更早的历史页，保留已取到的较新数据
                    k_dfs = []
                    for i in range(1, args["pages"] + 1):
                        try:
                            k_dfs.append(
                                client.to_df(
                                    get_bars(
                                        frequency_map[frequency],
                                        market,
                                        tdx_code,
                                        (i - 1) * 700,
                                        700,
                                    )
                                )
                            )
                        except TdxFunctionCallError:
                            break
                    if len(k_dfs) == 0:
                        return pd.DataFrame([])
                    ks = pd.concat(k_dfs, axis=0, sort=False)
                    if len(ks) == 0:
                        return pd.DataFrame([])
                    ks.loc[:, "date"] = pd.to_datetime(ks["datetime"])
                    ks.sort_values("date", inplace=True)
                else:
                    for i in range(1, args["pages"] + 1):
                        # print(f'{code} 使用缓存，更新获取第 {i} 页')
                        _ks = client.to_df(
                            get_bars(
                                frequency_map[frequency],
                                market,
                                tdx_code,
                                (i - 1) * 700,
                                700,
                            )
                        )
                        if len(_ks) == 0:
                            break
                        _ks.loc[:, "date"] = pd.to_datetime(_ks["datetime"])
                        _ks.sort_values("date", inplace=True)
                        new_start_dt = _ks.iloc[0]["date"]
                        old_end_dt = ks.iloc[-1]["date"]
                        ks = pd.concat([ks, _ks], ignore_index=True)
                        # 如果请求的第一个时间大于缓存的最后一个时间，退出
                        if old_end_dt >= new_start_dt:
                            break
            # TODO 如果是分钟数据，当天的数据会有问题，在 13:00，应该是 11:00
            if len(frequency) >= 2 and frequency.endswith("m"):
                # 将 13:00 修改为 11:30
                def dt_1300_to_1130(_d: datetime.datetime):
                    if _d.hour == 13 and _d.minute == 0:
                        return _d.replace(hour=11, minute=30)
                    return _d

                ks["date"] = ks["date"].apply(dt_1300_to_1130)

            # 删除重复数据
            ks = ks.drop_duplicates(["date"], keep="last").sort_values("date")

            self.fdb.save_tdx_klines(Market.A.value, code, frequency, ks)

            ks.loc[:, "code"] = code
            ks.loc[:, "volume"] = ks["vol"]

            # 转换时区
            ks["date"] = ks["date"].dt.tz_localize(self.tz)
            if frequency in ["d", "w", "m", "q", "y"]:
                # 将时间转换成 15:00:00
                ks["date"] = ks["date"].apply(lambda _d: _d.replace(hour=15, minute=0))

            if frequency == "m":  # 月设置为每月的一号
                ks["date"] = ks["date"].apply(lambda _d: _d.replace(day=1))
            if frequency == "y":  # 年设置为一月一号
                ks["date"] = ks["date"].apply(lambda _d: _d.replace(month=1, day=1))
            ks = ks.drop_duplicates(["date"], keep="last").sort_values("date")

            if args["fq"] in ["qfq", "hfq"]:
                ks = self.klines_fq(ks, self.xdxr(market, code, tdx_code), args["fq"])

            ks.reset_index(inplace=True)
            if frequency in ["w", "120m", "10m", "2m"]:
                ks = convert_stock_kline_frequency(ks, frequency)

            ks = ks[["code", "date", "open", "close", "high", "low", "volume"]]
            return ks
        except TdxConnectionError:
            print("连接失败，重新选择最优服务器")
            self.reset_tdx_ip()
        except TdxFunctionCallError:
            print("函数调用失败")
            self.reset_tdx_ip()
        except Exception as e:  # noqa: BLE001
            print(f"获取行情异常 {code} Exception ：{e!s}")
            print(traceback.format_exc())
        finally:
            pass
            # print(f'请求行情用时：{time.time() - _s_time}')
        return None

    @staticmethod
    def get_monday(date):
        """
        获取给定日期当周的周日
        """
        weekday = date.weekday()
        if weekday == 0:
            return date
        elif 0 < weekday < 5:
            days_to_mon = weekday
        elif weekday == 5:
            days_to_mon = 5
        else:
            days_to_mon = 6
        return date - datetime.timedelta(days=days_to_mon)

    def stock_info(self, code: str) -> dict | None:
        """
        获取股票名称
        """
        all_stock = self.all_stocks()
        stock = self.g_all_stocks_index.get(code)
        if stock:
            return stock
        # 列表中查不到（如代理网络下部分列表页拉取失败被跳过），
        # 按代码规则兜底构造基本信息，避免 Web 端 /tv/symbols 等接口报错
        market = code[:3]
        if market not in ("SH.", "SZ.", "BJ."):
            return None
        if market == "BJ.":
            _type = "stock_cn"
        elif market == "SZ.":
            _type = self.for_sz(code[-6:])
        else:
            _type = self.for_sh(code[-6:])
        if _type == "undefined":
            return None
        return {
            "code": code,
            "name": code,  # 列表缺失时无法获取名称，以代码代替
            "type": _type,
            "precision": 100 if _type == "stock_cn" else 1000,
        }

    def ticks(self, codes: list[str]) -> dict[str, Tick]:
        try:
            return self._ticks_once(codes)
        except TdxConnectionError:
            print("连接失败，重新选择最优服务器")
            self.reset_tdx_ip()
            try:
                return self._ticks_once(codes)
            except Exception as e:  # noqa: BLE001
                print(f"获取行情失败: {e!s}")
                return {}
        except Exception as e:  # noqa: BLE001
            print(f"获取行情失败: {e!s}")
            print(traceback.format_exc())
            return {}

    def _ticks_once(self, codes: list[str]) -> dict[str, Tick]:
        ticks = {}
        if len(codes) == 0:
            return ticks
        query_stocks = []
        stock_types = {}
        for _c in codes:
            _m, _c, _t = self.to_tdx_code(_c)
            if _m is not None:
                query_stocks.append((_m, _c))
                stock_types[_c] = _t
        client = TdxHq_API(raise_exception=True, auto_retry=True)
        with client.connect(self.connect_info["ip"], self.connect_info["port"]):
            # 获取总数据量
            total_quotes = len(query_stocks)
            # 分批次获取数据
            batch_size = 80
            quotes = []
            error_codes = []
            for i in range(0, total_quotes, batch_size):
                batch_stocks = query_stocks[i : i + batch_size]
                try:
                    batch_quotes = client.get_security_quotes(batch_stocks)
                except Exception as e:
                    error_codes += batch_stocks
                    print(f"获取数据失败: {e}")
                    continue
                quotes += batch_quotes
            # ('market', 0), ('code', '000001'), ('active1', 4390), ('price', 14.29), ('last_close', 14.24), ('open', 14.35),
            # ('high', 14.37), ('low', 14.14), ('servertime', '14:59:55.939'), ('reversed_bytes0', 14998872),
            # ('reversed_bytes1', -1429), ('vol', 690954), ('cur_vol', 11982), ('amount', 985552128.0), ('s_vol', 339925),
            # ('b_vol', 351029), ('reversed_bytes2', -1), ('reversed_bytes3', 45188), ('bid1', 14.28), ('ask1', 14.29),
            # ('bid_vol1', 2617), ('ask_vol1', 2391), ('bid2', 14.27), ('ask2', 14.3), ('bid_vol2', 1853),
            # ('ask_vol2', 4075), ('bid3', 14.26), ('ask3', 14.31), ('bid_vol3', 2164), ('ask_vol3', 3421), ('bid4', 14.25),
            # ('ask4', 14.32), ('bid_vol4', 2512), ('ask_vol4', 8679), ('bid5', 14.24), ('ask5', 14.33), ('bid_vol5', 889),
            # ('ask_vol5', 5191), ('reversed_bytes4', (2518,)), ('reversed_bytes5', 0), ('reversed_bytes6', 0),
            # ('reversed_bytes7', 0), ('reversed_bytes8', 0), ('reversed_bytes9', 0.0), ('active2', 4390)])
            for _q in quotes:
                if _q["code"] == "999999":
                    _code = "SH.000001"
                else:
                    _code = [
                        _c
                        for _c in codes
                        if _c[-6:] == _q["code"]
                        and (
                            (_c[:2] == "SZ" and _q["market"] == 0)
                            or (_c[:2] == "SH" and _q["market"] == 1)
                            or (_c[:2] == "BJ" and _q["market"] == 2)
                        )
                    ]
                    if len(_code) == 0:
                        continue
                    _code = _code[0]
                # 如果 stock_type == etf_cn , 则价格需要 / 10
                if stock_types[_q["code"]] == "etf_cn":
                    _q["price"] /= 10
                    _q["bid1"] /= 10
                    _q["ask1"] /= 10
                    _q["low"] /= 10
                    _q["high"] /= 10
                    _q["open"] /= 10
                    _q["last_close"] /= 10
                ticks[_code] = Tick(
                    code=_code,
                    last=_q["price"],
                    buy1=_q["bid1"],
                    sell1=_q["ask1"],
                    low=_q["low"],
                    high=_q["high"],
                    volume=_q["vol"],
                    open=_q["open"],
                    rate=(
                        round(
                            (_q["price"] - _q["last_close"]) / _q["last_close"] * 100, 2
                        )
                        if _q["price"] != 0
                        else 0
                    ),
                    amount=_q.get("amount", 0),
                    cur_vol=_q.get("cur_vol", 0),
                    s_vol=_q.get("s_vol", 0),
                    b_vol=_q.get("b_vol", 0),
                    last_close=_q.get("last_close", 0),
                )

        return ticks

    def stocks_size(self, codes: list) -> dict:
        """
        批量获取股票股本信息（用于计算换手率/市值）。

        股本数据来自 TDX get_finance_info（单位：股，pytdx 已 x10000），
        基本不随行情变化，做日级缓存（内存 + 数据目录 JSON 持久化），
        当日首次调用的每只股票一次网络请求，之后零请求。
        返回 {code: {"ltgb": 流通股本, "zgb": 总股本}}；获取失败的代码不在返回中。
        """
        import datetime
        import json

        from chanlun import config as _cl_config

        _today = datetime.date.today().isoformat()
        _cache_file = _cl_config.get_data_path() / "tdx_stocks_size_cache.json"
        _cache = getattr(self, "_stocks_size_cache", None)
        if _cache is None:
            _cache = {}
            if _cache_file is not None and _cache_file.exists():
                try:
                    _cache = json.loads(_cache_file.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001 缓存损坏忽略重建
                    _cache = {}
            self._stocks_size_cache = _cache

        _need = [
            _c
            for _c in codes
            if not (_cache.get(_c, {}).get("date") == _today
                    and _cache[_c].get("ltgb"))
        ]
        if _need:
            client = TdxHq_API(raise_exception=True, auto_retry=True)
            with client.connect(self.connect_info["ip"], self.connect_info["port"]):
                for _c in _need:
                    _m, _cc, _ = self.to_tdx_code(_c)
                    if _m is None:
                        continue
                    try:
                        _f = client.get_finance_info(_m, _cc)
                    except Exception as e:  # noqa: BLE001 单只失败不影响整体
                        print(f"获取股本信息失败 {_c}: {e}")
                        continue
                    if not _f or not _f.get("liutongguben"):
                        continue
                    _cache[_c] = {
                        "date": _today,
                        "ltgb": float(_f["liutongguben"]),
                        "zgb": float(_f.get("zongguben") or 0),
                    }
            if _cache_file is not None:
                try:
                    _cache_file.write_text(
                        json.dumps(_cache, ensure_ascii=False), encoding="utf-8"
                    )
                except Exception:  # noqa: BLE001 持久化失败仅影响下次冷启动速度
                    pass

        return {
            _c: {"ltgb": _cache[_c]["ltgb"], "zgb": _cache[_c].get("zgb", 0)}
            for _c in codes
            if _cache.get(_c, {}).get("date") == _today
        }

    def now_trading(self):
        """
        返回当前是否是交易时间
        周一至周五，09:30-11:30 13:00-15:00
        """
        now_dt = datetime.datetime.now()
        if now_dt.weekday() in [5, 6]:  # 周六日不交易
            return False
        hour = now_dt.hour
        minute = now_dt.minute
        if hour == 9 and minute >= 30:
            return True
        if hour in [10, 13, 14]:
            return True
        if hour == 11 and minute < 30:
            return True
        return False

    @staticmethod
    def for_sz(code):
        """深市代码分类
        Arguments:
            code {[type]} -- [description]
        Returns:
            [type] -- [description]
        """

        if str(code)[:2] in ["00", "30", "02"]:
            return "stock_cn"
        elif str(code)[:2] in ["39"]:
            return "index_cn"
        elif str(code)[:2] in ["15", "16"]:
            return "etf_cn"
        elif str(code)[:3] in [
            "101",
            "104",
            "105",
            "106",
            "107",
            "108",
            "109",
            "111",
            "112",
            "114",
            "115",
            "116",
            "117",
            "118",
            "119",
            "123",
            "127",
            "128",
            "131",
            "139",
        ]:
            # 10xxxx 国债现货
            # 11xxxx 债券
            # 12xxxx 可转换债券

            # 123
            # 127
            # 12xxxx 国债回购
            return "bond_cn"

        elif str(code)[:2] in ["20"]:
            return "stockB_cn"
        else:
            return "undefined"

    @staticmethod
    def for_sh(code):
        if str(code)[0] == "6":
            return "stock_cn"
        elif str(code)[:3] in ["000", "880", "999"]:
            return "index_cn"
        elif str(code)[:2] in ["51", "52", "53", "55", "56", "58"]:
            return "etf_cn"
        # 110×××120×××企业债券；
        # 129×××100×××可转换债券；
        # 113A股对应可转债 132
        elif str(code)[:3] in [
            "102",
            "110",
            "113",
            "120",
            "122",
            "124",
            "130",
            "132",
            "133",
            "134",
            "135",
            "136",
            "140",
            "141",
            "143",
            "144",
            "147",
            "148",
        ]:
            return "bond_cn"
        else:
            return "undefined"

    def stock_owner_plate(self, code: str):
        """
        使用已经保存好的板块概念信息
        """

        code_type = ""
        if "SH." in code:
            code_type = self.for_sh(code.split(".")[1])
        elif "SZ." in code:
            code_type = self.for_sz(code.split(".")[1])
        if code_type != "stock_cn":
            return {"HY": [], "GN": []}
        bkgn = self.stock_bkgn.get_code_bkgn(code.split(".")[1])
        hys = [{"code": n, "name": n} for n in bkgn["HY"]]
        gns = [{"code": n, "name": n} for n in bkgn["GN"]]
        return {"HY": hys, "GN": gns}

    def plate_stocks(self, code: str):
        """
        使用已经保存好的板块概念信息
        """
        stock_codes = self.stock_bkgn.get_codes_by_gn(code)
        stock_codes += self.stock_bkgn.get_codes_by_hy(code)

        stock_codes = self.stock_bkgn.ths_to_tdx_codes(stock_codes)

        stocks = []
        for _c in stock_codes:
            _stock = self.stock_info(_c)
            if _stock:
                stocks.append(_stock)
        return stocks

    def balance(self):
        raise Exception("交易所不支持")

    def positions(self, code: str = ""):
        raise Exception("交易所不支持")

    def order(self, code: str, o_type: str, amount: float, args=None):
        raise Exception("交易所不支持")

    def xdxr(self, market: int, project_code: str, code: str):
        """
        读取除权除息信息
        """
        xdxr_path = get_data_path() / "xdxr"
        if xdxr_path.is_dir() is False:
            xdxr_path.mkdir()
        xdxr_file = xdxr_path / f"new_xdxr_{market}_{project_code}.pkl"
        now_day = fun.datetime_to_str(datetime.datetime.now(), "%Y-%m-%d")
        need_update = False  # 判断是否需要更新
        if (
            xdxr_file.is_file() is False
            or fun.timeint_to_str(int(xdxr_file.stat().st_mtime), "%Y-%m-%d") != now_day
        ):
            need_update = True
        if need_update:
            client = TdxHq_API(raise_exception=True, auto_retry=True)
            with client.connect(self.connect_info["ip"], self.connect_info["port"]):
                data = client.to_df(client.get_xdxr_info(market, code))
            if len(data) > 0:
                data.loc[:, "date"] = (
                    data["year"].map(str)
                    + "-"
                    + data["month"].map(str)
                    + "-"
                    + data["day"].map(str)
                )
                data["date"] = pd.to_datetime(data["date"])
            try:
                data.to_pickle(str(xdxr_file))
            except OSError as e:
                # 缓存不可写时，使用本次获取到的除权数据继续计算
                print(f"写入除权除息缓存失败 {xdxr_file}：{e}")
        else:
            # print('直接读取缓存')
            data = pd.read_pickle(str(xdxr_file))

        return data

    def klines_fq(self, fq_klines: pd.DataFrame, xdxr_data, fq_type: str):
        """
        对行情进行复权处理
        """
        if len(xdxr_data) == 0:
            return fq_klines

        # 先处理扩缩股数据 (category==11)
        suogu_info = copy.deepcopy(xdxr_data.query("category==11"))
        if len(suogu_info) > 0:
            # 处理扩缩股数据，对日期之前的行情数据进行缩股处理
            suogu_info.loc[:, "idx_date"] = (
                suogu_info["date"].dt.tz_localize(self.tz).dt.tz_convert("UTC")
            )
            suogu_info.set_index("idx_date", inplace=True)

            fq_klines = fq_klines.assign(if_trade=1)
            fq_klines.loc[:, "idx_date"] = fq_klines["date"].dt.tz_convert("UTC")
            fq_klines.set_index("idx_date", inplace=True)

            # 对每个扩缩股事件，将日期之前的行情数据除以suogu值
            for idx, row in suogu_info.iterrows():
                if "suogu" in row and row["suogu"] > 0:
                    # 找到该日期之前的所有K线数据
                    before_data = fq_klines.loc[fq_klines.index < idx]
                    if len(before_data) > 0:
                        # 对价格数据进行缩股处理
                        for col in ["open", "high", "low", "close"]:
                            if col in before_data.columns:
                                fq_klines.loc[fq_klines.index < idx, col] = (
                                    fq_klines.loc[fq_klines.index < idx, col]
                                    / row["suogu"]
                                )
                        # 对成交量数据进行扩股处理（成交量应该乘以suogu）
                        if "volume" in before_data.columns:
                            fq_klines.loc[fq_klines.index < idx, "volume"] = (
                                fq_klines.loc[fq_klines.index < idx, "volume"]
                                * row["suogu"]
                            )
                        elif "vol" in before_data.columns:
                            fq_klines.loc[fq_klines.index < idx, "vol"] = (
                                fq_klines.loc[fq_klines.index < idx, "vol"]
                                * row["suogu"]
                            )

            # 重置索引，准备后续处理
            fq_klines = fq_klines.reset_index(drop=True)
            fq_klines = fq_klines.drop(columns=["idx_date"], errors="ignore")

        # 再处理除权除息数据 (category==1)
        info = copy.deepcopy(xdxr_data.query("category==1"))
        if len(info) == 0:
            return fq_klines
        info.loc[:, "idx_date"] = (
            info["date"].dt.tz_localize(self.tz).dt.tz_convert("UTC")
        )
        info.set_index("idx_date", inplace=True)

        # 如果之前没有处理扩缩股，需要重新设置索引
        if "idx_date" not in fq_klines.columns:
            fq_klines = fq_klines.assign(if_trade=1)
            fq_klines.loc[:, "idx_date"] = fq_klines["date"].dt.tz_convert("UTC")
            fq_klines.set_index("idx_date", inplace=True)

        if len(info) > 0:
            # 有除权数据
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", category=FutureWarning)
                data = pd.concat(
                    [
                        fq_klines,
                        info.loc[
                            fq_klines.index[0] : fq_klines.index[-1], ["category"]
                        ],
                    ],
                    axis=1,
                )
                # 注意：pandas 3.x 中 df["col"].fillna(..., inplace=True) 链式赋值会静默失效，
                # 必须直接赋值，否则 xdxr 合成行 if_trade 保持 NaN，被下方 ffill 填成 1，
                # 导致除权前一交易日出现重复的原始价孪生行
                data["if_trade"] = data["if_trade"].fillna(value=0)
                data = data.ffill()
                data = pd.concat(
                    [
                        data,
                        info.loc[
                            fq_klines.index[0] : fq_klines.index[-1],
                            ["fenhong", "peigu", "peigujia", "songzhuangu"],
                        ],
                    ],
                    axis=1,
                )
        else:
            data = pd.concat(
                [
                    fq_klines,
                    info.loc[
                        :, ["category", "fenhong", "peigu", "peigujia", "songzhuangu"]
                    ],
                ],
                axis=1,
            )

        # 数据补全
        data = data.fillna(0)

        # 计算前日收盘
        data["preclose"] = (
            data["close"].shift(1) * 10
            - data["fenhong"]
            + data["peigu"] * data["peigujia"]
        ) / (10 + data["peigu"] + data["songzhuangu"])

        # 前复权
        if fq_type == "qfq":
            data["adj"] = (
                (data["preclose"].shift(-1) / data["close"]).fillna(1)[::-1].cumprod()
            )
            # ohlc 数据进行复权计算
            for col in ["open", "high", "low", "close"]:
                data[col] = round(data[col] * data["adj"], 3)

        # 后复权
        if fq_type == "hfq":
            data["adj"] = (
                (data["close"] / data["preclose"].shift(-1))
                .cumprod()
                .shift(1)
                .fillna(1)
            )
            # ohlc 数据进行复权计算
            for col in ["open", "high", "low", "close"]:
                data[col] = round(data[col] / data["adj"], 3)

        # data['volume'] = data['volume'] / data['adj'] if 'volume' in data.columns else data['vol'] / data['adj']

        data = data.query("if_trade==1 and open != 0")

        return data[["code", "date", "open", "close", "high", "low", "volume"]]


if __name__ == "__main__":
    ex = ExchangeTDX()
    # all_stocks = ex.all_stocks()
    # print(len(all_stocks))

    # etf_codes = [_s["code"] for _s in all_stocks if _s["type"] == "etf_cn"]

    # klines = ex.klines("SZ.000001", "5m")
    # print(klines.head(5))
    # print(klines.tail(10))
    # print(len(klines))

    # print("use time : ", time.time() - s_time)
    # 207735
    #
    klines = ex.klines("SH.561330", "1m")
    print(klines.tail(20))

    # stock = ex.stock_info("SH.512800")
    # print(stock)

    # error_codes = []
    # for _c in tqdm(etf_codes):
    #     try:
    #         ticks = ex.ticks([_c])
    #         if ticks is None or len(ticks) == 0:
    #             print(f"获取行情失败 {_c}")
    #             error_codes.append(_c)
    #     except Exception as e:
    #         print(f"获取行情失败 {_c} Exception ：{e!s}")
    #         error_codes.append(_c)

    # ticks = ex.ticks(etf_codes)

    # print("etf codes count : ", len(etf_codes))
    # print("ticks count : ", len(ticks))
    # print("error codes count : ", len(error_codes))
    # print("error codes : ", error_codes)

    # 获取复权相关信息
    # code = "SZ.002165"
    # market, tdx_code, _ = ex.to_tdx_code(code)
    # xdxr_data = ex.xdxr(market, code, tdx_code)
    # print(xdxr_data)
