import datetime
import json
import re
import time
import warnings

import numpy as np
import pandas as pd
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    func,
    inspect,
    or_,
    text,
)
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from sqlalchemy.pool import QueuePool

from chanlun import config, fun
from chanlun.base import Market
from chanlun.config import get_data_path

warnings.filterwarnings("ignore")

# https://docs.sqlalchemy.org/en/20/core/types.html

Base = declarative_base()

# ----------------------------------------------------------------------
# TradingView 独立存储（布局与绘图分离）常量与工具
# ----------------------------------------------------------------------

# 存储身份：单用户应用沿用历史前端写死的 user_id
TV_STORAGE_USER_ID = 999
# 模板类数据统一写入的 client_id（仅作冗余，读路径只按 user_id 过滤）
TV_STORAGE_CLIENT_ID = "chanlun_pro"
# 绘图条目类型
TV_STORAGE_ITEM_SOURCE = "source"
TV_STORAGE_ITEM_GROUP = "group"
# SharingMode.GloballyShared 的数值（NotShared=0 / SharedInLayout=1 / GloballyShared=2）
TV_STORAGE_SHARING_GLOBAL = 2
# 判定旧布局 content 中是否含“真正的绘图 source 类型”。
# 旧 content 里 chartProperties.axisLineToolLabelBackgroundColor* 也会命中裸子串
# LineTool，因此不能用 `"LineTool" in content`；历史布局 content 可能被二次序列化，
# 引号可能带反斜杠（\"type\":\"LineToolTrendLine\"），正则需同时兼容。
LEGACY_DRAWING_PATTERN = re.compile(r'\\?"type\\?"\s*:\s*\\?"LineTool')


def _tv_storage_content_text(content) -> str:
    """模板 content 统一转字符串：str 原样、None -> ""、其它 json 序列化"""
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def _tv_storage_clean_symbol(symbol):
    """空字符串归一为 None（数据库存 NULL）"""
    if symbol is None:
        return None
    symbol = str(symbol).strip()
    return symbol or None


def _tv_storage_decode_state(state):
    """绘图条目 state 反序列化，异常时原样返回"""
    try:
        return json.loads(state)
    except (TypeError, ValueError):
        return state


# cl_tv_charts 需要幂等补齐的列（MySQL / SQLite 分别给出 DDL）
TV_STORAGE_CHART_LEGACY_COLUMNS = ("drawings_migrated", "legacy_content")
_MYSQL_CHART_LEGACY_DDL = {
    "drawings_migrated": (
        "ALTER TABLE `cl_tv_charts` ADD COLUMN `drawings_migrated` TINYINT(1) "
        "NOT NULL DEFAULT 0 COMMENT '是否已按独立存储（绘图分离）模式保存过'"
    ),
    "legacy_content": (
        "ALTER TABLE `cl_tv_charts` ADD COLUMN `legacy_content` TEXT NULL "
        "COMMENT '迁移前布局 content 的一次性备份'"
    ),
}
_SQLITE_CHART_LEGACY_DDL = {
    "drawings_migrated": (
        "ALTER TABLE cl_tv_charts ADD COLUMN drawings_migrated "
        "BOOLEAN NOT NULL DEFAULT 0"
    ),
    "legacy_content": "ALTER TABLE cl_tv_charts ADD COLUMN legacy_content TEXT",
}


def migrate_tv_storage_schema(engine) -> list:
    """幂等补齐 cl_tv_charts 的独立存储迁移列，返回本次实际执行的列名。

    create_all 不会为已存在的表补列，因此这里检查现有列后按需 ALTER。
    MySQL 与 SQLite 均可重复执行；已存在列直接跳过。
    """
    inspector = inspect(engine)
    if not inspector.has_table("cl_tv_charts"):
        return []

    existing = {col["name"] for col in inspector.get_columns("cl_tv_charts")}
    if engine.dialect.name == "mysql":
        ddl_map = _MYSQL_CHART_LEGACY_DDL
    else:
        ddl_map = _SQLITE_CHART_LEGACY_DDL

    executed = []
    with engine.begin() as conn:
        for column_name in TV_STORAGE_CHART_LEGACY_COLUMNS:
            if column_name in existing:
                continue
            conn.execute(text(ddl_map[column_name]))
            executed.append(column_name)
    return executed


# cl_backtest_tasks 风控配置列（MySQL / SQLite 分别给出 DDL；NULL 表示未启用）
_BACKTEST_TASK_RISK_COLUMNS = ("stop_loss_pct", "take_profit_pct", "max_hold_days")
_MYSQL_BT_RISK_DDL = {
    "stop_loss_pct": (
        "ALTER TABLE `cl_backtest_tasks` ADD COLUMN `stop_loss_pct` FLOAT NULL "
        "COMMENT '任务级止损百分比(%)，NULL不启用'"
    ),
    "take_profit_pct": (
        "ALTER TABLE `cl_backtest_tasks` ADD COLUMN `take_profit_pct` FLOAT NULL "
        "COMMENT '任务级止盈百分比(%)，NULL不启用'"
    ),
    "max_hold_days": (
        "ALTER TABLE `cl_backtest_tasks` ADD COLUMN `max_hold_days` INT NULL "
        "COMMENT '最长持仓自然日数，NULL不启用'"
    ),
}
_SQLITE_BT_RISK_DDL = {
    "stop_loss_pct": "ALTER TABLE cl_backtest_tasks ADD COLUMN stop_loss_pct FLOAT",
    "take_profit_pct": "ALTER TABLE cl_backtest_tasks ADD COLUMN take_profit_pct FLOAT",
    "max_hold_days": "ALTER TABLE cl_backtest_tasks ADD COLUMN max_hold_days INT",
}


def migrate_backtest_task_schema(engine) -> list:
    """幂等补齐 cl_backtest_tasks 的风控配置列，返回本次实际执行的列名。

    create_all 不会为已存在的表补列，因此这里检查现有列后按需 ALTER。
    MySQL 与 SQLite 均可重复执行；已存在列直接跳过。
    """
    inspector = inspect(engine)
    if not inspector.has_table("cl_backtest_tasks"):
        return []

    existing = {col["name"] for col in inspector.get_columns("cl_backtest_tasks")}
    if engine.dialect.name == "mysql":
        ddl_map = _MYSQL_BT_RISK_DDL
    else:
        ddl_map = _SQLITE_BT_RISK_DDL

    executed = []
    with engine.begin() as conn:
        for column_name in _BACKTEST_TASK_RISK_COLUMNS:
            if column_name in existing:
                continue
            conn.execute(text(ddl_map[column_name]))
            executed.append(column_name)
    return executed


# 回测记录/任务 per-user 改造：补 user_id 列 + 存量数据一次性归 admin
# （cl_backtest_trades 经 record_id 间接归属，无需补列）
_BACKTEST_USER_TABLES = ("cl_backtest_records", "cl_backtest_tasks")


def migrate_backtest_user_scoping(engine) -> dict:
    """
    回测数据归户迁移（启动时执行，幂等）：

    1. 补齐 cl_backtest_records / cl_backtest_tasks 的 user_id 列
       （MySQL/SQLite 双方言，已存在则跳过）
    2. 首次执行时（cl_cache 无 'backtest_user_migrated' 标记）：
       存量 user_id=0 的行全部归 admin；写入标记绝不重复迁移
    """
    result = {"columns_added": [], "data_migrated": False}

    # 补列（inspector 独立连接，严禁混入写会话——SQLite 单连接池回滚坑）
    with engine.connect() as _conn:
        _insp = inspect(_conn)
        for table_name in _BACKTEST_USER_TABLES:
            if not _insp.has_table(table_name):
                continue
            existing = {c["name"] for c in _insp.get_columns(table_name)}
            if "user_id" in existing:
                continue
            if engine.dialect.name == "mysql":
                ddl = (
                    f"ALTER TABLE `{table_name}` ADD COLUMN `user_id` BIGINT "
                    "NOT NULL DEFAULT 0 COMMENT '所属用户 id'"
                )
            else:
                ddl = f"ALTER TABLE {table_name} ADD COLUMN user_id INTEGER NOT NULL DEFAULT 0"
            with engine.begin() as conn:
                conn.execute(text(ddl))
            result["columns_added"].append(table_name)

    # 标记检查
    with Session(bind=engine) as session:
        marker = (
            session.query(TableByCache)
            .filter(TableByCache.k == "backtest_user_migrated")
            .first()
        )
        if marker is not None:
            return result

    from sqlalchemy.orm import Session as _Session

    # 存量表存在性前置检查（独立连接）
    with engine.connect() as _conn:
        _insp = inspect(_conn)
        _existing = [t for t in _BACKTEST_USER_TABLES if _insp.has_table(t)]

    with _Session(bind=engine) as session:
        admin = session.query(TableByUser).filter(TableByUser.role == "admin").first()
        if admin is None:
            admin_id = 1  # 兜底：无 admin 时归 id=1（migrate_user_scoping 会先建 admin）
        else:
            admin_id = admin.id
        for table_name in _existing:
            session.execute(
                text(f"UPDATE {table_name} SET user_id = :uid WHERE user_id = 0"),
                {"uid": admin_id},
            )
        session.add(
            TableByCache(
                k="backtest_user_migrated",
                v=json.dumps({"admin_id": admin_id}),
                expire=0,
            )
        )
        session.commit()
    result["data_migrated"] = True
    return result


# cl_zixuan_groups 分组增强列（MySQL / SQLite 分别给出 DDL）
_ZX_GROUP_EXT_COLUMNS = ("zx_color", "zx_sort")
_MYSQL_ZX_GROUP_EXT_DDL = {
    "zx_color": (
        "ALTER TABLE `cl_zixuan_groups` ADD COLUMN `zx_color` VARCHAR(20) "
        "NOT NULL DEFAULT '' COMMENT '分组颜色'"
    ),
    "zx_sort": (
        "ALTER TABLE `cl_zixuan_groups` ADD COLUMN `zx_sort` INT "
        "NOT NULL DEFAULT 0 COMMENT '显示顺序'"
    ),
}
_SQLITE_ZX_GROUP_EXT_DDL = {
    "zx_color": (
        "ALTER TABLE cl_zixuan_groups ADD COLUMN zx_color VARCHAR(20) "
        "NOT NULL DEFAULT ''"
    ),
    "zx_sort": (
        "ALTER TABLE cl_zixuan_groups ADD COLUMN zx_sort INTEGER NOT NULL DEFAULT 0"
    ),
}


def migrate_zx_group_schema(engine) -> list:
    """幂等补齐 cl_zixuan_groups 的分组颜色/排序列，返回本次实际执行的列名。

    create_all 不会为已存在的表补列，因此这里检查现有列后按需 ALTER。
    补列后对 zx_sort 全为默认值的存量行按 add_dt 顺序回填 1..n（仅一次），
    使 MOVE 交换排序值的语义成立。MySQL 与 SQLite 均可重复执行。
    """
    inspector = inspect(engine)
    if not inspector.has_table("cl_zixuan_groups"):
        return []

    existing = {col["name"] for col in inspector.get_columns("cl_zixuan_groups")}
    if engine.dialect.name == "mysql":
        ddl_map = _MYSQL_ZX_GROUP_EXT_DDL
    else:
        ddl_map = _SQLITE_ZX_GROUP_EXT_DDL

    executed = []
    with engine.begin() as conn:
        for column_name in _ZX_GROUP_EXT_COLUMNS:
            if column_name in existing:
                continue
            conn.execute(text(ddl_map[column_name]))
            executed.append(column_name)

    # 回填排序值：所有组的 zx_sort 均为默认 0 时，按 add_dt 顺序赋 1..n
    # （新增组时会显式分配递增值，因此只需在迁移刚补列后执行一次）
    with Session(bind=engine) as session:
        rows = session.query(TableByZxGroup).order_by(TableByZxGroup.add_dt.asc()).all()
        if rows and all(_r.zx_sort == 0 for _r in rows):
            for _i, _r in enumerate(rows, start=1):
                _r.zx_sort = _i
            session.commit()
    return executed


# cl_zixuan_watchlist 备注时间戳列（MySQL / SQLite 分别给出 DDL）
_ZX_WATCHLIST_MEMO_TS_COLUMNS = ("memo_created_dt", "memo_updated_dt")
_MYSQL_ZX_WATCHLIST_MEMO_TS_DDL = {
    "memo_created_dt": (
        "ALTER TABLE `cl_zixuan_watchlist` ADD COLUMN `memo_created_dt` DATETIME NULL "
        "COMMENT '备注创建时间'"
    ),
    "memo_updated_dt": (
        "ALTER TABLE `cl_zixuan_watchlist` ADD COLUMN `memo_updated_dt` DATETIME NULL "
        "COMMENT '备注更新时间'"
    ),
}
_SQLITE_ZX_WATCHLIST_MEMO_TS_DDL = {
    "memo_created_dt": "ALTER TABLE cl_zixuan_watchlist ADD COLUMN memo_created_dt DATETIME",
    "memo_updated_dt": "ALTER TABLE cl_zixuan_watchlist ADD COLUMN memo_updated_dt DATETIME",
}


def migrate_zixuan_watchlist_schema(engine) -> list:
    """幂等补齐 cl_zixuan_watchlist 的备注时间戳列，返回本次实际执行的列名。"""
    inspector = inspect(engine)
    if not inspector.has_table("cl_zixuan_watchlist"):
        return []

    existing = {col["name"] for col in inspector.get_columns("cl_zixuan_watchlist")}
    if engine.dialect.name == "mysql":
        ddl_map = _MYSQL_ZX_WATCHLIST_MEMO_TS_DDL
    else:
        ddl_map = _SQLITE_ZX_WATCHLIST_MEMO_TS_DDL

    executed = []
    with engine.begin() as conn:
        for column_name in _ZX_WATCHLIST_MEMO_TS_COLUMNS:
            if column_name in existing:
                continue
            conn.execute(text(ddl_map[column_name]))
            executed.append(column_name)
    return executed


_AI_PREDICTION_VERIFY_COLUMNS = (
    "verified",
    "verify_result",
    "expiry_dt",
    "verify_dt",
)

_MYSQL_AI_PREDICTION_VERIFY_DDL = {
    "verified": (
        "ALTER TABLE `cl_ai_predictions` ADD COLUMN `verified` VARCHAR(20) NULL "
        "COMMENT '校准状态：pending=未决 done=已校准'"
    ),
    "verify_result": (
        "ALTER TABLE `cl_ai_predictions` ADD COLUMN `verify_result` TEXT NULL "
        "COMMENT '校准明细 JSON'"
    ),
    "expiry_dt": (
        "ALTER TABLE `cl_ai_predictions` ADD COLUMN `expiry_dt` DATETIME NULL "
        "COMMENT '预测失效时间'"
    ),
    "verify_dt": (
        "ALTER TABLE `cl_ai_predictions` ADD COLUMN `verify_dt` DATETIME NULL "
        "COMMENT '校准时间'"
    ),
}

_SQLITE_AI_PREDICTION_VERIFY_DDL = {
    "verified": "ALTER TABLE cl_ai_predictions ADD COLUMN verified VARCHAR(20)",
    "verify_result": "ALTER TABLE cl_ai_predictions ADD COLUMN verify_result TEXT",
    "expiry_dt": "ALTER TABLE cl_ai_predictions ADD COLUMN expiry_dt DATETIME",
    "verify_dt": "ALTER TABLE cl_ai_predictions ADD COLUMN verify_dt DATETIME",
}


def migrate_ai_prediction_schema(engine) -> list:
    """幂等补齐 cl_ai_predictions 的校准对账列，返回本次实际执行的列名。"""
    inspector = inspect(engine)
    if not inspector.has_table("cl_ai_predictions"):
        return []

    existing = {col["name"] for col in inspector.get_columns("cl_ai_predictions")}
    if engine.dialect.name == "mysql":
        ddl_map = _MYSQL_AI_PREDICTION_VERIFY_DDL
    else:
        ddl_map = _SQLITE_AI_PREDICTION_VERIFY_DDL

    executed = []
    with engine.begin() as conn:
        for column_name in _AI_PREDICTION_VERIFY_COLUMNS:
            if column_name in existing:
                continue
            conn.execute(text(ddl_map[column_name]))
            executed.append(column_name)
    return executed


# ---------- 多用户改造：user_id 列 + 一次性数据归户迁移 ----------

# 需要补 user_id 列的 per-user 数据表（TV 4 表建表即含 user_id，无需补列）
_USER_SCOPED_TABLES = (
    "cl_zixuan_groups",
    "cl_zixuan_watchlist",
    "cl_alert_task",
    "cl_alert_record",
    "cl_order",
    "cl_tv_marks",
    "cl_tv_marks_price",
    "cl_ai_analyses",
    "cl_ai_predictions",
    "cl_ai_memo_analyses",
)


def migrate_zx_group_user_pk(engine) -> bool:
    """
    幂等重建 cl_zixuan_groups：主键从 (market, zx_group) 扩为
    (market, zx_group, user_id)，并删除旧的 market+zx_group 唯一约束。

    SQLite/MySQL 均不支持直接修改主键，需建新表 -> 拷数据 -> 换名。
    返回 True 表示本次执行了重建。
    """
    inspector = inspect(engine)
    if not inspector.has_table("cl_zixuan_groups"):
        return False
    pk_cols = set(inspector.get_pk_constraint("cl_zixuan_groups").get("mapped_columns", []))
    if "user_id" in pk_cols:
        return False

    _SQLITE_DDL = (
        "CREATE TABLE cl_zixuan_groups_new ("
        "market VARCHAR(20) NOT NULL, "
        "zx_group VARCHAR(20) NOT NULL, "
        "add_dt DATETIME, "
        "zx_color VARCHAR(20), "
        "zx_sort INTEGER, "
        "user_id INTEGER NOT NULL, "
        "PRIMARY KEY (market, zx_group, user_id))"
    )
    _MYSQL_DDL = (
        "CREATE TABLE `cl_zixuan_groups_new` ("
        "`market` VARCHAR(20) NOT NULL, "
        "`zx_group` VARCHAR(20) NOT NULL, "
        "`add_dt` DATETIME NULL, "
        "`zx_color` VARCHAR(20) NULL, "
        "`zx_sort` INTEGER NULL, "
        "`user_id` INTEGER NOT NULL, "
        "PRIMARY KEY (`market`, `zx_group`, `user_id`)"
        ") COLLATE=utf8mb4_general_ci"
    )
    is_mysql = engine.dialect.name == "mysql"
    ddl = _MYSQL_DDL if is_mysql else _SQLITE_DDL
    with engine.begin() as conn:
        conn.execute(text(ddl))
        conn.execute(
            text(
                "INSERT INTO cl_zixuan_groups_new "
                "(market, zx_group, add_dt, zx_color, zx_sort, user_id) "
                "SELECT market, zx_group, add_dt, zx_color, zx_sort, user_id "
                "FROM cl_zixuan_groups"
            )
        )
        conn.execute(text("DROP TABLE cl_zixuan_groups"))
        conn.execute(text("ALTER TABLE cl_zixuan_groups_new RENAME TO cl_zixuan_groups"))
    return True


def migrate_user_scoped_columns(engine) -> list:
    """幂等为 per-user 历史表补 user_id 列（MySQL/SQLite 双方言），返回本次补列的表名。"""
    inspector = inspect(engine)
    executed = []
    with engine.begin() as conn:
        for table_name in _USER_SCOPED_TABLES:
            if not inspector.has_table(table_name):
                continue  # 表未建（新库由 create_all 建全列）
            existing = {col["name"] for col in inspector.get_columns(table_name)}
            if "user_id" in existing:
                continue
            if engine.dialect.name == "mysql":
                conn.execute(
                    text(
                        f"ALTER TABLE `{table_name}` ADD COLUMN `user_id` BIGINT "
                        "NOT NULL DEFAULT 0 COMMENT '所属用户 id'"
                    )
                )
            else:
                conn.execute(
                    text(
                        f"ALTER TABLE {table_name} ADD COLUMN user_id INTEGER "
                        "NOT NULL DEFAULT 0"
                    )
                )
            executed.append(table_name)
    return executed


def migrate_user_scoping(engine) -> dict:
    """
    多用户模式一次性数据归户迁移（启动时执行，幂等）：

    1. 补齐 per-user 表 user_id 列（migrate_user_scoped_columns）
    2. 首次执行时（cl_cache 无 'user_migrated' 标记）：
       a. 若用户表为空，用 config.LOGIN_PWD 创建 admin（为空则用默认密码 admin123）
       b. 历史数据（user_id=0 的行）全部归 admin；
          TV 存储表 user_id=999 的行同样归 admin
       c. 写入 'user_migrated' 标记——后续启动直接跳过，绝不重复迁移
    """
    result = {"columns_added": migrate_user_scoped_columns(engine), "data_migrated": False}

    # 标记检查（直接查表，避免与 DB 实例的 cache 方法形成循环依赖）
    with Session(bind=engine) as session:
        marker = (
            session.query(TableByCache)
            .filter(TableByCache.k == "user_migrated")
            .first()
        )
        if marker is not None:
            return result

    from werkzeug.security import generate_password_hash

    # 表存在性检查全部前置到独立连接（用后即关），
    # 严禁在写会话进行中调用 inspect(engine)：
    # 内存 SQLite 走 SingletonThreadPool，多个 checkout 共享同一底层连接，
    # inspector 连接归还时的 pool reset 会把写会话进行中的事务回滚
    # （现象：admin 插入/UPDATE 静默丢失，仅最后一段写入存活）
    from sqlalchemy.orm import Session as _Session

    _TV_STORAGE_TABLES = (
        "cl_tv_charts",
        "cl_tv_drawing_items",
        "cl_tv_drawing_templates",
        "cl_tv_chart_templates",
    )
    with engine.connect() as _conn:
        _insp = inspect(_conn)
        _scoped_existing = [
            t for t in _USER_SCOPED_TABLES if _insp.has_table(t)
        ]
        _tv_existing = [t for t in _TV_STORAGE_TABLES if _insp.has_table(t)]

    now = datetime.datetime.now()
    with _Session(bind=engine) as session:
        admin = (
            session.query(TableByUser).filter(TableByUser.role == "admin").first()
        )
        if admin is None:
            # 首启建 admin：初始密码取 config.LOGIN_PWD，为空用 admin123
            init_pwd = (getattr(config, "LOGIN_PWD", "") or "").strip() or "admin123"
            admin = TableByUser(
                username="admin",
                pwd_hash=generate_password_hash(init_pwd),
                role="admin",
                level="plus_vip",
                is_active=True,
                token_quota=0,
                max_login_ips=3,
                created_dt=now,
                start_dt=now,
            )
            session.add(admin)
            session.flush()  # 取 admin.id
        admin_id = admin.id

        # 历史数据归户：per-user 表 user_id=0 → admin
        for table_name in _scoped_existing:
            session.execute(
                text(f"UPDATE {table_name} SET user_id = :uid WHERE user_id = 0"),
                {"uid": admin_id},
            )
        # TV 存储：逻辑用户 999 → admin（4 张表已含 user_id 列）
        for tv_table in _tv_existing:
            session.execute(
                text(f"UPDATE {tv_table} SET user_id = :uid WHERE user_id = 999"),
                {"uid": admin_id},
            )

        # 写防重跑标记
        session.add(
            TableByCache(k="user_migrated", v=json.dumps({"admin_id": admin_id}), expire=0)
        )
        session.commit()
    result["data_migrated"] = True
    return result



class TableByCache(Base):
    # 各种乱七八杂的信息
    __tablename__ = "cl_cache"
    k = Column(String(100), unique=True, primary_key=True)  # 唯一值
    v = Column(Text, comment="存储内容")  # 存储内容
    expire = Column(
        Integer, default=0, comment="过期时间戳，0为永不过期"
    )  # 过期时间戳，0为永不过期
    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByUser(Base):
    # 用户表（多用户模式：admin 建号制，无自助注册）
    __tablename__ = "cl_users"
    __table_args__ = (
        UniqueConstraint("username", name="table_user_username_unique"),
        {"mysql_collate": "utf8mb4_general_ci"},
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(50), comment="用户名")
    pwd_hash = Column(String(255), comment="密码哈希（werkzeug PBKDF2，不存明文）")
    role = Column(String(20), default="user", comment="角色：admin/user")
    level = Column(String(20), default="free", comment="等级：free/vip/plus_vip")
    is_active = Column(Boolean, default=True, comment="是否启用")
    token_quota = Column(BigInteger, default=0, comment="token 自然月额度（plus_vip）")
    max_login_ips = Column(Integer, default=3, comment="允许的最大不同登录 IP 数")
    created_dt = Column(DateTime, comment="创建时间")
    start_dt = Column(DateTime, comment="开通时间")
    expiry_dt = Column(DateTime, comment="到期时间（free 为开通+7天，包月为+30天）")


class TableByUserLog(Base):
    # 用户操作日志（登录/AI 调用/管理员操作等，页面可按关键字筛选）
    __tablename__ = "cl_user_logs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, comment="用户 id")
    username = Column(String(50), comment="用户名（冗余，用户删除后仍可追溯）")
    action = Column(String(40), comment="动作：login/login_denied/logout/ai_call/admin_op 等")
    detail = Column(Text, comment="明细")
    ip = Column(String(64), comment="来源 IP")
    dt = Column(DateTime, comment="时间")
    __table_args__ = (
        Index("table_user_log_user_dt_index", "user_id", "dt"),
        Index("table_user_log_action_dt_index", "action", "dt"),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


class TableByTokenUsage(Base):
    # token 用量流水（每次 AI 调用成功后落一行；vip 按行数计日次数，plus_vip 按 tokens 计月额度）
    __tablename__ = "cl_token_usage"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, comment="用户 id")
    biz_type = Column(String(20), comment="业务类型：analyse/predict/memo")
    model = Column(String(100), comment="调用模型")
    prompt_tokens = Column(Integer, default=0, comment="输入 token")
    completion_tokens = Column(Integer, default=0, comment="输出 token")
    total_tokens = Column(Integer, default=0, comment="总 token")
    dt = Column(DateTime, comment="调用时间")
    __table_args__ = (
        Index("table_token_usage_user_dt_index", "user_id", "dt"),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


class TableByLoginSession(Base):
    # 服务端登录会话登记（session 安全加强：闲置/绝对超时、单点登录、踢下线判定依赖此表）
    __tablename__ = "cl_login_sessions"
    session_id = Column(String(64), primary_key=True, comment="会话 id（随机 token）")
    user_id = Column(Integer, comment="用户 id")
    username = Column(String(50), comment="用户名（冗余，用户删除后仍可追溯）")
    ip = Column(String(64), comment="登录来源 IP")
    created_dt = Column(DateTime, comment="会话创建时间（绝对超时起点）")
    last_active_dt = Column(DateTime, comment="最后活跃时间（闲置超时滑动窗口）")
    __table_args__ = (
        Index("table_login_session_user_index", "user_id"),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


class TableByZxGroup(Base):
    # 自选组列表
    __tablename__ = "cl_zixuan_groups"
    market = Column(String(20), primary_key=True, comment="市场")
    zx_group = Column(String(20), primary_key=True, comment="自选组名称")
    add_dt = Column(DateTime, comment="添加时间")
    zx_color = Column(String(20), default="", comment="分组颜色")
    zx_sort = Column(Integer, default=0, comment="显示顺序")
    # user_id 加入主键：同一市场下不同用户可存在同名分组（各自的"我的关注"）
    user_id = Column(
        Integer, primary_key=True, default=0, comment="所属用户 id（多用户数据隔离）"
    )
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByZixuan(Base):
    # 自选表
    __tablename__ = "cl_zixuan_watchlist"
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")  # 市场
    zx_group = Column(String(20), comment="自选组")  # 自选组
    stock_code = Column(String(20), comment="标的代码")  # 标的代码
    stock_name = Column(String(100), comment="标的名称")  # 标的名称
    position = Column(Integer, comment="位置")  # 位置
    add_datetime = Column(DateTime, comment="添加时间")  # 添加时间
    stock_color = Column(String(20), comment="自选颜色")  # 自选颜色
    stock_memo = Column(Text, comment="附加信息")  # 附加信息（模板骨架为长文本）
    memo_created_dt = Column(DateTime, comment="备注创建时间")  # 备注创建时间
    memo_updated_dt = Column(DateTime, comment="备注更新时间")  # 备注更新时间
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")
    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByAlertTask(Base):
    # 提醒任务
    __tablename__ = "cl_alert_task"
    __table_args__ = (
        UniqueConstraint("market", "task_name", name="table_market_task_name_unique"),
    )
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")  # 市场
    task_name = Column(String(100), comment="任务名称")  # 任务名称
    zx_group = Column(String(20), comment="自选组")  # 自选组
    frequency = Column(String(20), comment="检查周期")  # 检查周期
    interval_minutes = Column(Integer, comment="检查间隔分钟")  # 检查间隔分钟
    check_bi_type = Column(String(20), comment="检查笔的类型")  # 检查笔的类型
    check_bi_beichi = Column(String(200), comment="检查笔的背驰")  # 检查笔的背驰
    check_bi_mmd = Column(String(200), comment="检查笔的买卖点")  # 检查笔的买卖点
    check_xd_type = Column(String(20), comment="检查线段的类型")  # 检查线段的类型
    check_xd_beichi = Column(String(200), comment="检查线段的背驰")  # 检查线段的背驰
    check_xd_mmd = Column(String(200), comment="检查线段的买卖点")  # 检查线段的买卖点
    check_bi_status = Column(String(50), comment="检查笔的状态")  # 检查笔的状态
    check_idx_ma_info = Column(String(200), comment="检查指数的均线")
    check_idx_macd_info = Column(String(200), comment="检查指数的MACD")
    is_run = Column(Integer, comment="是否运行")  # 是否运行
    is_send_msg = Column(Integer, comment="是否发送消息")  # 是否发送消息
    dt = Column(DateTime, comment="任务添加、修改时间")  # 任务添加、修改时间
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")
    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByAlertRecord(Base):
    # 提醒记录
    __tablename__ = "cl_alert_record"
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")  # 市场
    task_name = Column(String(100), comment="任务名称")  # 任务名称
    stock_code = Column(String(20), comment="标的")  # 标的
    stock_name = Column(String(100), comment="标的名称")  # 标的名称
    frequency = Column(String(10), comment="提醒周期")  # 提醒周期
    line_type = Column(String(5), comment="提醒线段的类型")  # 提醒线段的类型
    alert_msg = Column(Text, comment="提醒消息")  # 提醒消息
    bi_is_done = Column(
        String(10), comment="笔是否完成,如果是指标，则记录上穿或下穿"
    )  # 笔是否完成
    bi_is_td = Column(String(10), comment="笔是否停顿")  # 笔是否停顿
    line_dt = Column(DateTime, comment="提醒线段的开始时间")  # 提醒线段的开始时间
    alert_dt = Column(DateTime, comment="提醒时间")  # 提醒时间
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")
    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByTVMarks(Base):
    # TV 图表的 mark 标记 (在时间轴上的标记)
    __tablename__ = "cl_tv_marks"
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")  # 市场
    stock_code = Column(String(20), comment="标的代码")  # 标的代码
    stock_name = Column(String(100), comment="标的名称")  # 标的名称
    frequency = Column(String(10), default="", comment="展示周期")  # 展示周期
    mark_time = Column(Integer, comment="标签时间戳")  # 标签时间戳
    mark_label = Column(String(2), comment="标签")  # 标签
    mark_tooltip = Column(String(100), comment="提示")  # 提示
    mark_shape = Column(String(20), comment="形状")  # 形状
    mark_color = Column(String(20), comment="颜色")  # 颜色
    dt = Column(DateTime, comment="添加时间")
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")
    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByTVMarksPrice(Base):
    # TV 图表的 mark 标记 (在价格主图的标记)
    __tablename__ = "cl_tv_marks_price"
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")  # 市场
    stock_code = Column(String(20), comment="标的代码")  # 标的代码
    stock_name = Column(String(100), comment="标的名称")  # 标的名称
    frequency = Column(String(10), default="", comment="展示周期")  # 展示周期
    mark_time = Column(Integer, comment="标签时间戳")  # 标签时间戳
    mark_color = Column(String(20), comment="颜色")  # 颜色
    mark_text = Column(String(100), comment="提示")  # 提示
    mark_label = Column(String(2), comment="标签")  # 标签
    mark_label_font_color = Column(String(20), comment="标签字体颜色")  # 标签字体颜色
    mark_min_size = Column(Integer, comment="最小尺寸")  # 最小尺寸
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")

    dt = Column(DateTime, comment="添加时间")
    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByOrder(Base):
    # 订单
    __tablename__ = "cl_order"
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")  # 市场
    stock_code = Column(String(20), comment="标的代码")  # 标的代码
    stock_name = Column(String(100), comment="标的名称")  # 标的名称
    order_type = Column(String(20), comment="订单类型")  # 订单类型
    order_price = Column(Float, comment="订单价格")  # 订单价格
    order_amount = Column(Float, comment="订单数量")  # 订单数量
    order_memo = Column(String(200), comment="订单备注")  # 订单备注
    dt = Column(DateTime, comment="添加时间")  # 添加时间
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")
    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByTVCharts(Base):
    # TV 图表的布局（chart_type='chart'）与指标模板（chart_type='template'）
    __tablename__ = "cl_tv_charts"
    id = Column(Integer, primary_key=True, autoincrement=True, comment="id")
    client_id = Column(String(50), comment="客户端id")
    user_id = Column(Integer, comment="用户id")
    chart_type = Column(String(20), comment="布局类型")
    symbol = Column(String(50), comment="标的")
    resolution = Column(String(20), comment="周期")
    content = Column(Text, comment="布局内容")
    timestamp = Column(Integer, comment="时间戳")
    name = Column(String(50), comment="布局名称")
    drawings_migrated = Column(
        Boolean, default=False, comment="是否已按独立存储（绘图分离）模式保存过"
    )
    legacy_content = Column(
        Text, nullable=True, comment="迁移前布局 content 的一次性备份"
    )
    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByTVDrawingItems(Base):
    # TV 图表的绘图条目（布局与绘图分离存储，按条增量读写）
    __tablename__ = "cl_tv_drawing_items"
    id = Column(Integer, primary_key=True, autoincrement=True, comment="id")
    client_id = Column(String(50), comment="客户端id")
    user_id = Column(Integer, comment="用户id")
    layout_id = Column(String(50), default="", comment="布局id")
    chart_id = Column(Integer, default=0, comment="图表id")
    sharing_mode = Column(Integer, default=0, comment="共享模式 0/1/2")
    item_type = Column(String(16), comment="条目类型 source/group")
    item_id = Column(String(64), comment="条目id")
    symbol = Column(String(64), nullable=True, comment="标的")
    owner_source = Column(String(64), nullable=True, comment="所属绘图源")
    state = Column(Text, comment="绘图状态 JSON")
    updated_at = Column(DateTime, comment="更新时间")
    # 添加配置设置编码
    __table_args__ = (
        UniqueConstraint(
            "client_id",
            "user_id",
            "layout_id",
            "chart_id",
            "sharing_mode",
            "item_type",
            "item_id",
            name="table_tv_drawing_item_unique",
        ),
        Index(
            "table_tv_drawing_items_scope_index",
            "client_id",
            "user_id",
            "layout_id",
            "chart_id",
        ),
        Index(
            "table_tv_drawing_items_global_index",
            "client_id",
            "user_id",
            "sharing_mode",
            "symbol",
        ),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


class TableByTVDrawingTemplates(Base):
    # TV 图表的画图模板
    __tablename__ = "cl_tv_drawing_templates"
    id = Column(Integer, primary_key=True, autoincrement=True, comment="id")
    client_id = Column(String(50), comment="客户端id")
    user_id = Column(Integer, comment="用户id")
    tool = Column(String(50), comment="画图工具名称")
    name = Column(String(100), comment="模板名称")
    content = Column(Text, comment="模板内容")
    updated_at = Column(DateTime, comment="更新时间")
    # 添加配置设置编码
    __table_args__ = (
        UniqueConstraint(
            "user_id", "tool", "name", name="table_tv_drawing_template_unique"
        ),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


class TableByTVChartTemplates(Base):
    # TV 图表的图表模板
    __tablename__ = "cl_tv_chart_templates"
    id = Column(Integer, primary_key=True, autoincrement=True, comment="id")
    client_id = Column(String(50), comment="客户端id")
    user_id = Column(Integer, comment="用户id")
    name = Column(String(100), comment="模板名称")
    content = Column(Text, comment="模板内容（任意 JSON）")
    updated_at = Column(DateTime, comment="更新时间")
    # 添加配置设置编码
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="table_tv_chart_template_unique"),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


class TableByAIAnalyse(Base):
    # AI 分析结果记录
    __tablename__ = "cl_ai_analyses"
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")  # 市场
    stock_code = Column(String(20), comment="标的")  # 标的
    stock_name = Column(String(100), comment="标的名称")  # 标的名称
    frequency = Column(String(10), comment="分析周期")
    dt = Column(DateTime, comment="分析时间")
    model = Column(String(100), comment="分析模型")
    prompt = Column(Text, comment="缠论当下说明")
    msg = Column(Text, comment="分析结果")
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")

    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByAIPrediction(Base):
    # AI 走势预测记录
    __tablename__ = "cl_ai_predictions"
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")
    stock_code = Column(String(20), comment="标的")
    stock_name = Column(String(100), comment="标的名称")
    frequency = Column(String(10), comment="预测周期")
    dt = Column(DateTime, comment="预测时间")
    model = Column(String(100), comment="预测模型")
    prompt = Column(Text, comment="预测提示词")
    msg = Column(Text, comment="预测结论")
    predictions = Column(Text, comment="结构化预测数据 JSON")
    raw_response = Column(Text, comment="AI 原始响应")
    # 校准对账闭环（AI 改造 D 项）：predicted → outcome 留痕
    verified = Column(String(20), comment="校准状态：pending=未决 done=已校准")
    verify_result = Column(Text, comment="校准明细 JSON（各分类 hit/invalid/undecided）")
    expiry_dt = Column(DateTime, comment="预测失效时间（最后预测点时间）")
    verify_dt = Column(DateTime, comment="校准时间")
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")

    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByAIMemoAnalyse(Base):
    # 自选备注 AI 分析记录（含自增强闭环：历史注入 + 日线对账）
    __tablename__ = "cl_ai_memo_analyses"
    id = Column(Integer, primary_key=True, autoincrement=True)
    market = Column(String(20), comment="市场")
    zx_group = Column(String(20), comment="自选组")
    stock_code = Column(String(20), comment="标的")
    stock_name = Column(String(100), comment="标的名称")
    frequencys = Column(String(50), comment="分析周期（逗号分隔，如 w,d,30m）")
    memo = Column(Text, comment="分析时用户备注快照")
    dt = Column(DateTime, comment="分析时间")
    model = Column(String(100), comment="分析模型")
    prompt = Column(Text, comment="分析提示词")
    prompt_version = Column(String(20), comment="提示词版本")
    msg = Column(Text, comment="AI 建议全文（末尾含 JSON 决策块，留痕用）")
    decision = Column(String(20), comment="结构化决策：buy/hold/reduce/sell/wait")
    direction = Column(String(20), comment="结构化方向：up/down/range")
    entry = Column(Float, comment="建议入场价")
    stop_loss = Column(Float, comment="建议止损价")
    target = Column(Float, comment="建议目标价")
    # 自增强对账（日线 K 线基准：止损打穿→invalid / 目标达到→hit）
    verified = Column(String(20), comment="校准状态：pending=未决 done=已校准")
    verify_result = Column(String(20), comment="对账结论：hit/invalid/undecided")
    verify_dt = Column(DateTime, comment="校准时间")
    user_id = Column(Integer, default=0, comment="所属用户 id（多用户数据隔离）")

    # 添加配置设置编码
    __table_args__ = {"mysql_collate": "utf8mb4_general_ci"}


class TableByBacktestRecord(Base):
    # 回测学习记录（一次回测回放的汇总结果）
    __tablename__ = "cl_backtest_records"
    id = Column(Integer, primary_key=True, autoincrement=True)
    session_key = Column(String(64), comment="回测会话id")
    market = Column(String(20), comment="市场")
    stock_code = Column(String(20), comment="标的代码")
    stock_name = Column(String(100), comment="标的名称")
    frequency = Column(String(10), comment="周期")
    initial_capital = Column(Float, comment="初始资金")
    final_capital = Column(Float, comment="期末可用资金")
    position_value = Column(Float, comment="持仓市值")
    unrealized_pnl = Column(Float, comment="浮动盈亏")
    realized_pnl = Column(Float, comment="已实现盈亏")
    total_value = Column(Float, comment="期末总资产")
    profit = Column(Float, comment="总盈亏")
    profit_rate = Column(Float, comment="收益率(%)")
    total_trades = Column(Integer, comment="交易操作次数")
    close_count = Column(Integer, comment="平仓次数")
    win_count = Column(Integer, comment="盈利次数")
    lose_count = Column(Integer, comment="亏损次数")
    win_rate = Column(Float, comment="交易成功率(%)")
    start_time = Column(String(30), comment="回测起始时间")
    end_time = Column(String(30), comment="回测结束时间")
    start_pos = Column(Integer, comment="起始K线位置")
    end_pos = Column(Integer, comment="结束K线位置")
    total_bars = Column(Integer, comment="K线总数")
    user_id = Column(Integer, comment="所属用户 id")
    dt = Column(DateTime, comment="记录时间")

    # 添加配置设置编码
    __table_args__ = (
        UniqueConstraint("session_key", name="table_backtest_session_unique"),
        Index("table_backtest_records_user_index", "user_id"),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


class TableByBacktestTrade(Base):
    # 回测学习交易明细
    __tablename__ = "cl_backtest_trades"
    id = Column(Integer, primary_key=True, autoincrement=True)
    record_id = Column(Integer, comment="回测记录id")
    seq = Column(Integer, comment="序号")
    trade_time = Column(String(30), comment="交易时间")
    direction = Column(String(10), comment="交易方向")
    price = Column(Float, comment="成交价格")
    qty = Column(Integer, comment="成交数量")
    pnl = Column(Float, comment="平仓盈亏")
    dt = Column(DateTime, comment="记录时间")

    # 添加配置设置编码
    __table_args__ = (
        Index("table_backtest_trades_record_index", "record_id"),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


class TableByBacktestTask(Base):
    # 可视化回测面板：回测任务（DB 只存配置与摘要指标，完整结果存 pkl 文件）
    __tablename__ = "cl_backtest_tasks"
    id = Column(String(64), primary_key=True, comment="任务id")
    task_name = Column(String(100), comment="任务名称")
    strategy_id = Column(String(50), comment="策略id（注册表 key）")
    mode = Column(String(20), comment="回测模式 trade/signal")
    market = Column(String(20), comment="市场")
    base_code = Column(String(20), comment="基准代码")
    codes = Column(Text, comment="回测代码列表 JSON")
    frequencys = Column(Text, comment="周期列表 JSON")
    start_datetime = Column(String(30), comment="开始时间")
    end_datetime = Column(String(30), comment="结束时间")
    init_balance = Column(Float, comment="初始资金")
    fee_rate = Column(Float, comment="手续费率")
    max_pos = Column(Integer, comment="最大持仓数量")
    buy_delay_mode = Column(String(20), comment="买入时机模式")
    # 任务级风控配置（NULL/0 表示不启用）
    stop_loss_pct = Column(Float, comment="任务级止损百分比(%)，NULL不启用")
    take_profit_pct = Column(Float, comment="任务级止盈百分比(%)，NULL不启用")
    max_hold_days = Column(Integer, comment="最长持仓自然日数，NULL不启用")
    cl_config = Column(Text, comment="缠论配置 JSON")
    state = Column(String(20), comment="任务状态：待运行/运行中/已完成/失败/已取消/已中断")
    progress = Column(Float, comment="执行进度(%)")
    progress_msg = Column(String(200), comment="进度说明")
    pkl_file = Column(String(300), comment="回测结果 pkl 文件路径")
    total_return = Column(Float, comment="总收益率(%)")
    annual_return = Column(Float, comment="年化收益率(%)")
    max_ddpercent = Column(Float, comment="最大回撤(%)")
    sharpe_ratio = Column(Float, comment="夏普比率")
    win_rate = Column(Float, comment="胜率(%)")
    total_fee = Column(Float, comment="总手续费")
    trade_num = Column(Integer, comment="平仓笔数")
    elapsed = Column(Float, comment="执行耗时(秒)")
    err_msg = Column(Text, comment="异常信息")
    user_id = Column(Integer, comment="所属用户 id")
    create_dt = Column(DateTime, comment="创建时间")
    finish_dt = Column(DateTime, comment="完成/中断时间")

    # 添加配置设置编码
    __table_args__ = (
        Index("table_backtest_tasks_state_index", "state"),
        {"mysql_collate": "utf8mb4_general_ci"},
    )


@fun.singleton
class DB:
    global Base

    def __init__(self) -> None:
        if config.DB_TYPE == "sqlite":
            db_path = get_data_path() / "db"
            if db_path.is_dir() is False:
                db_path.mkdir(parents=True)
            self.engine = create_engine(
                f"sqlite:///{db_path / f'{config.DB_DATABASE}.sqlite'!s}",
                echo=False,
                poolclass=QueuePool,
                pool_size=10,
                max_overflow=20,
                pool_timeout=10,
                connect_args={
                    # busy_timeout（秒）：并发读写锁竞争时等待而非立即报
                    # "database is locked"（python sqlite3 默认 5s 过短）
                    "timeout": 30,
                },
            )

            # WAL 模式：写事务不再阻塞读连接（读/写并发），
            # synchronous=NORMAL 配合 WAL 兼顾安全与批量写入性能（均为幂等 PRAGMA）
            @event.listens_for(self.engine, "connect")
            def _sqlite_wal_pragma(dbapi_conn, _record):  # noqa: F811
                _cur = dbapi_conn.cursor()
                _cur.execute("PRAGMA journal_mode=WAL")
                _cur.execute("PRAGMA synchronous=NORMAL")
                _cur.close()
        elif config.DB_TYPE == "mysql":
            self.engine = create_engine(
                f"mysql+pymysql://{config.DB_USER}:{config.DB_PWD}@{config.DB_HOST}:{config.DB_PORT}/{config.DB_DATABASE}?charset=utf8mb4",
                echo=False,
                poolclass=QueuePool,
                pool_recycle=3600,
                pool_pre_ping=True,
                pool_size=10,
                max_overflow=20,
                pool_timeout=10,
            )
        else:
            raise Exception("DB_TYPE 配置错误")

        self.Session = sessionmaker(bind=self.engine)

        Base.metadata.create_all(self.engine)

        # 多用户改造：per-user 历史表幂等补齐 user_id 列
        # （必须在其他 ORM 迁移之前：ORM 模型已含 user_id 列，
        # 若未补列先用 ORM 查询这些表会报 no such column）
        migrate_user_scoped_columns(self.engine)

        # cl_zixuan_groups 主键扩为 (market, zx_group, user_id)（历史表重建）
        migrate_zx_group_user_pk(self.engine)

        # 新表由 create_all 建，cl_tv_charts 的历史表靠幂等 ALTER 补齐新列
        migrate_tv_storage_schema(self.engine)
        # cl_backtest_tasks 历史表幂等补齐风控配置列
        migrate_backtest_task_schema(self.engine)
        # cl_zixuan_groups 历史表幂等补齐分组颜色/排序列
        migrate_zx_group_schema(self.engine)
        # cl_zixuan_watchlist 历史表幂等补齐备注时间戳列
        migrate_zixuan_watchlist_schema(self.engine)
        # cl_ai_predictions 历史表幂等补齐校准对账列
        migrate_ai_prediction_schema(self.engine)
        # 一次性数据归户迁移（历史数据归 admin + 防重跑标记，列补齐完成后执行）
        migrate_user_scoping(self.engine)
        migrate_backtest_user_scoping(self.engine)

        self.__cache_tables = {}

    def klines_tables(self, market: str, stock_code: str):
        stock_code = (
            stock_code.replace(".", "_")
            .replace("-", "_")
            .replace("/", "_")
            .replace("@", "_")
            .lower()
        )
        if market == Market.HK.value:
            table_name = f"{market}_klines_{stock_code[-3:]}"
        elif market == Market.A.value:
            table_name = f"{market}_klines_{stock_code[:7]}"
        elif market == Market.US.value:
            table_name = f"{market}_klines_{stock_code[0]}"
        elif (
            market == Market.FX.value
            or market == Market.CURRENCY.value
            or market == Market.CURRENCY_SPOT.value
            or market == Market.FUTURES.value
        ):
            table_name = f"{market}_klines_{stock_code}"
        else:
            raise Exception(f"市场错误：{market}")

        if table_name in self.__cache_tables:
            return self.__cache_tables[table_name]

        class TableByKlines(Base):
            # 表名
            __tablename__ = table_name
            # 表结构
            code = Column(String(20), primary_key=True, comment="标的代码")
            dt = Column(DateTime, primary_key=True, comment="日期")
            f = Column(String(5), primary_key=True, comment="周期")
            o = Column(Float)
            c = Column(Float)
            h = Column(Float)
            l = Column(Float)
            v = Column(Float)
            # 添加配置设置编码（__table_args__ 只能赋值一次，约束与 collate 合并）
            __table_args__ = (
                UniqueConstraint("code", "dt", "f", name="table_code_dt_f_unique"),
                {
                    "mysql_collate": "utf8mb4_general_ci",
                },
            )

        if market == Market.FUTURES.value:
            # 期货市场，添加持仓列
            TableByKlines.p = Column(Float, comment="持仓量")

        self.__cache_tables[table_name] = TableByKlines
        Base.metadata.create_all(self.engine)
        return TableByKlines

    def klines_query(
        self,
        market: str,
        code: str,
        frequency: str,
        start_date: datetime.datetime = None,
        end_date: datetime.datetime = None,
        limit: int = 5000,
        order: str = "desc",
    ) -> list:
        """
        获取k线数据
        :param market:
        :param code:
        :param frequency:
        :param start_date:
        :param end_date:
        :param limit:
        :param order:
        :return:
        """
        with self.Session() as session:
            table = self.klines_tables(market, code)
            # 查询数据库
            filter = (table.code == code, table.f == frequency)
            if start_date is not None:
                filter += (table.dt >= start_date,)
            if end_date is not None:
                filter += (table.dt <= end_date,)
            query = session.query(table).filter(*filter)
            if order == "desc":
                query = query.order_by(table.dt.desc())
            else:
                query = query.order_by(table.dt.asc())
            if limit is not None:
                query = query.limit(limit)
            return query.all()

    def klines_last_datetime(self, market, code, frequency):
        """
        查询k线表中最后一条记录的日期
        :param market:
        :param code:
        :param frequency:
        :return:
        """
        with self.Session() as session:
            table = self.klines_tables(market, code)
            last_date = (
                session.query(table.dt)
                .filter(table.code == code)
                .filter(table.f == frequency)
                .order_by(table.dt.desc())
                .first()
            )
            if last_date is None:
                return None
            if market == "a":
                return last_date[0].strftime("%Y-%m-%d")
            else:
                return last_date[0].strftime("%Y-%m-%d %H:%M:%S")

    def klines_first_datetime(self, market, code, frequency):
        """
        查询k线表中最早一条记录的日期（用于检测头部缺口，如回测前置历史缺失）
        :param market:
        :param code:
        :param frequency:
        :return:
        """
        with self.Session() as session:
            table = self.klines_tables(market, code)
            first_date = (
                session.query(table.dt)
                .filter(table.code == code)
                .filter(table.f == frequency)
                .order_by(table.dt.asc())
                .first()
            )
            if first_date is None:
                return None
            if market == "a":
                return first_date[0].strftime("%Y-%m-%d")
            else:
                return first_date[0].strftime("%Y-%m-%d %H:%M:%S")

    def klines_insert(
        self, market: str, code: str, frequency: str, klines: pd.DataFrame
    ):
        """
        插入k线
        :param market:
        :param code:
        :param frequency:
        :param klines:
        :return:
        """
        with self.Session() as session:
            table = self.klines_tables(market, code)

            # 如果是 sqlite ，则慢慢更新吧
            if config.DB_TYPE == "sqlite":
                for _, _k in klines.iterrows():
                    _in_k = {
                        "code": code,
                        "f": frequency,
                        "dt": _k["date"].replace(tzinfo=None),  # 去除时区信息
                        "o": _k["open"],
                        "c": _k["close"],
                        "h": _k["high"],
                        "l": _k["low"],
                        "v": _k["volume"],
                    }
                    if "position" in _k.keys():
                        _in_k["p"] = _k["position"]
                    db_k = (
                        session.query(table)
                        .filter(
                            table.code == code,
                            table.f == frequency,
                            table.dt == _in_k["dt"],
                        )
                        .first()
                    )
                    if db_k is None:
                        session.add(table(**_in_k))
                    else:
                        session.query(table).filter(
                            table.code == code,
                            table.f == frequency,
                            table.dt == _in_k["dt"],
                        ).update(_in_k)
                session.commit()
                return True

            # 将 klines 数据拆分为每 500 条一组，批量插入
            group = np.arange(len(klines)) // 500
            groups = [
                group.reset_index(drop=True) for _, group in klines.groupby(group)
            ]
            in_position = "position" in klines.columns
            for g_klines in groups:
                insert_klines = []
                for _, _k in g_klines.iterrows():
                    _insert_k = {
                        "code": code,
                        "dt": _k["date"].replace(tzinfo=None),  # 去除时区信息
                        "f": frequency,
                        "o": _k["open"],
                        "c": _k["close"],
                        "h": _k["high"],
                        "l": _k["low"],
                        "v": _k["volume"],
                    }
                    if in_position:
                        _insert_k["p"] = _k["position"]
                    insert_klines.append(_insert_k)
                insert_stmt = insert(table).values(insert_klines)
                update_keys = ["o", "c", "h", "l", "v"]
                if in_position:
                    update_keys.append("p")
                update_columns = {
                    x.name: x for x in insert_stmt.inserted if x.name in update_keys
                }
                upsert_stmt = insert_stmt.on_duplicate_key_update(**update_columns)
                session.execute(upsert_stmt)
                session.commit()

        return True

    def klines_delete(
        self,
        market: str,
        code: str,
        frequency: str = None,
        dt: datetime.datetime = None,
    ):
        """
        删除k线
        :param market:
        :param code:
        :param frequency:
        :param dt:
        :return:
        """
        with self.Session() as session:
            table = self.klines_tables(market, code)
            q = session.query(table).filter(table.code == code)
            if frequency is not None:
                q = q.filter(table.f == frequency)
            if dt is not None:
                q = q.filter(table.dt == dt)
            q.delete()
            session.commit()

        return True

    def zx_get_groups(
        self, market: str, user_id: int = 0
    ) -> list[TableByZxGroup]:
        """
        获取自选分组（按显示顺序，其次按添加时间）
        """
        with self.Session() as session:
            return (
                session.query(TableByZxGroup)
                .filter(TableByZxGroup.market == market)
                .filter(TableByZxGroup.user_id == user_id)
                .order_by(TableByZxGroup.zx_sort.asc(), TableByZxGroup.add_dt.asc())
                .all()
            )

    def zx_add_group(
        self, market: str, zx_group: str, user_id: int = 0
    ) -> bool:
        """
        添加自选分组（排序值追加到末尾）
        """
        with self.Session() as session:
            max_sort = (
                session.query(func.max(TableByZxGroup.zx_sort))
                .filter(TableByZxGroup.market == market)
                .filter(TableByZxGroup.user_id == user_id)
                .scalar()
            )
            session.add(
                TableByZxGroup(
                    market=market,
                    user_id=user_id,
                    zx_group=zx_group,
                    add_dt=datetime.datetime.now(),
                    zx_color="",
                    zx_sort=(max_sort or 0) + 1,
                )
            )
            session.commit()

        return True

    def zx_del_group(
        self, market: str, zx_group: str, user_id: int = 0
    ) -> bool:
        """
        删除自选分组
        """
        with self.Session() as session:
            session.query(TableByZxGroup).filter(
                TableByZxGroup.market == market,
                TableByZxGroup.zx_group == zx_group,
                TableByZxGroup.user_id == user_id,
            ).delete()
            session.commit()

        return True

    def zx_rename_group(
        self, market: str, zx_group: str, new_group: str, user_id: int = 0
    ) -> bool:
        """
        重命名自选分组：同步更新分组表、自选表、以及引用该组名的警报任务配置
        """
        with self.Session() as session:
            session.query(TableByZxGroup).filter(
                TableByZxGroup.market == market,
                TableByZxGroup.zx_group == zx_group,
                TableByZxGroup.user_id == user_id,
            ).update({TableByZxGroup.zx_group: new_group})
            session.query(TableByZixuan).filter(
                TableByZixuan.market == market,
                TableByZixuan.zx_group == zx_group,
                TableByZixuan.user_id == user_id,
            ).update({TableByZixuan.zx_group: new_group})
            session.query(TableByAlertTask).filter(
                TableByAlertTask.market == market,
                TableByAlertTask.zx_group == zx_group,
                TableByAlertTask.user_id == user_id,
            ).update({TableByAlertTask.zx_group: new_group})
            session.commit()

        return True

    def zx_update_group_color(
        self, market: str, zx_group: str, color: str, user_id: int = 0
    ) -> bool:
        """
        更新自选分组颜色
        """
        with self.Session() as session:
            session.query(TableByZxGroup).filter(
                TableByZxGroup.market == market,
                TableByZxGroup.zx_group == zx_group,
                TableByZxGroup.user_id == user_id,
            ).update({TableByZxGroup.zx_color: color or ""})
            session.commit()

        return True

    def zx_move_group(
        self, market: str, zx_group: str, direction: str, user_id: int = 0
    ) -> bool:
        """
        上移/下移自选分组：与相邻分组交换显示顺序值（zx_sort）

        direction: "up" 上移一位 / "down" 下移一位；已在顶端/底端时不动返回 True
        """
        with self.Session() as session:
            rows = (
                session.query(TableByZxGroup)
                .filter(TableByZxGroup.market == market)
                .filter(TableByZxGroup.user_id == user_id)
                .order_by(TableByZxGroup.zx_sort.asc(), TableByZxGroup.add_dt.asc())
                .all()
            )
            idx = next(
                (_i for _i, _r in enumerate(rows) if _r.zx_group == zx_group), None
            )
            if idx is None:
                return False
            if direction == "up" and idx == 0:
                return True
            if direction == "down" and idx == len(rows) - 1:
                return True
            other_idx = idx - 1 if direction == "up" else idx + 1
            rows[idx].zx_sort, rows[other_idx].zx_sort = (
                rows[other_idx].zx_sort,
                rows[idx].zx_sort,
            )
            # 交换后若两行 sort 值相等（历史数据异常），重排整个市场分组保证顺序稳定
            if rows[idx].zx_sort == rows[other_idx].zx_sort:
                for _i, _r in enumerate(rows, start=1):
                    _r.zx_sort = _i
            session.commit()

        return True

    def zx_reorder_groups(
        self, market: str, group_names: list, user_id: int = 0
    ) -> bool:
        """
        按给定组名顺序全量重排显示顺序值（1..n）

        group_names 须为该市场现有分组的完整列表（顺序即新显示顺序）；
        与库中不一致（缺项/多项）直接拒绝，保证不产生脏数据。
        """
        with self.Session() as session:
            rows = {
                _r.zx_group: _r
                for _r in session.query(TableByZxGroup)
                .filter(TableByZxGroup.market == market)
                .filter(TableByZxGroup.user_id == user_id)
                .all()
            }
            if sorted(group_names) != sorted(rows.keys()):
                return False
            for _i, _name in enumerate(group_names, start=1):
                rows[_name].zx_sort = _i
            session.commit()

        return True

    def zx_get_group_stocks(
        self, market: str, zx_group: str, user_id: int = 0
    ) -> list[TableByZixuan]:
        """
        获取自选组下的股票列表
        """
        with self.Session() as session:
            stocks = (
                session.query(TableByZixuan)
                .filter(TableByZixuan.zx_group == zx_group)
                .filter(TableByZixuan.market == market)
                .filter(TableByZixuan.user_id == user_id)
                .order_by(TableByZixuan.position.asc())
                .all()
            )
        return stocks

    def zx_add_group_stock(
        self,
        market: str,
        zx_group: str,
        stock_code: str,
        stock_name: str,
        memo: str = "",
        color: str = "",
        location: str = "bottom",
        user_id: int = 0,
    ):
        with self.Session() as session:
            # 添加前，统一删除在自选组下的股票信息
            session.query(TableByZixuan).filter(
                TableByZixuan.market == market,
                TableByZixuan.zx_group == zx_group,
                TableByZixuan.stock_code == stock_code,
                TableByZixuan.user_id == user_id,
            ).delete()

            position = 0
            if location == "top":
                # 自选组的股票位置+1
                session.query(TableByZixuan).filter(
                    TableByZixuan.zx_group == zx_group,
                    TableByZixuan.user_id == user_id,
                ).update(
                    {TableByZixuan.position: TableByZixuan.position + 1},
                    synchronize_session=False,
                )
            else:
                # 获取自选组的 position 最大值
                max_position = (
                    session.query(func.max(TableByZixuan.position))
                    .filter(TableByZixuan.market == market)
                    .filter(TableByZixuan.zx_group == zx_group)
                    .filter(TableByZixuan.user_id == user_id)
                    .scalar()
                )
                position = max_position + 1 if max_position is not None else 0
            zx_stock = TableByZixuan(
                market=market,
                user_id=user_id,
                zx_group=zx_group,
                stock_code=stock_code,
                stock_name=stock_name,
                stock_color=color,
                position=position,
                stock_memo=memo,
                add_datetime=datetime.datetime.now(),
            )
            session.add(zx_stock)
            session.commit()

        return True

    def zx_del_group_stock(
        self, market: str, zx_group: str, stock_code: str, user_id: int = 0
    ):
        with self.Session() as session:
            session.query(TableByZixuan).filter(TableByZixuan.user_id == user_id).filter(TableByZixuan.market == market).filter(
                TableByZixuan.zx_group == zx_group
            ).filter(TableByZixuan.stock_code == stock_code).delete()
            session.commit()

        return True

    def zx_update_stock_color(
        self, market: str, zx_group: str, stock_code: str, color: str, user_id: int = 0
    ):
        with self.Session() as session:
            session.query(TableByZixuan).filter(TableByZixuan.user_id == user_id).filter(TableByZixuan.market == market).filter(
                TableByZixuan.zx_group == zx_group
            ).filter(TableByZixuan.stock_code == stock_code).update(
                {"stock_color": color}, synchronize_session=False
            )
            session.commit()

        return True

    def zx_update_stock_name(
        self, market: str, zx_group: str, stock_code: str, stock_name: str, user_id: int = 0
    ):
        with self.Session() as session:
            session.query(TableByZixuan).filter(TableByZixuan.user_id == user_id).filter(TableByZixuan.market == market).filter(
                TableByZixuan.zx_group == zx_group
            ).filter(TableByZixuan.stock_code == stock_code).update(
                {"stock_name": stock_name}, synchronize_session=False
            )
            session.commit()

        return True

    def zx_update_stock_memo(
        self, market: str, zx_group: str, stock_code: str, memo: str, user_id: int = 0
    ):
        # 同时维护备注的创建/更新时间戳；备注清空时一并清空时间戳
        now = datetime.datetime.now()
        with self.Session() as session:
            obj = (
                session.query(TableByZixuan)
                .filter(TableByZixuan.market == market)
                .filter(TableByZixuan.user_id == user_id)
                .filter(TableByZixuan.zx_group == zx_group)
                .filter(TableByZixuan.stock_code == stock_code)
                .first()
            )
            if obj is None:
                return False
            obj.stock_memo = memo
            if memo:
                obj.memo_updated_dt = now
                if obj.memo_created_dt is None:
                    obj.memo_created_dt = now
            else:
                obj.memo_created_dt = None
                obj.memo_updated_dt = None
            session.commit()

        return True

    def zx_stock_sort_top(
        self, market: str, zx_group: str, stock_code: str, user_id: int = 0
    ):
        with self.Session() as session:
            # market、zx_group 结果下的 position + 1
            session.query(TableByZixuan).filter(TableByZixuan.user_id == user_id).filter(TableByZixuan.market == market).filter(
                TableByZixuan.zx_group == zx_group
            ).update(
                {"position": TableByZixuan.position + 1}, synchronize_session=False
            )
            # 再将指定的股票 postition 更新为 0
            session.query(TableByZixuan).filter(TableByZixuan.user_id == user_id).filter(TableByZixuan.market == market).filter(
                TableByZixuan.zx_group == zx_group
            ).filter(TableByZixuan.stock_code == stock_code).update(
                {"position": 0}, synchronize_session=False
            )
            session.commit()

        return True

    def zx_stock_sort_bottom(
        self, market: str, zx_group: str, stock_code: str, user_id: int = 0
    ):
        with self.Session() as session:
            # 获取 market zx_group 结果下最大的position
            max_position = (
                session.query(func.max(TableByZixuan.position))
                .filter(TableByZixuan.market == market)
                .filter(TableByZixuan.zx_group == zx_group)
                .scalar()
            )
            # 将 market zx_group stock_code 结果下的 position 更新为 max_position + 1
            session.query(TableByZixuan).filter(TableByZixuan.user_id == user_id).filter(TableByZixuan.market == market).filter(
                TableByZixuan.zx_group == zx_group
            ).filter(TableByZixuan.stock_code == stock_code).update(
                {"position": max_position + 1}, synchronize_session=False
            )
            session.commit()

        return True

    def zx_clear_by_group(
        self, market: str, zx_group: str, user_id: int = 0
    ):
        with self.Session() as session:
            # 删除 market、zx_group 下所有的记录
            session.query(TableByZixuan).filter(TableByZixuan.user_id == user_id).filter(TableByZixuan.market == market).filter(
                TableByZixuan.zx_group == zx_group
            ).delete(synchronize_session=False)
            session.commit()

        return True

    def zx_query_group_by_code(
        self, market: str, stock_code: str, user_id: int = 0
    ) -> list[str]:
        with self.Session() as session:
            # 查询 market 下 stock_code 的所有去重的 zx_group 记录
            return [
                _[0]
                for _ in (
                    session.query(TableByZixuan.zx_group)
                    .filter(TableByZixuan.market == market)
                    .filter(TableByZixuan.user_id == user_id)
                    .filter(TableByZixuan.stock_code == stock_code)
                    .distinct()
                    .all()
                )
            ]

    def order_save(
        self,
        market: str,
        stock_code: str,
        stock_name: str,
        order_type: str,
        order_price: float,
        order_amount: float,
        order_memo: str,
        order_time: str | datetime.datetime,
        user_id: int = 0,
    ):
        with self.Session() as session:
            # 保存订单
            order = TableByOrder(
                market=market,
                user_id=user_id,
                stock_code=stock_code,
                stock_name=stock_name,
                order_type=order_type,
                order_price=order_price,
                order_amount=order_amount,
                order_memo=order_memo,
                dt=order_time,
            )
            session.add(order)
            session.commit()

        return True

    def order_query_by_code(
        self, market: str, stock_code: str, user_id: int = 0
    ) -> list[TableByOrder]:
        with self.Session() as session:
            # 查询 market 下 stock_code 的所有订单
            orders = (
                session.query(TableByOrder)
                .filter(TableByOrder.market == market)
                .filter(TableByOrder.user_id == user_id)
                .filter(TableByOrder.stock_code == stock_code)
                .all()
            )

        # {
        #     "code": "SH.000001",
        #     "datetime": "2021-10-19 10:09:51",
        #     "type": "buy", (允许的值：buy 买入 sell 卖出  open_long 开多  close_long 平多 open_short 开空 close_short 平空)
        #     "price": 205.8,
        #     "amount": 300.0,
        #     "info": "涨涨涨"
        # }
        return [  # 兼容之前的
            {
                "code": _o.stock_code,
                "name": _o.stock_name,
                "datetime": _o.dt,
                "type": _o.order_type,
                "price": _o.order_price,
                "amount": _o.order_amount,
                "info": _o.order_memo,
            }
            for _o in orders
        ]

    def order_clear_by_code(
        self, market: str, stock_code: str, user_id: int = 0
    ):
        with self.Session() as session:
            # 清除 market 下 stock_code 的所有订单
            session.query(TableByOrder).filter(TableByOrder.user_id == user_id).filter(TableByOrder.market == market).filter(
                TableByOrder.stock_code == stock_code
            ).delete()
            session.commit()

        return True

    def task_save(
        self,
        market: str,
        task_name: str,
        zx_group: str,
        frequency: str,
        interval_minutes: int,
        check_bi_type: str,
        check_bi_beichi: str,
        check_bi_mmd: str,
        check_xd_type: str,
        check_xd_beichi: str,
        check_xd_mmd: str,
        check_bi_status: str,
        check_idx_ma_info: str,
        check_idx_macd_info: str,
        is_run: int,
        is_send_msg: int,
        user_id: int = 0,
    ):
        with self.Session() as session:
            # 保存任务
            session.add(
                TableByAlertTask(
                    market=market,
                    user_id=user_id,
                    task_name=task_name,
                    zx_group=zx_group,
                    frequency=frequency,
                    interval_minutes=interval_minutes,
                    check_bi_type=check_bi_type,
                    check_bi_beichi=check_bi_beichi,
                    check_bi_mmd=check_bi_mmd,
                    check_xd_type=check_xd_type,
                    check_xd_beichi=check_xd_beichi,
                    check_xd_mmd=check_xd_mmd,
                    check_bi_status=check_bi_status,
                    check_idx_ma_info=check_idx_ma_info,
                    check_idx_macd_info=check_idx_macd_info,
                    is_run=is_run,
                    is_send_msg=is_send_msg,
                    dt=datetime.datetime.now(),
                )
            )
            session.commit()

        return True

    def task_query(
        self, market: str = None, id: int = None, user_id: int = None
    ) -> list[TableByAlertTask]:
        with self.Session() as session:
            # 查询任务
            query = session.query(TableByAlertTask)
            filter = ()
            if market is not None:
                filter += (TableByAlertTask.market == market,)
            if id is not None:
                filter += (TableByAlertTask.id == id,)
            if user_id is not None:
                filter += (TableByAlertTask.user_id == user_id,)
            if len(filter) > 0:
                return query.filter(*filter).all()
            return query.all()

    def task_delete(self, id: int, user_id: int = None):
        with self.Session() as session:
            # 删除任务（带 user_id 时仅允许删除本人任务）
            _q = session.query(TableByAlertTask).filter(TableByAlertTask.id == id)
            if user_id is not None:
                _q = _q.filter(TableByAlertTask.user_id == user_id)
            _q.delete()
            session.commit()

        return True

    def task_update(
        self,
        id: int,
        market: str,
        task_name: str,
        zx_group: str,
        frequency: str,
        interval_minutes: int,
        check_bi_type: str,
        check_bi_beichi: str,
        check_bi_mmd: str,
        check_xd_type: str,
        check_xd_beichi: str,
        check_xd_mmd: str,
        check_bi_status: str,
        check_idx_ma_info: str,
        check_idx_macd_info: str,
        is_run: int,
        is_send_msg: int,
        user_id: int = None,
    ):
        with self.Session() as session:
            _tu = session.query(TableByAlertTask).filter(
                TableByAlertTask.market == market,
                TableByAlertTask.id == id,
            )
            if user_id is not None:
                _tu = _tu.filter(TableByAlertTask.user_id == user_id)
            _tu.update(
                {
                    TableByAlertTask.task_name: task_name,
                    TableByAlertTask.zx_group: zx_group,
                    TableByAlertTask.frequency: frequency,
                    TableByAlertTask.interval_minutes: interval_minutes,
                    TableByAlertTask.check_bi_type: check_bi_type,
                    TableByAlertTask.check_bi_beichi: check_bi_beichi,
                    TableByAlertTask.check_bi_mmd: check_bi_mmd,
                    TableByAlertTask.check_xd_type: check_xd_type,
                    TableByAlertTask.check_xd_beichi: check_xd_beichi,
                    TableByAlertTask.check_xd_mmd: check_xd_mmd,
                    TableByAlertTask.check_bi_status: check_bi_status,
                    TableByAlertTask.check_idx_ma_info: check_idx_ma_info,
                    TableByAlertTask.check_idx_macd_info: check_idx_macd_info,
                    TableByAlertTask.is_run: is_run,
                    TableByAlertTask.is_send_msg: is_send_msg,
                    TableByAlertTask.dt: datetime.datetime.now(),
                }
            )
            session.commit()
        return True

    def alert_record_save(
        self,
        market: str,
        task_name: str,
        stock_code: str,
        stock_name: str,
        frequency: str,
        alert_msg: str,
        bi_is_done: str,
        bi_is_td: str,
        line_type: str,
        line_dt: datetime.datetime,
        user_id: int = 0,
    ):
        """
        保存预警记录
        :param market:
        :param stock_code:
        :param stock_name:
        :param frequency:
        :param alert_msg:
        :param bi_is_down:
        :param bi_is_td:
        :param line_dt:
        :return:
        """
        with self.Session() as session:
            recored = TableByAlertRecord(
                market=market,
                user_id=user_id,
                task_name=task_name,
                stock_code=stock_code,
                stock_name=stock_name,
                frequency=frequency,
                alert_msg=alert_msg,
                bi_is_done=bi_is_done,
                bi_is_td=bi_is_td,
                line_type=line_type,
                line_dt=line_dt.replace(tzinfo=None),
                alert_dt=datetime.datetime.now(),
            )
            session.add(recored)
            session.commit()

        return True

    def alert_record_query_by_code(
        self,
        market: str,
        stock_code: str,
        frequency: str,
        line_type: str,
        line_dt: datetime.datetime,
        user_id: int = 0,
    ) -> TableByAlertRecord:
        """
        查询预警记录
        :param market:
        :param stock_code:
        :param frequency:
        :param dt:
        :return:
        """
        with self.Session() as session:
            return (
                session.query(TableByAlertRecord)
                .filter(
                    TableByAlertRecord.market == market,
                    TableByAlertRecord.user_id == user_id,
                    TableByAlertRecord.stock_code == stock_code,
                    TableByAlertRecord.frequency == frequency,
                    TableByAlertRecord.line_type == line_type,
                    TableByAlertRecord.line_dt == line_dt,
                )
                .order_by(TableByAlertRecord.alert_dt.desc())
                .first()
            )

    def alert_record_query(
        self, market: str, task_name: str = None, user_id: int = None
    ) -> list[TableByAlertRecord]:
        """
        查询预警记录
        :param market:
        :param stock_code:
        :param frequency:
        :param dt:
        :return:
        """
        with self.Session() as session:
            query = session.query(TableByAlertRecord)
            query = query.filter(TableByAlertRecord.market == market)
            if user_id is not None:
                query = query.filter(TableByAlertRecord.user_id == user_id)
            if task_name:
                query = query.filter(TableByAlertRecord.task_name == task_name)
            return query.order_by(TableByAlertRecord.alert_dt.desc()).limit(100).all()

    def marks_add(
        self,
        market: str,
        stock_code: str,
        stock_name: str,
        frequency: str,
        mark_time: int,
        mark_label: str,
        mark_tooltip: str,
        mark_shape: str,
        mark_color: str,
    ):
        """
        添加代码在 tv 时间轴显示的信息
        :param market:
        :param stock_code:
        :param stock_name:
        :param frequency:   需要在什么周期显示，默认 ‘’，所有周期，可以是 'd', '30m', '5m' 这样之下指定周期下展示
        :param mark_time:   int 时间戳
        :param mark_label:  时间刻度标记的标签，英文字母，最大 两位
        :param mark_tooltip:    工具提示内容
        :param mark_shape:  "circle" | "earningUp" | "earningDown" | "earning" 形状
        :param mark_color: 颜色 rgb，比如 'red'  '#FF0000'
        :return:
        """
        with self.Session() as session:
            # 相同的 market,code/mark_time/mark_label 只能又一个，先删除一下
            session.query(TableByTVMarks).filter(
                TableByTVMarks.market == market,
                TableByTVMarks.stock_code == stock_code,
                TableByTVMarks.mark_time == mark_time,
                TableByTVMarks.mark_label == mark_label,
            ).delete()

            mark = TableByTVMarks(
                market=market,
                stock_code=stock_code,
                stock_name=stock_name,
                frequency=frequency,
                mark_time=mark_time,
                mark_label=mark_label,
                mark_tooltip=mark_tooltip,
                mark_shape=mark_shape,
                mark_color=mark_color,
                dt=datetime.datetime.now(),
            )
            session.add(mark)
            session.commit()

        return True

    def marks_query(
        self, market: str, stock_code: str, start_date: int = None
    ) -> list[TableByTVMarks]:
        """
        查询图表标记
        :param market:
        :param stock_code:
        :return:
        """
        with self.Session() as session:
            query = session.query(TableByTVMarks).filter(
                TableByTVMarks.market == market,
                TableByTVMarks.stock_code == stock_code,
            )
            if start_date is not None:
                query = query.filter(TableByTVMarks.mark_time >= start_date)

            return query.order_by(TableByTVMarks.mark_time.asc()).all()

    def marks_del(self, market: str, mark_label: str):
        with self.Session() as session:
            session.query(TableByTVMarks).filter(
                TableByTVMarks.market == market, TableByTVMarks.mark_label == mark_label
            ).delete()
            session.commit()

        return True

    def marks_add_by_price(
        self,
        market: str,
        stock_code: str,
        stock_name: str,
        frequency: str,
        mark_time: int,
        mark_label: str,
        mark_text: str,
        mark_label_color: str,
        mark_color: str,
    ):
        """
        添加代码在 tv 价格主图显示的信息
        """
        with self.Session() as session:
            # 相同的 market,code/mark_time/mark_label 只能有一个，先删除一下
            # 注意：价格标记表是 TableByTVMarksPrice，去重必须查删同一张表
            session.query(TableByTVMarksPrice).filter(
                TableByTVMarksPrice.market == market,
                TableByTVMarksPrice.stock_code == stock_code,
                TableByTVMarksPrice.mark_time == mark_time,
                TableByTVMarksPrice.mark_label == mark_label,
            ).delete()

            mark = TableByTVMarksPrice(
                market=market,
                stock_code=stock_code,
                stock_name=stock_name,
                frequency=frequency,
                mark_time=mark_time,
                mark_color=mark_color,
                mark_text=mark_text,
                mark_label=mark_label,
                mark_label_font_color=mark_label_color,
                mark_min_size=1,
                dt=datetime.datetime.now(),
            )
            session.add(mark)
            session.commit()

        return True

    def marks_query_by_price(
        self, market: str, stock_code: str, start_date: int = None
    ) -> list[TableByTVMarksPrice]:
        """
        查询图表标记
        :param market:
        :param stock_code:
        :return:
        """
        with self.Session() as session:
            query = session.query(TableByTVMarksPrice).filter(
                TableByTVMarksPrice.market == market,
                TableByTVMarksPrice.stock_code == stock_code,
            )
            if start_date is not None:
                query = query.filter(TableByTVMarksPrice.mark_time >= start_date)
            return query.order_by(TableByTVMarksPrice.mark_time.asc()).all()

    def marks_del_by_price(self, market: str, mark_label: str):
        with self.Session() as session:
            # 注意：filter 必须统一使用价格标记表 TableByTVMarksPrice，
            # 混用 TableByTVMarks 会生成跨表 WHERE，删除行为不可预期
            session.query(TableByTVMarksPrice).filter(
                TableByTVMarksPrice.market == market,
                TableByTVMarksPrice.mark_label == mark_label,
            ).delete(synchronize_session=False)
            session.commit()

        return True

    def marks_del_all_by_code(self, market: str, code: str):
        """
        删除代码的所有标记
        """
        with self.Session() as session:
            session.query(TableByTVMarks).filter(
                TableByTVMarks.market == market,
                TableByTVMarks.stock_code == code,
            ).delete()
            session.query(TableByTVMarksPrice).filter(
                TableByTVMarksPrice.market == market,
                TableByTVMarksPrice.stock_code == code,
            ).delete()
            session.commit()
        return True

    # ------------------------------------------------------------------
    # TradingView 独立存储：布局（charts）
    # ------------------------------------------------------------------
    def tv_storage_list_charts(self, client_id, user_id=TV_STORAGE_USER_ID):
        # 布局列表：只取 chart_type='chart'，按 user_id + client_id 过滤
        with self.Session() as session:
            return (
                session.query(TableByTVCharts)
                .filter(
                    TableByTVCharts.chart_type == "chart",
                    TableByTVCharts.client_id == client_id,
                    TableByTVCharts.user_id == user_id,
                )
                .order_by(TableByTVCharts.timestamp.desc(), TableByTVCharts.id.desc())
                .all()
            )

    def tv_storage_save_chart(
        self,
        client_id,
        user_id,
        chart_id,
        name,
        symbol,
        resolution,
        content,
        timestamp=None,
    ):
        """保存/更新布局，返回布局 id；更新时做迁移记账（一次性备份旧 content）"""
        if timestamp is None:
            timestamp = int(time.time())
        timestamp = int(timestamp)

        with self.Session() as session:
            chart = None
            if chart_id:
                chart = (
                    session.query(TableByTVCharts)
                    .filter(
                        TableByTVCharts.id == chart_id,
                        TableByTVCharts.chart_type == "chart",
                        TableByTVCharts.client_id == client_id,
                        TableByTVCharts.user_id == user_id,
                    )
                    .first()
                )

            if chart is None:
                # 新增分支：新布局天然是独立存储
                chart = TableByTVCharts(
                    client_id=client_id,
                    user_id=user_id,
                    chart_type="chart",
                    name=name,
                    symbol=symbol,
                    resolution=resolution,
                    content=content,
                    timestamp=timestamp,
                    drawings_migrated=True,
                    legacy_content=None,
                )
                session.add(chart)
            else:
                # 更新分支：迁移记账必须在覆盖 content 之前完成
                if not chart.drawings_migrated:
                    old_content = chart.content or ""
                    if (
                        LEGACY_DRAWING_PATTERN.search(old_content)
                        and not chart.legacy_content
                    ):
                        chart.legacy_content = old_content
                    chart.drawings_migrated = True
                chart.name = name
                chart.symbol = symbol
                chart.resolution = resolution
                chart.content = content
                chart.timestamp = timestamp

            session.commit()
            return int(chart.id)

    def tv_storage_get_chart_content(self, client_id, user_id, chart_id):
        # 获取布局 content，不存在返回 None
        with self.Session() as session:
            chart = (
                session.query(TableByTVCharts)
                .filter(
                    TableByTVCharts.id == chart_id,
                    TableByTVCharts.chart_type == "chart",
                    TableByTVCharts.client_id == client_id,
                    TableByTVCharts.user_id == user_id,
                )
                .first()
            )
            return chart.content if chart is not None else None

    def tv_storage_delete_chart(self, client_id, user_id, chart_id):
        # 删除布局，并连带删除该布局的绘图条目
        with self.Session() as session:
            chart = (
                session.query(TableByTVCharts)
                .filter(
                    TableByTVCharts.id == chart_id,
                    TableByTVCharts.chart_type == "chart",
                    TableByTVCharts.client_id == client_id,
                    TableByTVCharts.user_id == user_id,
                )
                .first()
            )
            if chart is None:
                return False

            session.query(TableByTVDrawingItems).filter(
                TableByTVDrawingItems.client_id == client_id,
                TableByTVDrawingItems.user_id == user_id,
                TableByTVDrawingItems.layout_id == str(chart_id),
            ).delete(synchronize_session=False)

            session.delete(chart)
            session.commit()
            return True

    def tv_storage_migration_status(self, client_id, user_id):
        # 迁移进度：总数 / 已迁移 / 待迁移列表
        charts = self.tv_storage_list_charts(client_id, user_id)
        migrated = [c for c in charts if c.drawings_migrated]
        pending = [c for c in charts if not c.drawings_migrated]
        return {
            "total": len(charts),
            "migrated": len(migrated),
            "pending": [
                {
                    "id": c.id,
                    "name": c.name,
                    "symbol": c.symbol,
                    "timestamp": c.timestamp,
                }
                for c in pending
            ],
        }

    # ------------------------------------------------------------------
    # TradingView 独立存储：指标模板（复用 cl_tv_charts chart_type='template'）
    # 模板类数据只按 user_id 过滤（旧数据分散在各 client 下，必须都能看到）
    # ------------------------------------------------------------------
    def tv_storage_list_study_templates(self, user_id):
        # 指标模板名称列表（按 name 去重）
        with self.Session() as session:
            rows = (
                session.query(TableByTVCharts)
                .filter(
                    TableByTVCharts.chart_type == "template",
                    TableByTVCharts.user_id == user_id,
                )
                .order_by(TableByTVCharts.id.asc())
                .all()
            )

        names = []
        seen = set()
        for row in rows:
            if row.name in seen:
                continue
            seen.add(row.name)
            names.append(row.name)
        return names

    def tv_storage_get_study_template_content(self, user_id, name):
        # 获取指标模板 content（同名多份时取最新一条），不存在返回 None
        with self.Session() as session:
            row = (
                session.query(TableByTVCharts)
                .filter(
                    TableByTVCharts.chart_type == "template",
                    TableByTVCharts.user_id == user_id,
                    TableByTVCharts.name == name,
                )
                .order_by(TableByTVCharts.id.desc())
                .first()
            )
            return row.content if row is not None else None

    def tv_storage_save_study_template(self, user_id, name, content):
        # upsert 指标模板（chart_type='template'）
        content_text = _tv_storage_content_text(content)
        with self.Session() as session:
            updated = (
                session.query(TableByTVCharts)
                .filter(
                    TableByTVCharts.chart_type == "template",
                    TableByTVCharts.user_id == user_id,
                    TableByTVCharts.name == name,
                )
                .update(
                    {TableByTVCharts.content: content_text},
                    synchronize_session=False,
                )
            )
            if updated == 0:
                session.add(
                    TableByTVCharts(
                        client_id=TV_STORAGE_CLIENT_ID,
                        user_id=user_id,
                        chart_type="template",
                        name=name,
                        content=content_text,
                        symbol="",
                        resolution="",
                        timestamp=int(time.time()),
                    )
                )
            session.commit()

    def tv_storage_delete_study_template(self, user_id, name):
        # 删除指标模板（同名多份一并删除）
        with self.Session() as session:
            deleted = (
                session.query(TableByTVCharts)
                .filter(
                    TableByTVCharts.chart_type == "template",
                    TableByTVCharts.user_id == user_id,
                    TableByTVCharts.name == name,
                )
                .delete(synchronize_session=False)
            )
            session.commit()
            return deleted > 0

    # ------------------------------------------------------------------
    # TradingView 独立存储：画图模板
    # ------------------------------------------------------------------
    def tv_storage_list_drawing_templates(self, user_id, tool):
        # 画图模板名称列表
        with self.Session() as session:
            rows = (
                session.query(TableByTVDrawingTemplates)
                .filter(
                    TableByTVDrawingTemplates.user_id == user_id,
                    TableByTVDrawingTemplates.tool == tool,
                )
                .order_by(TableByTVDrawingTemplates.id.asc())
                .all()
            )
            return [row.name for row in rows]

    def tv_storage_get_drawing_template_content(self, user_id, tool, name):
        # 获取画图模板 content，不存在返回 None
        with self.Session() as session:
            row = (
                session.query(TableByTVDrawingTemplates)
                .filter(
                    TableByTVDrawingTemplates.user_id == user_id,
                    TableByTVDrawingTemplates.tool == tool,
                    TableByTVDrawingTemplates.name == name,
                )
                .first()
            )
            return row.content if row is not None else None

    def tv_storage_save_drawing_template(self, user_id, tool, name, content):
        # upsert 画图模板
        content_text = _tv_storage_content_text(content)
        with self.Session() as session:
            row = (
                session.query(TableByTVDrawingTemplates)
                .filter(
                    TableByTVDrawingTemplates.user_id == user_id,
                    TableByTVDrawingTemplates.tool == tool,
                    TableByTVDrawingTemplates.name == name,
                )
                .first()
            )
            if row is not None:
                row.content = content_text
                row.updated_at = datetime.datetime.now()
            else:
                session.add(
                    TableByTVDrawingTemplates(
                        client_id=TV_STORAGE_CLIENT_ID,
                        user_id=user_id,
                        tool=tool,
                        name=name,
                        content=content_text,
                        updated_at=datetime.datetime.now(),
                    )
                )
            session.commit()

    def tv_storage_delete_drawing_template(self, user_id, tool, name):
        # 删除画图模板
        with self.Session() as session:
            deleted = (
                session.query(TableByTVDrawingTemplates)
                .filter(
                    TableByTVDrawingTemplates.user_id == user_id,
                    TableByTVDrawingTemplates.tool == tool,
                    TableByTVDrawingTemplates.name == name,
                )
                .delete(synchronize_session=False)
            )
            session.commit()
            return deleted > 0

    # ------------------------------------------------------------------
    # TradingView 独立存储：图表模板（content 为任意 JSON）
    # ------------------------------------------------------------------
    def tv_storage_list_chart_templates(self, user_id):
        # 图表模板名称列表
        with self.Session() as session:
            rows = (
                session.query(TableByTVChartTemplates)
                .filter(TableByTVChartTemplates.user_id == user_id)
                .order_by(TableByTVChartTemplates.name.asc())
                .all()
            )
            return [row.name for row in rows]

    def tv_storage_get_chart_template_content(self, user_id, name):
        # 获取图表模板 content（解析为任意 JSON），不存在返回 None
        with self.Session() as session:
            row = (
                session.query(TableByTVChartTemplates)
                .filter(
                    TableByTVChartTemplates.user_id == user_id,
                    TableByTVChartTemplates.name == name,
                )
                .first()
            )
            if row is None:
                return None
            try:
                return json.loads(row.content)
            except (TypeError, ValueError):
                return row.content

    def tv_storage_save_chart_template(self, user_id, name, content):
        # upsert 图表模板（content 可以是任意 JSON）
        content_text = _tv_storage_content_text(content)
        with self.Session() as session:
            row = (
                session.query(TableByTVChartTemplates)
                .filter(
                    TableByTVChartTemplates.user_id == user_id,
                    TableByTVChartTemplates.name == name,
                )
                .first()
            )
            if row is not None:
                row.content = content_text
                row.updated_at = datetime.datetime.now()
            else:
                session.add(
                    TableByTVChartTemplates(
                        client_id=TV_STORAGE_CLIENT_ID,
                        user_id=user_id,
                        name=name,
                        content=content_text,
                        updated_at=datetime.datetime.now(),
                    )
                )
            session.commit()

    def tv_storage_delete_chart_template(self, user_id, name):
        # 删除图表模板
        with self.Session() as session:
            deleted = (
                session.query(TableByTVChartTemplates)
                .filter(
                    TableByTVChartTemplates.user_id == user_id,
                    TableByTVChartTemplates.name == name,
                )
                .delete(synchronize_session=False)
            )
            session.commit()
            return deleted > 0

    # ------------------------------------------------------------------
    # TradingView 独立存储：绘图（line tools，按条增量读写）
    # ------------------------------------------------------------------
    def tv_storage_load_line_tools(
        self,
        client_id,
        user_id,
        layout_id,
        chart_id=0,
        symbol=None,
        all_symbols=False,
    ):
        """加载绘图：作用域桶（layout_id + chart_id，非全局）+ 全局桶（sharing_mode=2）

        合并顺序：先全局、后作用域（作用域覆盖全局）。
        """
        layout_id = str(layout_id)
        chart_id = int(chart_id or 0)
        symbol = _tv_storage_clean_symbol(symbol)

        with self.Session() as session:
            # 作用域桶：该布局 + 图表下的非全局条目（不按 symbol 过滤）
            scope_rows = (
                session.query(TableByTVDrawingItems)
                .filter(
                    TableByTVDrawingItems.client_id == client_id,
                    TableByTVDrawingItems.user_id == user_id,
                    TableByTVDrawingItems.layout_id == layout_id,
                    TableByTVDrawingItems.chart_id == chart_id,
                    TableByTVDrawingItems.sharing_mode != TV_STORAGE_SHARING_GLOBAL,
                )
                .all()
            )

            # 全局桶：sharing_mode=2（跨布局），symbol 过滤大小写不敏感
            global_query = session.query(TableByTVDrawingItems).filter(
                TableByTVDrawingItems.client_id == client_id,
                TableByTVDrawingItems.user_id == user_id,
                TableByTVDrawingItems.sharing_mode == TV_STORAGE_SHARING_GLOBAL,
            )
            if not all_symbols and symbol is not None:
                global_query = global_query.filter(
                    func.lower(TableByTVDrawingItems.symbol) == symbol.lower()
                )
            global_rows = global_query.all()

            sources = {}
            groups = {}
            for row in list(global_rows) + list(scope_rows):
                target = sources if row.item_type == TV_STORAGE_ITEM_SOURCE else groups
                target[row.item_id] = _tv_storage_decode_state(row.state)

        return {"sources": sources, "groups": groups, "symbol": symbol or ""}

    def tv_storage_save_line_tools(
        self,
        client_id,
        user_id,
        layout_id,
        chart_id,
        sharing_mode,
        symbol,
        sources,
        groups,
    ):
        """保存绘图（含墓碑删除 / 全局脏副本清理），返回本次 saved/deleted 计数"""
        layout_id = str(layout_id)
        chart_id = int(chart_id or 0)
        sharing_mode = int(sharing_mode or 0)
        body_symbol = _tv_storage_clean_symbol(symbol)

        saved = 0
        deleted = 0

        with self.Session() as session:
            for item_type, items in (
                (TV_STORAGE_ITEM_SOURCE, sources or {}),
                (TV_STORAGE_ITEM_GROUP, groups or {}),
            ):
                for raw_item_id, item in items.items():
                    item_id = str(raw_item_id)
                    if not item_id:
                        continue

                    if item is None:
                        # 墓碑：删除对应行
                        deleted += (
                            session.query(TableByTVDrawingItems)
                            .filter(
                                TableByTVDrawingItems.client_id == client_id,
                                TableByTVDrawingItems.user_id == user_id,
                                TableByTVDrawingItems.layout_id == layout_id,
                                TableByTVDrawingItems.chart_id == chart_id,
                                TableByTVDrawingItems.sharing_mode == sharing_mode,
                                TableByTVDrawingItems.item_type == item_type,
                                TableByTVDrawingItems.item_id == item_id,
                            )
                            .delete(synchronize_session=False)
                        )
                    else:
                        if not isinstance(item, dict):
                            # 非对象状态无法存储，跳过
                            continue
                        item_symbol = (
                            _tv_storage_clean_symbol(item.get("symbol")) or body_symbol
                        )
                        owner_source = (
                            _tv_storage_clean_symbol(item.get("ownerSource"))
                            if item_type == TV_STORAGE_ITEM_SOURCE
                            else None
                        )
                        state = json.dumps(item, ensure_ascii=False)

                        row = (
                            session.query(TableByTVDrawingItems)
                            .filter(
                                TableByTVDrawingItems.client_id == client_id,
                                TableByTVDrawingItems.user_id == user_id,
                                TableByTVDrawingItems.layout_id == layout_id,
                                TableByTVDrawingItems.chart_id == chart_id,
                                TableByTVDrawingItems.sharing_mode == sharing_mode,
                                TableByTVDrawingItems.item_type == item_type,
                                TableByTVDrawingItems.item_id == item_id,
                            )
                            .first()
                        )
                        if row is not None:
                            row.symbol = item_symbol
                            row.owner_source = owner_source
                            row.state = state
                            row.updated_at = datetime.datetime.now()
                        else:
                            session.add(
                                TableByTVDrawingItems(
                                    client_id=client_id,
                                    user_id=user_id,
                                    layout_id=layout_id,
                                    chart_id=chart_id,
                                    sharing_mode=sharing_mode,
                                    item_type=item_type,
                                    item_id=item_id,
                                    symbol=item_symbol,
                                    owner_source=owner_source,
                                    state=state,
                                    updated_at=datetime.datetime.now(),
                                )
                            )
                        saved += 1

                    # 官方要求：全局共享保存时清理同 item_id 的非全局脏副本
                    if sharing_mode == TV_STORAGE_SHARING_GLOBAL:
                        session.query(TableByTVDrawingItems).filter(
                            TableByTVDrawingItems.client_id == client_id,
                            TableByTVDrawingItems.user_id == user_id,
                            TableByTVDrawingItems.item_type == item_type,
                            TableByTVDrawingItems.item_id == item_id,
                            TableByTVDrawingItems.sharing_mode
                            != TV_STORAGE_SHARING_GLOBAL,
                        ).delete(synchronize_session=False)

            session.commit()

        return {"saved": saved, "deleted": deleted}

    # ------------------------------------------------------------------
    # 回测学习记录
    # ------------------------------------------------------------------
    def backtest_record_save(self, summary: dict, trades: list) -> int:
        """保存回测汇总与交易明细（按 session_key 幂等），返回记录 id
        summary 需含 user_id（归属用户；None/缺省视为 admin 之外的历史数据）"""
        with self.Session() as session:
            exists = (
                session.query(TableByBacktestRecord)
                .filter(TableByBacktestRecord.session_key == summary["session_key"])
                .first()
            )
            if exists is not None:
                return int(exists.id)

            record = TableByBacktestRecord(**summary, dt=datetime.datetime.now())
            session.add(record)
            session.flush()

            now = datetime.datetime.now()
            for seq, trade in enumerate(trades):
                session.add(
                    TableByBacktestTrade(
                        record_id=record.id,
                        seq=seq,
                        trade_time=trade.get("time", ""),
                        direction=trade.get("direction", ""),
                        price=trade.get("price", 0.0),
                        qty=trade.get("qty", 0),
                        pnl=trade.get("pnl", 0.0),
                        dt=now,
                    )
                )
            session.commit()
            return int(record.id)

    def backtest_record_id_by_session(self, session_key: str, user_id: int = None):
        # 按会话id查询已保存的回测记录 id，不存在返回 None
        # 传 user_id 时仅匹配本人记录（防止跨用户探测他人 session_key）
        if not session_key:
            return None
        with self.Session() as session:
            _q = session.query(TableByBacktestRecord.id).filter(
                TableByBacktestRecord.session_key == session_key
            )
            if user_id is not None:
                _q = _q.filter(TableByBacktestRecord.user_id == user_id)
            record = _q.first()
            return int(record[0]) if record is not None else None

    def backtest_record_list(
        self, limit: int = 200, user_id: int = None
    ) -> list[TableByBacktestRecord]:
        # 回测记录列表，最新的在前；传 user_id 时仅返回本人记录
        with self.Session() as session:
            _q = session.query(TableByBacktestRecord)
            if user_id is not None:
                _q = _q.filter(TableByBacktestRecord.user_id == user_id)
            return (
                _q.order_by(TableByBacktestRecord.id.desc()).limit(limit).all()
            )

    def backtest_record_get(self, record_id: int, user_id: int = None):
        # 获取单条回测记录与交易明细，不存在时返回 (None, [])
        # 传 user_id 时仅允许取本人记录（防跨用户 IDOR）
        with self.Session() as session:
            _q = session.query(TableByBacktestRecord).filter(
                TableByBacktestRecord.id == record_id
            )
            if user_id is not None:
                _q = _q.filter(TableByBacktestRecord.user_id == user_id)
            record = _q.first()
            if record is None:
                return None, []
            trades = (
                session.query(TableByBacktestTrade)
                .filter(TableByBacktestTrade.record_id == record_id)
                .order_by(TableByBacktestTrade.seq.asc())
                .all()
            )
            return record, trades

    def backtest_record_stats(self, user_id: int = None) -> dict:
        # 回测学习统计：学习次数、交易成功率、累计盈亏等；传 user_id 时仅统计本人
        with self.Session() as session:
            _base = session.query(TableByBacktestRecord)
            if user_id is not None:
                _base = _base.filter(TableByBacktestRecord.user_id == user_id)
            total_count = _base.with_entities(func.count(TableByBacktestRecord.id)).scalar() or 0
            profit_count = (
                _base.with_entities(func.count(TableByBacktestRecord.id))
                .filter(TableByBacktestRecord.profit > 0)
                .scalar()
                or 0
            )
            total_profit = (
                _base.with_entities(func.sum(TableByBacktestRecord.profit)).scalar() or 0.0
            )
            avg_profit_rate = (
                _base.with_entities(func.avg(TableByBacktestRecord.profit_rate)).scalar()
                or 0.0
            )
            total_close_count = (
                _base.with_entities(func.sum(TableByBacktestRecord.close_count)).scalar() or 0
            )
            total_win_count = (
                _base.with_entities(func.sum(TableByBacktestRecord.win_count)).scalar() or 0
            )

        trade_win_rate = (
            round(total_win_count / total_close_count * 100, 2)
            if total_close_count
            else 0.0
        )
        return {
            "total_count": int(total_count),
            "profit_count": int(profit_count),
            "loss_count": int(total_count) - int(profit_count),
            "total_profit": round(float(total_profit), 2),
            "avg_profit_rate": round(float(avg_profit_rate), 2),
            "total_close_count": int(total_close_count),
            "total_win_count": int(total_win_count),
            "trade_win_rate": trade_win_rate,
        }

    def cache_get(self, key: str):
        with self.Session() as session:
            # 获取当前时间戳
            now = int(time.time())
            # 获取缓存数据
            cache = session.query(TableByCache).filter(TableByCache.k == key).first()
            # 缓存数据存在，且缓存数据未过期
            if cache and (cache.expire == 0 or cache.expire > now):
                return json.loads(cache.v)
            # 缓存数据不存在，或缓存数据已过期
            # 删除过期缓存数据，expire_time != 0 and expire_time < now
            session.query(TableByCache).filter(
                TableByCache.expire != 0, TableByCache.expire < now
            ).delete()
            session.commit()

        return None

    def cache_set(self, key: str, val: dict, expire: int = 0):
        with self.Session() as session:
            session.query(TableByCache).filter(TableByCache.k == key).delete()
            cache = TableByCache(k=key, v=json.dumps(val), expire=expire)
            session.add(cache)
            session.commit()

        return True

    def cache_del(self, key: str):
        with self.Session() as session:
            session.query(TableByCache).filter(TableByCache.k == key).delete()
            session.commit()

        return True

    # ===================== 用户管理（多用户模式） =====================

    def user_add(
        self,
        username: str,
        password: str,
        role: str = "user",
        level: str = "free",
        token_quota: int = 0,
        max_login_ips: int = 3,
        start_dt=None,
        expiry_dt=None,
    ):
        """创建用户。用户名或密码为空、用户名已存在时返回 None。"""
        from werkzeug.security import generate_password_hash

        username = (username or "").strip()
        if not username or not password:
            return None
        now = datetime.datetime.now()
        with self.Session() as session:
            if (
                session.query(TableByUser)
                .filter(TableByUser.username == username)
                .first()
                is not None
            ):
                return None
            user = TableByUser(
                username=username,
                pwd_hash=generate_password_hash(password),
                role=role,
                level=level,
                is_active=True,
                token_quota=token_quota or 0,
                max_login_ips=max_login_ips if max_login_ips is not None else 3,
                created_dt=now,
                start_dt=start_dt or now,
                # free 试用期缺省 7 天（开通日起）；显式传入的 expiry_dt 优先
                expiry_dt=expiry_dt
                or (
                    (start_dt or now) + datetime.timedelta(days=7)
                    if (level or "").lower() == "free"
                    else None
                ),
            )
            session.add(user)
            session.commit()
            session.refresh(user)
            return user

    def user_get(self, user_id: int):
        with self.Session() as session:
            return (
                session.query(TableByUser)
                .filter(TableByUser.id == user_id)
                .first()
            )

    def user_get_by_name(self, username: str):
        with self.Session() as session:
            return (
                session.query(TableByUser)
                .filter(TableByUser.username == username)
                .first()
            )

    def user_list(self) -> list:
        with self.Session() as session:
            return (
                session.query(TableByUser)
                .order_by(TableByUser.id.asc())
                .all()
            )

    def user_update(self, user_id: int, **fields):
        """
        更新用户字段。可更新：username/role/level/is_active/token_quota/
        max_login_ips/start_dt/expiry_dt/password（明文，自动哈希）。
        存在字段外的 key 时抛 ValueError，防止误写。
        """
        from werkzeug.security import generate_password_hash

        allowed = {
            "username", "role", "level", "is_active", "token_quota",
            "max_login_ips", "start_dt", "expiry_dt", "password",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"不允许更新的字段：{unknown}")
        if "username" in fields:
            fields["username"] = (fields["username"] or "").strip()
        if "password" in fields:
            fields["pwd_hash"] = generate_password_hash(fields.pop("password"))
        with self.Session() as session:
            user = (
                session.query(TableByUser)
                .filter(TableByUser.id == user_id)
                .first()
            )
            if user is None:
                return False
            for k, v in fields.items():
                setattr(user, k, v)
            session.commit()
            return True

    # 删除用户时必须级联清理的 per-user 数据表（多用户数据隔离铁律：
    # SQLite 会复用被删的最大自增 id，残留数据会被同 id 新用户继承 → 隔离击穿）
    _USER_PURGE_TABLES = (
        TableByZxGroup,
        TableByZixuan,
        TableByAlertTask,
        TableByAlertRecord,
        TableByTVMarks,
        TableByTVMarksPrice,
        TableByOrder,
        TableByTVCharts,
        TableByTVDrawingItems,
        TableByTVDrawingTemplates,
        TableByTVChartTemplates,
        TableByAIAnalyse,
        TableByAIPrediction,
        TableByAIMemoAnalyse,
        TableByTokenUsage,
        TableByLoginSession,
    )

    def user_del(self, user_id: int) -> bool:
        """删除用户（admin 不允许删除，由调用方保证）；
        级联清理该用户全部 per-user 数据行（自选/监控/TV/AI/流水），
        防止 SQLite 复用 id 后新用户继承前任数据。"""
        with self.Session() as session:
            user = (
                session.query(TableByUser)
                .filter(TableByUser.id == user_id)
                .first()
            )
            if user is None or user.role == "admin":
                return False
            # 注意：必须用 session 自身连接探测，inspect(engine) 会另开/复用底层
            # 连接（SQLite SingletonThreadPool 同一连接），探测即回滚当前事务
            inspector = inspect(session.connection())
            for table in self._USER_PURGE_TABLES:
                # 部分环境/测试仅建子集表：不存在的表跳过
                if not inspector.has_table(table.__tablename__):
                    continue
                session.query(table).filter(table.user_id == user_id).delete(
                    synchronize_session=False
                )
            session.delete(user)
            session.commit()
            return True

    # ===================== 登录会话登记 =====================

    def session_add(self, session_id: str, user_id: int, username: str, ip: str = ""):
        """登记一条服务端登录会话（session 安全加强：超时/单点/踢下线判定依据）。"""
        now = datetime.datetime.now()
        with self.Session() as session:
            session.add(
                TableByLoginSession(
                    session_id=session_id,
                    user_id=user_id,
                    username=username,
                    ip=ip,
                    created_dt=now,
                    last_active_dt=now,
                )
            )
            session.commit()
        return True

    def session_get(self, session_id: str):
        with self.Session() as session:
            return (
                session.query(TableByLoginSession)
                .filter(TableByLoginSession.session_id == session_id)
                .first()
            )

    def session_touch(self, session_id: str):
        """滑动窗口：刷新会话最后活跃时间。"""
        with self.Session() as session:
            n = (
                session.query(TableByLoginSession)
                .filter(TableByLoginSession.session_id == session_id)
                .update({"last_active_dt": datetime.datetime.now()})
            )
            session.commit()
        return n > 0

    def session_del(self, session_id: str) -> bool:
        with self.Session() as session:
            n = (
                session.query(TableByLoginSession)
                .filter(TableByLoginSession.session_id == session_id)
                .delete()
            )
            session.commit()
        return n > 0

    def session_del_by_user(self, user_id: int, exclude: str = "") -> int:
        """删除某用户全部会话（踢下线/单点登录/删用户级联）。
        exclude 指定的 session_id 保留（单点登录保留最新会话）。"""
        with self.Session() as session:
            q = session.query(TableByLoginSession).filter(
                TableByLoginSession.user_id == user_id
            )
            if exclude:
                q = q.filter(TableByLoginSession.session_id != exclude)
            n = q.delete(synchronize_session=False)
            session.commit()
        return n

    def session_list_by_user(self, user_id: int) -> list:
        with self.Session() as session:
            return (
                session.query(TableByLoginSession)
                .filter(TableByLoginSession.user_id == user_id)
                .order_by(TableByLoginSession.last_active_dt.desc())
                .all()
            )

    def session_list_all(self) -> list:
        """全量登录会话（在线用户视图，按最后活跃倒序）。"""
        with self.Session() as session:
            return (
                session.query(TableByLoginSession)
                .order_by(TableByLoginSession.last_active_dt.desc())
                .all()
            )

    def session_del_all(self) -> int:
        """清空全部会话（服务器重启登出）。"""
        with self.Session() as session:
            n = session.query(TableByLoginSession).delete(synchronize_session=False)
            session.commit()
        return n

    # ===================== 用户操作日志 =====================

    def user_log_add(
        self, user_id: int, username: str, action: str, detail: str = "", ip: str = ""
    ):
        with self.Session() as session:
            session.add(
                TableByUserLog(
                    user_id=user_id,
                    username=username,
                    action=action,
                    detail=detail or "",
                    ip=ip or "",
                    dt=datetime.datetime.now(),
                )
            )
            session.commit()
        return True

    def user_log_query(
        self,
        user_id: int = None,
        action: str = None,
        keyword: str = None,
        start_dt=None,
        end_dt=None,
        page: int = 1,
        limit: int = 20,
    ):
        """
        分页查询用户日志。keyword 对 detail / username 做 LIKE 模糊匹配。
        :return: (list[dict], total)
        """
        with self.Session() as session:
            q = session.query(TableByUserLog)
            if user_id is not None:
                q = q.filter(TableByUserLog.user_id == user_id)
            if action:
                q = q.filter(TableByUserLog.action == action)
            if start_dt is not None:
                q = q.filter(TableByUserLog.dt >= start_dt)
            if end_dt is not None:
                q = q.filter(TableByUserLog.dt <= end_dt)
            if keyword:
                kw = f"%{keyword}%"
                q = q.filter(
                    or_(
                        TableByUserLog.detail.like(kw),
                        TableByUserLog.username.like(kw),
                    )
                )
            total = q.count()
            rows = (
                q.order_by(TableByUserLog.dt.desc(), TableByUserLog.id.desc())
                .offset((page - 1) * limit)
                .limit(limit)
                .all()
            )
            data = [
                {
                    "id": _r.id,
                    "user_id": _r.user_id,
                    "username": _r.username,
                    "action": _r.action,
                    "detail": _r.detail,
                    "ip": _r.ip,
                    "dt": _r.dt.strftime("%Y-%m-%d %H:%M:%S") if _r.dt else "",
                }
                for _r in rows
            ]
        return data, total

    def user_login_ips(self, user_id: int, days: int = 30) -> list:
        """近 days 天内成功登录（action='login'）的不同 IP 列表。"""
        since = datetime.datetime.now() - datetime.timedelta(days=days)
        with self.Session() as session:
            rows = (
                session.query(TableByUserLog.ip)
                .filter(
                    TableByUserLog.user_id == user_id,
                    TableByUserLog.action == "login",
                    TableByUserLog.dt >= since,
                    TableByUserLog.ip != "",
                )
                .distinct()
                .all()
            )
        return sorted({_r[0] for _r in rows})

    # ===================== token 用量流水 =====================

    def token_usage_add(
        self,
        user_id: int,
        biz_type: str,
        model: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
    ):
        with self.Session() as session:
            session.add(
                TableByTokenUsage(
                    user_id=user_id,
                    biz_type=biz_type,
                    model=model,
                    prompt_tokens=prompt_tokens or 0,
                    completion_tokens=completion_tokens or 0,
                    total_tokens=total_tokens or 0,
                    dt=datetime.datetime.now(),
                )
            )
            session.commit()
        return True

    def token_usage_daily_count(self, user_id: int, day=None) -> int:
        """某自然日的 AI 调用次数（流水行数；day 缺省为今天）。vip 按此限次。"""
        day = day or datetime.date.today()
        start = datetime.datetime(day.year, day.month, day.day)
        end = start + datetime.timedelta(days=1)
        with self.Session() as session:
            return (
                session.query(TableByTokenUsage)
                .filter(
                    TableByTokenUsage.user_id == user_id,
                    TableByTokenUsage.dt >= start,
                    TableByTokenUsage.dt < end,
                )
                .count()
            )

    def token_usage_month_tokens(self, user_id: int, year: int = None, month: int = None) -> int:
        """某自然月的 token 合计（缺省当月）。plus_vip 按此限额度。"""
        now = datetime.datetime.now()
        year = year or now.year
        month = month or now.month
        start = datetime.datetime(year, month, 1)
        end = (
            datetime.datetime(year + 1, 1, 1)
            if month == 12
            else datetime.datetime(year, month + 1, 1)
        )
        with self.Session() as session:
            value = (
                session.query(func.sum(TableByTokenUsage.total_tokens))
                .filter(
                    TableByTokenUsage.user_id == user_id,
                    TableByTokenUsage.dt >= start,
                    TableByTokenUsage.dt < end,
                )
                .scalar()
            )
        return int(value or 0)

    def token_usage_month_count(self, user_id: int, year: int = None, month: int = None) -> int:
        """某用户某自然月的 AI 调用次数（缺省当月）。"""
        now = datetime.datetime.now()
        year = year or now.year
        month = month or now.month
        start = datetime.datetime(year, month, 1)
        end = (
            datetime.datetime(year + 1, 1, 1)
            if month == 12
            else datetime.datetime(year, month + 1, 1)
        )
        with self.Session() as session:
            return (
                session.query(TableByTokenUsage)
                .filter(
                    TableByTokenUsage.user_id == user_id,
                    TableByTokenUsage.dt >= start,
                    TableByTokenUsage.dt < end,
                )
                .count()
            )

    def token_usage_daily_count_all(self, day=None) -> int:
        """全系统某自然日的 AI 调用次数（流水行数；day 缺省为今天）。"""
        day = day or datetime.date.today()
        start = datetime.datetime(day.year, day.month, day.day)
        end = start + datetime.timedelta(days=1)
        with self.Session() as session:
            return (
                session.query(TableByTokenUsage)
                .filter(
                    TableByTokenUsage.dt >= start,
                    TableByTokenUsage.dt < end,
                )
                .count()
            )

    def token_usage_month_all(self, year: int = None, month: int = None) -> dict:
        """全系统某自然月的 AI 用量聚合（缺省当月）。
        :return: {"count": 调用次数, "tokens": token 合计}
        """
        now = datetime.datetime.now()
        year = year or now.year
        month = month or now.month
        start = datetime.datetime(year, month, 1)
        end = (
            datetime.datetime(year + 1, 1, 1)
            if month == 12
            else datetime.datetime(year, month + 1, 1)
        )
        with self.Session() as session:
            q = session.query(TableByTokenUsage).filter(
                TableByTokenUsage.dt >= start,
                TableByTokenUsage.dt < end,
            )
            count = q.count()
            tokens = q.with_entities(
                func.sum(TableByTokenUsage.total_tokens)
            ).scalar()
        return {"count": int(count), "tokens": int(tokens or 0)}

    def user_log_count_since(self, since_dt, action: str = None) -> int:
        """since_dt 之后的用户日志条数（action 可选过滤）。"""
        with self.Session() as session:
            q = session.query(TableByUserLog).filter(TableByUserLog.dt >= since_dt)
            if action:
                q = q.filter(TableByUserLog.action == action)
            return q.count()

    def token_usage_list(self, user_id: int, page: int = 1, limit: int = 20):
        """用户的 token 用量明细分页（我的账户页展示）。"""
        with self.Session() as session:
            q = session.query(TableByTokenUsage).filter(
                TableByTokenUsage.user_id == user_id
            )
            total = q.count()
            rows = (
                q.order_by(TableByTokenUsage.dt.desc(), TableByTokenUsage.id.desc())
                .offset((page - 1) * limit)
                .limit(limit)
                .all()
            )
            data = [
                {
                    "id": _r.id,
                    "biz_type": _r.biz_type,
                    "model": _r.model,
                    "prompt_tokens": _r.prompt_tokens,
                    "completion_tokens": _r.completion_tokens,
                    "total_tokens": _r.total_tokens,
                    "dt": _r.dt.strftime("%Y-%m-%d %H:%M:%S") if _r.dt else "",
                }
                for _r in rows
            ]
        return data, total



db: DB = DB()

if __name__ == "__main__":
    db = DB()

    # db.klines_tables("a", "SH.111111")
    # print("Done")

    # # 增加自选股票
    # db.zx_add_group_stock("a", "我的持仓", "SH.000001", "上证指数", "", "red", location="top")
    # db.zx_add_group_stock("a", "我的持仓", "SH.600519", "贵州茅台", "", "green", location="top")

    # # 获取自选股下的股票代码
    # stocks = db.zx_get_group_stocks("a", "我的持仓")
    # for s in stocks:
    #     print(s.stock_code, s.stock_name, s.stock_color, s.position)

    # db.zx_update_stock_color("a", "我的持仓", "SH.600519", "yellow")
    # db.zx_update_stock_name("a", "我的持仓", "SH.600519", "贵州茅台[yyds]")
    # db.zx_stock_sort_top("a", "我的持仓", "SH.000001")
    # db.zx_stock_sort_bottom("a", "我的持仓", "SH.000001")

    # # 获取自选股下的股票代码
    # stocks = db.zx_get_group_stocks("a", "我的持仓")
    # for s in stocks:
    #     print(s.stock_code, s.stock_name, s.stock_color, s.position)

    # group = db.zx_query_group_by_code("a", "SH.000001")
    # print(group)

    # 订单测试
    # db.order_save(
    #     "a", "SH.000001", "上证指数", "buy", 3100.0, 100, "测试订单", datetime.datetime.now()
    # )
    # orders = db.order_query_by_code("a", "SH.000001")
    # for o in orders:
    #     print(
    #         o.market,
    #         o.stock_code,
    #         o.stock_name,
    #         o.order_type,
    #         o.order_price,
    #         o.order_amount,
    #         o.order_memo,
    #         o.dt,
    #     )
    # db.order_clear_by_code("a", "SH.000001")

    # 提醒任务测试
    # db.task_save(
    #     "a",
    #     "测试提醒任务",
    #     "我的持仓",
    #     "5m,30m",
    #     5,
    #     "up,down",
    #     "1buy,1sell",
    #     "1buy,2sell",
    #     "",
    #     "",
    #     "",
    #     1,
    #     1,
    # )
    # db.task_update(
    #     "a",
    #     "测试提醒任务",
    #     "我的持仓",
    #     "5m,15m",
    #     10,
    #     "up,down",
    #     "1buy,1sell",
    #     "1buy,2sell",
    #     "up",
    #     "xd,pz,qs",
    #     "1buy,",
    #     1,
    #     1,
    # )
    # db.task_delete('a', '测试提醒任务')
    # tasks = db.task_query("a")
    # for t in tasks:
    #     print(t.market, t.task_name, t.zx_group, t.frequencys, t.interval_minutes, t.dt)

    # 警报提醒
    # db.alert_record_save(
    #     "a",
    #     "SH.000001",
    #     "上证指数",
    #     "5m",
    #     "触发提醒",
    #     "笔完成",
    #     "TD",
    #     fun.str_to_datetime("2024-12-16 00:12:00"),
    # )

    # records = db.alert_record_query("a")
    # for r in records:
    #     print(
    #         r.market, r.stock_code, r.stock_name, r.frequency, r.alert_msg, r.alert_dt
    #     )

    # record = db.alert_record_query_by_code(
    #     "a", "SH.000001", "5m", fun.str_to_datetime("2024-12-16 00:12:00")
    # )
    # print(record)
    # print(record.alert_msg)

    # 图表标记
    # db.marks_add("a", "SH.000001", "上证", "", 1234567890, "AB", "测试标记", "cire")
    # marks = db.marks_query("a", "SH.000002")
    # for m in marks:
    #     print(
    #         m.market,
    #         m.stock_code,
    #         m.stock_name,
    #         m.mark_label,
    #         m.mark_tooltip,
    #         m.mark_shape,
    #     )

    # 添加图表标记
    # db.marks_add_by_price(
    #     "a",
    #     "SH.000001",
    #     "上证指数",
    #     "30m",
    #     fun.str_to_timeint("2026-05-22 14:30:00"),
    #     "A",
    #     "测试标记2",
    #     "green",
    #     "red",
    # )
    db.marks_del_by_price("a", "B")

    # 缓存
    # db.cache_set("test", "12312312312312", int(time.time()) + 5)
    # v = db.cache_get("test")
    # print(v)

    # from chanlun.exchange.exchange_tdx import ExchangeTDX
    # ex = ExchangeTDX()
    # ex_klines = ex.klines("SH.000001", "d")
    # print(ex_klines)

    # db.klines_insert("a", "SH.000001", "d", ex_klines)

    # klines = db.klines_query("a", "SH.000001", "d", end_date=datetime.datetime.now())
    # for k in klines[-10:]:
    #     print(k.code, k.f, k.dt, k.o, k.c, k.v)

    # last_dt = db.query_klines_last_datetime("a", "SH.000002", "d")
    # print(last_dt)

    # db.delete_klines("a", "SH.000001", "d")

    # insp = sqlalchemy.inspect(db.engine)
    # codes = ['SHFE.ao', 'DCE.jm', 'DCE.rr', 'DCE.j', 'DCE.v', 'DCE.fb', 'DCE.l', 'CZCE.PM', 'DCE.bb', 'CFFEX.TF', 'SHFE.ss', 'CZCE.RS', 'SHFE.au', 'CZCE.TC', 'DCE.c', 'SHFE.fu', 'CZCE.PF', 'SHFE.al', 'CFFEX.TS', 'DCE.cs', 'SHFE.wr', 'DCE.y', 'INE.sc', 'CZCE.WH', 'CZCE.WS', 'CZCE.PK', 'CZCE.WT', 'CZCE.OI', 'SHFE.ru', 'DCE.eg', 'SHFE.ag', 'INE.bc', 'SHFE.zn', 'CZCE.RI', 'CZCE.ME', 'SHFE.br', 'CZCE.UR', 'INE.lu', 'CZCE.JR', 'CZCE.RM', 'CZCE.SA', 'DCE.lh', 'INE.nr', 'CZCE.SR', 'CZCE.MA', 'SHFE.hc', 'DCE.b', 'CFFEX.TL', 'CFFEX.IH', 'CZCE.ZC', 'CZCE.PX', 'DCE.jd', 'GFEX.si', 'SHFE.sn', 'CZCE.AP', 'CZCE.ER', 'CZCE.RO', 'CFFEX.IM', 'CZCE.FG', 'SHFE.bu', 'CFFEX.IF', 'INE.ec', 'DCE.m', 'CZCE.LR', 'SHFE.cu', 'DCE.a', 'CZCE.TA', 'DCE.pp', 'CZCE.CY', 'SHFE.ni', 'DCE.i', 'SHFE.sp', 'CZCE.SM', 'DCE.pg', 'CZCE.CJ', 'SHFE.pb', 'CFFEX.T', 'CZCE.SH', 'CZCE.SF', 'CFFEX.IC', 'CZCE.CF', 'DCE.eb', 'GFEX.lc', 'DCE.p', 'SHFE.rb']
    # for table in insp.get_table_names():
    #     if table.startswith("futures_"):
    #         print(f"DROP TABLE `{table}`;")

    # record = db.alert_record_query_by_code(
    #     "a", "SZ.300014", "5m", "bi", fun.str_to_datetime("2023-12-25 13:55:00")
    # )
    # print(record)
