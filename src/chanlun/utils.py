import json
import logging
from typing import Union

import lark_oapi as lark
import requests
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    CreateMessageResponse,
)

from chanlun import config
from chanlun.db import db

logger = logging.getLogger(__name__)


def config_get_proxy():
    db_proxy = db.cache_get("req_proxy")
    if db_proxy is not None and db_proxy["host"] != "" and db_proxy["port"] != "":
        return db_proxy
    return {
        "host": config.PROXY_HOST,
        "port": config.PROXY_PORT,
    }


def config_get_feishu_keys(market):
    db_fs_key = db.cache_get("fs_keys")
    if (
        db_fs_key is not None
        and db_fs_key["fs_app_id"] != ""
        and db_fs_key["fs_app_secret"] != ""
        and db_fs_key["fs_user_id"] != ""
    ):
        return {
            "app_id": db_fs_key["fs_app_id"],
            "app_secret": db_fs_key["fs_app_secret"],
            "user_id": db_fs_key["fs_user_id"],
        }
    # 注意：config.FEISHU_KEYS 的子 dict 是引用，必须拷贝后再改写，
    # 否则 keys["user_id"]=... 会污染全局配置对象
    keys = dict(config.FEISHU_KEYS["default"])
    if market in config.FEISHU_KEYS.keys():
        keys.update(config.FEISHU_KEYS[market])
    keys["user_id"] = config.FEISHU_KEYS["user_id"]
    return keys


# 说明：原钉钉消息函数（config_get_dingding_keys/send_dd_msg）已删除——
# 钉钉旧版机器人 API 已下架，config.py 中无任何 DINGDING_KEY_* 配置，
# 且全仓无活调用（仅 2 处注释引用）。消息通知统一走飞书 send_fs_msg。


def send_fs_msg(market, title, contents: Union[str, list]):
    """
    发送飞书消息
    """
    fs_key = config_get_feishu_keys(market)
    if (
        fs_key is None
        or fs_key["app_id"] == ""
        or fs_key["app_secret"] == ""
        or fs_key["user_id"] == ""
    ):
        return True
    # 创建client
    client = (
        lark.Client.builder()
        .app_id(fs_key["app_id"])
        .app_secret(fs_key["app_secret"])
        .log_level(lark.LogLevel.WARNING)
        .build()
    )
    # https://open.feishu.cn/document/server-docs/im-v1/message-content-description/create_json
    if isinstance(contents, str):
        msg_content = {
            "zh_cn": {
                "title": title,
                "content": [[{"tag": "text", "text": f"{contents} \n"}]],
            }
        }
    else:
        msg_content = {
            "zh_cn": {
                "title": title,
                "content": [[]],
            }
        }
        for _c in contents:
            if _c.startswith("img_"):  # 支持图片消息
                msg_content["zh_cn"]["content"][0].append(
                    {"tag": "img", "image_key": f"{_c}"}
                )
            else:
                msg_content["zh_cn"]["content"][0].append(
                    {"tag": "text", "text": f"{_c} \n"}
                )

    msg_content = json.dumps(msg_content, ensure_ascii=False)
    # 构造请求对象
    request: CreateMessageRequest = (
        CreateMessageRequest.builder()
        .receive_id_type("user_id")
        .request_body(
            CreateMessageRequestBody.builder()
            .receive_id(fs_key["user_id"])
            .msg_type("post")
            .content(msg_content)
            .build()
        )
        .build()
    )

    # 发起请求
    response: CreateMessageResponse = client.im.v1.message.create(request)
    # 处理失败返回
    if not response.success():
        lark.logger.error(
            f"client.im.v1.message.create failed, code: {response.code}, msg: {response.msg}, log_id: {response.get_log_id()}"
        )
    return True


def config_get_wx_webhook_key(market):
    """
    企业微信群机器人 webhook key：优先数据库（web 系统设置页保存），回退 config.py
    """
    db_wx_key = db.cache_get("wx_keys")
    if db_wx_key is not None and db_wx_key.get("wx_webhook_key", "") != "":
        return db_wx_key["wx_webhook_key"]
    return getattr(config, "WX_WEBHOOK_KEY", "")


def send_wx_msg(market, title, contents: Union[str, list]):
    """
    发送企业微信群机器人消息（webhook 方式）
    官方文档：https://developer.work.weixin.qq.com/document/path/91770
    未配置 webhook key 时静默跳过（与飞书行为一致）
    """
    webhook_key = config_get_wx_webhook_key(market)
    if webhook_key == "":
        return True
    if isinstance(contents, str):
        contents = [contents]
    # 机器人 webhook 支持 markdown；标题加粗，正文逐行；
    # 飞书消息中的图片 key（img_xxx）是企业微信不支持的消息类型，以链接文本代替
    lines = [f"**{title}**"]
    for _c in contents:
        lines.append(f"![$({_c})]({_c})" if _c.startswith("img_") else str(_c))
    payload = {"msgtype": "markdown", "markdown": {"content": "\n".join(lines)}}
    try:
        resp = requests.post(
            f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={webhook_key}",
            json=payload,
            timeout=15,
        )
        result = resp.json()
        if result.get("errcode") != 0:
            logger.error(f"send_wx_msg failed, errcode: {result.get('errcode')}, errmsg: {result.get('errmsg')}")
        return True
    except Exception as e:
        logger.error(f"send_wx_msg error: {e}")
        return False


if __name__ == "__main__":
    send_fs_msg(
        "futures",
        "这里是选股的测试消息",
        ["运行完成", "选出300只股票", "用时1000小时"],
    )
    send_wx_msg(
        "futures",
        "这里是选股的测试消息",
        ["运行完成", "选出300只股票", "用时1000小时"],
    )
