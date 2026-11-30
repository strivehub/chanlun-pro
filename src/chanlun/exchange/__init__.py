from chanlun import config
from chanlun.base import Market
from chanlun.exchange.exchange import Exchange

# 全局保存交易所对象，避免创建多个交易所对象
g_exchange_obj = {}


def _create_a_exchange(source: str) -> Exchange:
    """按名称创建沪深A股交易所对象"""
    if source == "tdx":
        from chanlun.exchange.exchange_tdx import ExchangeTDX

        return ExchangeTDX()
    if source == "futu":
        from chanlun.exchange.exchange_futu import ExchangeFutu

        return ExchangeFutu()
    if source == "baostock":
        from chanlun.exchange.exchange_baostock import ExchangeBaostock

        return ExchangeBaostock()
    if source == "db":
        from chanlun.exchange.exchange_db import ExchangeDB

        return ExchangeDB(Market.A.value)
    if source == "qmt":
        from chanlun.exchange.exchange_qmt import ExchangeQMT

        return ExchangeQMT()
    if source == "tdx_quant":
        from chanlun.exchange.exchange_tdx_quant import ExchangeTDXQuant

        return ExchangeTDXQuant(Market.A)
    raise Exception(f"不支持的沪深交易所 {source}")  # noqa: TRY002


def _exchange_healthy(ex: Exchange) -> bool:
    """创建后做一次轻量取数校验，失败则认为该行情源不可用（触发兜底切换）"""
    try:
        df = ex.klines(ex.default_code(), "d")
        return df is not None and len(df) > 0
    except Exception:
        return False


def get_exchange(market: Market) -> Exchange:
    """
    获取市场的交易所对象，根据config配置中设置的进行获取
    """
    global g_exchange_obj  # noqa: PLW0602
    if market.value in g_exchange_obj:
        return g_exchange_obj[market.value]

    # 企业网络可能封锁行情端口，先按需启用代理隧道（幂等）
    from chanlun import net_proxy

    net_proxy.setup_proxy_tunnel()

    if market == Market.A:
        # 沪深 A股 交易所：主行情源初始化或取数校验失败时，按兜底顺序切换
        sources = [config.EXCHANGE_A] + [
            s
            for s in getattr(config, "EXCHANGE_A_FALLBACKS", ["baostock", "db"])
            if s != config.EXCHANGE_A
        ]
        errors = []
        for src in sources:
            try:
                ex = _create_a_exchange(src)
                if not _exchange_healthy(ex):
                    errors.append(f"{src}: 行情数据获取校验失败")
                    continue
                g_exchange_obj[market.value] = ex
                if src != config.EXCHANGE_A:
                    print(
                        f"[exchange] 沪深行情源 {config.EXCHANGE_A} 不可用，"
                        f"已兜底切换到 {src}"
                    )
                return ex
            except Exception as e:  # noqa: BLE001
                errors.append(f"{src}: {e}")
        raise Exception("沪深交易所全部不可用：" + "; ".join(errors))  # noqa: TRY002

    elif market == Market.HK:
        # 港股 交易所
        if config.EXCHANGE_HK == "tdx_hk":
            from chanlun.exchange.exchange_tdx_hk import ExchangeTDXHK

            g_exchange_obj[market.value] = ExchangeTDXHK()
        elif config.EXCHANGE_HK == "futu":
            from chanlun.exchange.exchange_futu import ExchangeFutu

            g_exchange_obj[market.value] = ExchangeFutu()
        elif config.EXCHANGE_HK == "db":
            from chanlun.exchange.exchange_db import ExchangeDB

            g_exchange_obj[market.value] = ExchangeDB(Market.HK.value)
        elif config.EXCHANGE_HK == "tdx_quant":
            from chanlun.exchange.exchange_tdx_quant import ExchangeTDXQuant

            g_exchange_obj[market.value] = ExchangeTDXQuant(Market.HK)
        else:
            raise Exception(f"不支持的香港交易所 {config.EXCHANGE_HK}")  # noqa: TRY002

    elif market == Market.FUTURES:
        # 期货 交易所
        if config.EXCHANGE_FUTURES == "tq":
            from chanlun.exchange.exchange_tq import ExchangeTq

            g_exchange_obj[market.value] = ExchangeTq()
        elif config.EXCHANGE_FUTURES == "tdx_futures":
            from chanlun.exchange.exchange_tdx_futures import ExchangeTDXFutures

            g_exchange_obj[market.value] = ExchangeTDXFutures()
        elif config.EXCHANGE_FUTURES == "db":
            from chanlun.exchange.exchange_db import ExchangeDB

            g_exchange_obj[market.value] = ExchangeDB(Market.FUTURES.value)
        elif config.EXCHANGE_FUTURES == "tdx_quant":
            from chanlun.exchange.exchange_tdx_quant import ExchangeTDXQuant

            g_exchange_obj[market.value] = ExchangeTDXQuant(Market.FUTURES)
        else:
            raise Exception(f"不支持的期货交易所 {config.EXCHANGE_FUTURES}")  # noqa: TRY002
    elif market == Market.NY_FUTURES:
        # 美股期货 交易所
        if config.EXCHANGE_NY_FUTURES == "tdx_ny_futures":
            from chanlun.exchange.exchange_tdx_ny_futures import ExchangeTDXNYFutures

            g_exchange_obj[market.value] = ExchangeTDXNYFutures()
        elif config.EXCHANGE_NY_FUTURES == "db":
            from chanlun.exchange.exchange_db import ExchangeDB

            g_exchange_obj[market.value] = ExchangeDB(Market.NY_FUTURES.value)
    elif market == Market.FX:
        # 外汇市场行情
        if config.EXCHANGE_FX == "tdx_fx":
            from chanlun.exchange.exchange_tdx_fx import ExchangeTDXFX

            g_exchange_obj[market.value] = ExchangeTDXFX()
        elif config.EXCHANGE_FX == "db":
            from chanlun.exchange.exchange_db import ExchangeDB

            g_exchange_obj[market.value] = ExchangeDB(Market.FX.value)
        else:
            raise Exception(f"不支持的外汇交易所 {config.EXCHANGE_FX}")  # noqa: TRY002

    elif market == Market.CURRENCY:
        # 数字货币 交易所
        if config.EXCHANGE_CURRENCY == "binance":
            from chanlun.exchange.exchange_binance import ExchangeBinance

            g_exchange_obj[market.value] = ExchangeBinance()
        elif config.EXCHANGE_CURRENCY == "db":
            from chanlun.exchange.exchange_db import ExchangeDB

            g_exchange_obj[market.value] = ExchangeDB(Market.CURRENCY.value)
        else:
            raise Exception(f"不支持的数字货币交易所 {config.EXCHANGE_CURRENCY}")  # noqa: TRY002
    elif market == Market.CURRENCY_SPOT:
        # 数字货币 交易所
        if config.EXCHANGE_CURRENCY_SPOT == "binance_spot":
            from chanlun.exchange.exchange_binance_spot import ExchangeBinanceSpot

            g_exchange_obj[market.value] = ExchangeBinanceSpot()
        elif config.EXCHANGE_CURRENCY_SPOT == "db":
            from chanlun.exchange.exchange_db import ExchangeDB

            g_exchange_obj[market.value] = ExchangeDB(Market.CURRENCY_SPOT.value)
        else:
            raise Exception(f"不支持的数字货币交易所 {config.EXCHANGE_CURRENCY_SPOT}")  # noqa: TRY002
    elif market == Market.US:
        # 美股 交易所
        if config.EXCHANGE_US == "alpaca":
            from chanlun.exchange.exchange_alpaca import ExchangeAlpaca

            g_exchange_obj[market.value] = ExchangeAlpaca()
        elif config.EXCHANGE_US == "polygon":
            from chanlun.exchange.exchange_polygon import ExchangePolygon

            g_exchange_obj[market.value] = ExchangePolygon()
        elif config.EXCHANGE_US == "ib":
            from chanlun.exchange.exchange_ib import ExchangeIB

            g_exchange_obj[market.value] = ExchangeIB()
        elif config.EXCHANGE_US == "tdx_us":
            from chanlun.exchange.exchange_tdx_us import ExchangeTDXUS

            g_exchange_obj[market.value] = ExchangeTDXUS()
        elif config.EXCHANGE_US == "db":
            from chanlun.exchange.exchange_db import ExchangeDB

            g_exchange_obj[market.value] = ExchangeDB(Market.US.value)
        elif config.EXCHANGE_US == "tdx_quant":
            from chanlun.exchange.exchange_tdx_quant import ExchangeTDXQuant

            g_exchange_obj[market.value] = ExchangeTDXQuant(Market.US)
        else:
            raise Exception(f"不支持的美股交易所 {config.EXCHANGE_US}")  # noqa: TRY002

    return g_exchange_obj[market.value]
