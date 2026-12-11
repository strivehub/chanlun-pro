from chanlun import fun
from chanlun.base import Market
from chanlun.db import db
from chanlun.exchange import get_exchange

# 虚拟自选分组"全部"：动态聚合所有分组下的标的（其余分组变动自动跟随），
# 不落库、不可删除/改名/清空/导入导出，禁止直接对它增删标的
ZX_GROUP_ALL = "全部"


class ZiXuan:
    """
    自选池功能
    """

    def __init__(self, market_type, user_id: int = 0):
        """
        初始化
        :param user_id: 所属用户 id（0 表示无主数据，仅用于后台任务）
        """
        self.market_type = market_type
        self.user_id = user_id
        self.zixuan_list = self.get_zx_groups()

        self.zx_names = [_zx["name"] for _zx in self.zixuan_list]

    def get_zx_groups(self):
        # 获取自选分组（首位固定返回虚拟分组"全部"：聚合所有分组的标的，不落库）
        zx_groups = db.zx_get_groups(self.market_type, user_id=self.user_id)
        if len(zx_groups) == 0:
            db.zx_add_group(self.market_type, "我的关注", user_id=self.user_id)
            zx_groups = db.zx_get_groups(self.market_type, user_id=self.user_id)
        # 虚拟分组"全部"固定首位、无颜色
        return [{"name": ZX_GROUP_ALL, "color": ""}] + [
            {"name": _g.zx_group, "color": _g.zx_color or ""} for _g in zx_groups
        ]

    def add_zx_group(self, zx_group_name):
        if zx_group_name in ["我的关注"]:
            return False
        if zx_group_name in [_z["name"] for _z in self.zixuan_list]:
            return False
        db.zx_add_group(self.market_type, zx_group_name, user_id=self.user_id)
        self.zixuan_list = self.get_zx_groups()
        self.zx_names = [_zx["name"] for _zx in self.zixuan_list]
        return True

    def del_zx_group(self, zx_group_name):
        if zx_group_name in [ZX_GROUP_ALL, "我的关注"]:
            return False
        self.clear_zx_stocks(zx_group_name)
        db.zx_del_group(self.market_type, zx_group_name, user_id=self.user_id)
        self.zixuan_list = self.get_zx_groups()
        self.zx_names = [_zx["name"] for _zx in self.zixuan_list]
        return True

    def rename_zx_group(self, zx_group_name, new_zx_group_name):
        """
        重命名自选分组（默认组不允许重命名，新名称不允许与现有组重名）
        """
        if zx_group_name in [ZX_GROUP_ALL, "我的关注"]:
            return False
        if zx_group_name not in self.zx_names:
            return False
        if new_zx_group_name == zx_group_name:
            return True
        if new_zx_group_name in [_z["name"] for _z in self.zixuan_list]:
            return False
        db.zx_rename_group(
            self.market_type, zx_group_name, new_zx_group_name, user_id=self.user_id
        )
        self.zixuan_list = self.get_zx_groups()
        self.zx_names = [_zx["name"] for _zx in self.zixuan_list]
        return True

    def set_zx_group_color(self, zx_group_name, color):
        """
        设置自选分组颜色（仅影响组名显示；虚拟分组"全部"不允许设置）
        """
        if zx_group_name in [ZX_GROUP_ALL]:
            return False
        if zx_group_name not in self.zx_names:
            return False
        db.zx_update_group_color(
            self.market_type, zx_group_name, color or "", user_id=self.user_id
        )
        self.zixuan_list = self.get_zx_groups()
        return True

    def move_zx_group(self, zx_group_name, direction):
        """
        上移/下移自选分组（调整显示顺序；虚拟分组"全部"不允许移动）
        direction: "up" / "down"
        """
        if zx_group_name in [ZX_GROUP_ALL]:
            return False
        if zx_group_name not in self.zx_names:
            return False
        if direction not in ["up", "down"]:
            return False
        db.zx_move_group(
            self.market_type, zx_group_name, direction, user_id=self.user_id
        )
        self.zixuan_list = self.get_zx_groups()
        self.zx_names = [_zx["name"] for _zx in self.zixuan_list]
        return True

    def reorder_zx_groups(self, group_names):
        """
        按给定组名顺序全量重排显示顺序（拖拽/置顶/置底后的提交接口）。
        group_names 须为现有真实分组的完整列表（不含虚拟分组"全部"）。
        """
        if ZX_GROUP_ALL in group_names:
            return False
        if set(group_names) != set(self.zx_names) - {ZX_GROUP_ALL}:
            return False
        db.zx_reorder_groups(
            self.market_type, list(group_names), user_id=self.user_id
        )
        self.zixuan_list = self.get_zx_groups()
        self.zx_names = [_zx["name"] for _zx in self.zixuan_list]
        return True

    def query_all_zs_stocks(self):
        """
        查询自选分组下所有的代码信息（虚拟分组"全部"是聚合视图，不重复列出）
        """
        return [
            {"zx_name": zx_name, "stocks": self.zx_stocks(zx_name)}
            for zx_name in self.zx_names
            if zx_name != ZX_GROUP_ALL
        ]

    def zx_stocks(self, zx_group) -> list[dict[str, str]]:
        """
        根据自选名称，获取其中的 代码列表。
        "全部" 为虚拟分组：聚合其余所有分组下的标的（按代码去重，
        其余分组增删时自动跟随），每条附带 groups 字段标注所在分组。
        """
        if zx_group == ZX_GROUP_ALL:
            stocks: dict[str, dict] = {}
            for _zx_name in self.zx_names:
                if _zx_name == ZX_GROUP_ALL:
                    continue
                for _s in self.zx_stocks(_zx_name):
                    if _s["code"] in stocks:
                        # 已有：补全空名称，记录多分组归属
                        if not stocks[_s["code"]]["name"] and _s["name"]:
                            stocks[_s["code"]]["name"] = _s["name"]
                        if _zx_name not in stocks[_s["code"]]["groups"]:
                            stocks[_s["code"]]["groups"].append(_zx_name)
                        continue
                    _info = dict(_s)
                    _info["groups"] = [_zx_name]
                    stocks[_s["code"]] = _info
            return list(stocks.values())
        if zx_group not in self.zx_names:
            return []
        stocks = db.zx_get_group_stocks(self.market_type, zx_group, user_id=self.user_id)
        return [
            {
                "code": _stock.stock_code,
                "name": _stock.stock_name,
                "color": _stock.stock_color,
                "memo": _stock.stock_memo,
                "memo_created": (
                    _stock.memo_created_dt.strftime("%Y-%m-%d %H:%M")
                    if _stock.memo_created_dt
                    else ""
                ),
                "memo_updated": (
                    _stock.memo_updated_dt.strftime("%Y-%m-%d %H:%M")
                    if _stock.memo_updated_dt
                    else ""
                ),
                "add_datetime": _stock.add_datetime,
            }
            for _stock in stocks
        ]

    def add_stock(
        self, zx_group: str, code: str, name: str, location="bottom", color="", memo=""
    ):
        """
        添加自选

        #ff5722  红色
        #ffb800  橙色
        #16baaa  绿色
        #1e9fff  蓝色
        #a233c6  紫色
        #778899  灰色

        """
        if zx_group == ZX_GROUP_ALL:
            # "全部" 为虚拟聚合分组，不允许直接添加标的（加到具体分组后自动出现）
            return False
        if zx_group not in self.zx_names:
            return False
        # 如果名称为空，则自动进行获取
        if name is None or name == "" or name == "undefined":
            try:
                ex = get_exchange(Market(self.market_type))
                stock_info = ex.stock_info(code)
                name = stock_info["name"]
            except Exception:
                pass
        db.zx_add_group_stock(
            self.market_type,
            zx_group,
            code,
            name,
            memo,
            color,
            location,
            user_id=self.user_id,
        )
        return True

    def del_stock(self, zx_group, code):
        """
        删除自选中的代码（虚拟分组"全部"不可操作，需到具体分组中删除）
        """
        if zx_group == ZX_GROUP_ALL:
            return False
        db.zx_del_group_stock(self.market_type, zx_group, code, user_id=self.user_id)
        # 级联擦除：删标的后该标的的全部备注 AI 分析记录（含自增强历史）一并删除。
        # 但若该标的仍存在于其他分组，AI 分析记录跨组共享（查询按 code 不分组），
        # 保留记录避免影响其他分组的历史查看；仅当标的不再属于任何分组时才擦除。
        rest_groups = [_g["zx_name"] for _g in self.query_code_zx_names(code)]
        if not rest_groups:
            try:
                from chanlun.tools.ai_memo import delete_memo_all_group_analyses

                delete_memo_all_group_analyses(
                    self.market_type, code, user_id=self.user_id
                )
            except Exception as e:  # noqa: BLE001
                fun.get_logger().error(f"删除备注AI分析记录失败 {code}：{e}")
        return True

    def color_stock(self, zx_group, code, color):
        """
        给指定的代码加上颜色
        """
        if zx_group == ZX_GROUP_ALL:
            return False
        db.zx_update_stock_color(
            self.market_type, zx_group, code, color, user_id=self.user_id
        )
        return True

    def rename_stock(self, zx_group, code, rename):
        """
        修改指定代码的自选名称
        """
        if zx_group == ZX_GROUP_ALL:
            return False
        db.zx_update_stock_name(
            self.market_type, zx_group, code, rename, user_id=self.user_id
        )
        return True

    def memo_stock(self, zx_group, code, memo):
        """
        修改指定代码的备注；备注全组同步：无论在哪个分组（含虚拟分组"全部"）
        保存备注，均写入该代码实际所在的各个分组，保持各分组备注一致
        """
        groups = [_g["zx_name"] for _g in self.query_code_zx_names(code)]
        if zx_group != ZX_GROUP_ALL and zx_group not in groups:
            groups.append(zx_group)
        if not groups:
            return False
        for _g in groups:
            db.zx_update_stock_memo(
            self.market_type, _g, code, memo, user_id=self.user_id
        )
        return True

    def sort_top_stock(self, zx_group, code):
        """
        将股票排在最上面
        """
        if zx_group == ZX_GROUP_ALL:
            return False
        db.zx_stock_sort_top(self.market_type, zx_group, code, user_id=self.user_id)
        return True

    def sort_bottom_stock(self, zx_group, code):
        """
        将股票排在最下面
        """
        if zx_group == ZX_GROUP_ALL:
            return False
        db.zx_stock_sort_bottom(
            self.market_type, zx_group, code, user_id=self.user_id
        )
        return True

    def clear_zx_stocks(self, zx_group):
        """
        清空自选组内的股票；清空后不再属于任何分组的标的，
        其备注 AI 分析记录一并擦除（跨组共享记录须按标的整清）
        """
        if zx_group == ZX_GROUP_ALL:
            return False
        codes = [_s["code"] for _s in self.zx_stocks(zx_group)]
        db.zx_clear_by_group(self.market_type, zx_group, user_id=self.user_id)
        try:
            from chanlun.tools.ai_memo import delete_memo_all_group_analyses

            for code in codes:
                rest = [_g["zx_name"] for _g in self.query_code_zx_names(code)]
                if not rest:
                    delete_memo_all_group_analyses(
                        self.market_type, code, user_id=self.user_id
                    )
        except Exception as e:  # noqa: BLE001
            fun.get_logger().error(f"清空分组删除备注AI分析记录失败：{e}")
        return True

    def query_code_zx_names(self, code):
        """
        查询代码所在的自选分组
        """
        exists_group = db.zx_query_group_by_code(self.market_type, code, user_id=self.user_id)
        res_zx_group = [
            {
                "zx_name": _g["name"],
                "code": code,
                "exists": 1 if _g["name"] in exists_group else 0,
            }
            for _g in self.zixuan_list
            if _g["name"] != ZX_GROUP_ALL
        ]
        return res_zx_group


if __name__ == "__main__":
    zx = ZiXuan("currency")
    zx.add_stock("我的关注", "LTC/USDT", None)
