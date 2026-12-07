# 架构优化走读报告与变更方案（2026-12-06）

> 委托：架构师周末自主走读。原则：理解透彻→方案确认→小步实现→验证闭环；**本批改动均未 commit，由所有者审阅后自行提交**。
> 方法：4 路并行侦察（core / data / exchange / web+backtest）+ 人工复核全部 P0 声称（逐一验证行号与代码），基线测试先跑通再做改动。

---

## 阶段一：变更影响分析表

复核状态：✅=已人工验证；○=侦察报告采信（非 P0）

### A. 正确性缺陷（P0，全部✅已复核）

| # | 变更点 | 涉及位置 | 上游调用 | 下游依赖 | 风险 |
|---|--------|----------|----------|----------|------|
| A1 | TV 价格标记去重删错表：`marks_add_by_price` 去重查删 `TableByTVMarks` 而插入 `TableByTVMarksPrice`，价格标记重复累积不去重 | db.py:1602-1609 | monitor.py 告警标记, web 图表 | TV marks 表 | 中 |
| A2 | `marks_del_by_price` 跨表 WHERE（`TableByTVMarks.market` 与 `TableByTVMarksPrice.mark_label` 混用），删除行为不可预期 | db.py:1647-1652 | web 标记管理 | 同上 | 中 |
| A3 | 钉钉配置函数引用 config 中不存在的 `DINGDING_KEY_*`；`market=="a"` 判断连写两次（HK 分支永不可达）；`send_dd_msg` 全仓零活调用（仅 2 处注释） | utils.py:30-46,70+ | 无活调用 | config.py | 低 |
| A4 | 回测 `run()` 起始过滤不生效：`_dts = [...]` 重绑定循环变量，未写回 `loop_datetime_list` | backtest.py:236-237 | BackTest.run → 任务化回测 | datas.loop_datetime_list | 中 |
| A5 | 预警调度 `args={_t.id}` set 字面量（多参即错）；`interval_minutes>=60` 非整小时退化为 `hour="*/h"`（90 分钟→每小时），语义错误 | alert_tasks.py:45,56 | 预警任务面板 | APScheduler | 中 |
| A6 | 期货 tick 涨跌幅分母用反：`(price-pre_close)/price*100`，对照 tdx.py:491 正确为 `/昨收`；`all_ticks` 同款 | exchange_tdx_futures.py:344-352,399-407 | 自选/行情页 | Tick.rate 展示 | 中 |
| A7 | `TableByZxGroup`/动态 `TableByKlines` 的 `__table_args__` 二次赋值覆盖 UniqueConstraint（当前由复合主键兜底未爆雷，属隐性失守） | db.py:253-263,712-727 | 建表/迁移 | MySQL 唯一键 | 低 |

### B. 本批实施的结构性优化（○，低风险高确定性）

| # | 变更点 | 涉及位置 | 风险 |
|---|--------|----------|------|
| B1 | 测试基础设施：根 conftest.py 统一注入 src 到 sys.path（现状各测试文件自行 insert，pytest 组合运行时 ModuleNotFoundError） | tests/ | 低 |
| B2 | `query_cl_chart_config` 每次调用重建 ~100 键默认字典 → 提为模块常量+返回深拷贝 | cl_utils.py:299-395 | 低 |
| B3 | `set_cl_chart_config` if/else 两分支代码完全相同 → 合并（死分支） | cl_utils.py:424-428 | 低 |
| B4 | TDX `to_tdx_code`/`stock_info` 对 5000+ 股票线性扫描 → 建 dict 索引 | exchange_tdx.py:176-208,396-418 | 低 |
| B5 | kline_cache 硬编码 kline_sync 私有标记文件路径（复制粘贴双份，布局改动会静默失配）→ kline_sync 暴露 `clear_hist_mark()` 收口 | kline_cache.py:116-123, kline_sync.py:160-167 | 低（有 T12 现成测试） |
| B6 | `fun.singleton` 非线程安全 → 加锁 | fun.py:102-111 | 低 |
| B7 | `cl.py` 引擎未显式设置时无任何提示（MEMORY 已记录用户多次踩坑）→ 打印当前引擎 warning | cl.py:17-18 | 低 |

### C. 确认存在但本批不做（记录决策理由）

| 候选 | 理由 |
|------|------|
| DB God Class 拆分（8 域 ~90 方法） | 收益高但调 `from chanlun.db import db` 全仓都是，回归面大；建议后续以"组合委派"渐进拆，单独规划 |
| cl_engine/mmd `_replay_mmds` O(n²) 前缀重放加力度缓存 | 官方 replica 语义核心，须先建性能基准证明热点与优化等价性，周末无人值守不冒险 |
| cl_app 1737 行路由 Blueprint 拆分 | 纯机械但 diff 巨大，所有者 review 成本高，宜单独批次 |
| Tornado ioloop 被 xuangu/backtest 长任务阻塞 | 调度模型级改造（长 job 移出 ioloop 线程），需真实环境多日观察验证 |
| tq 共享缓存 df 原位改写、convert 函数族原位修改入参 | 属 tq/多市场行为改造，需针对性回归 |
| replica(cl_bi_replica 2678 行)文件拆分、xd.py 反编译残留重命名 | 官方语义保护优先，只可加注释不动逻辑 |
| 交易所死模块（rd.py/zb 等）、exchange 基类默认实现 | 删除/接口变更需所有者确认使用面 |

---

## 阶段二：方案设计（A/B 两批，每项含回归防护）

### A1+A2 价格标记错表修复
- 修改前（db.py:1602）：去重 `.filter(TableByTVMarks...)` → 插入 `TableByTVMarksPrice`
- 修改后：去重 filter 全部改 `TableByTVMarksPrice.*`；`marks_del_by_price` filter 统一 `TableByTVMarksPrice.market == market`
- 回归防护：新增 `tests/test_db_marks_price.py`——内存 sqlite 建表后：同 mark_label 重复 add 仅 1 行；del_by_price 只删价格标记且不影响普通 marks。现有 zixuan/自选测试跑通。

### A3 钉钉死代码删除
- 删除 `utils.py` 的 `config_get_dingding_keys`/`send_dd_msg`（全仓零活调用，config 无对应键，保留必炸）
- 回归防护：`grep DINGDING` 源码零残留（注释除外）；`import chanlun.utils` 成功；feishu 函数不动。

### A4 回测起始过滤生效
- 修改前（backtest.py:236）：`for _dts in ...: _dts = [...]`（重绑定，无效）
- 修改后：`for _k, _dts in ...: self.datas.loop_datetime_list[_k] = [d for d in _dts if d >= begin_start_dt]`
- 回归防护：默认路径 `begin_start_dt=None` 不受影响；新增单测用 Fake datas 验证过滤写回；`loop_callback_fun` 后的 `code` 引用检查（空 codes 防护）。

### A5 预警调度修复
- `args={_t.id}` → `args=[_t.id]`；≥60 分钟分支改 `trigger="interval", minutes=_t.interval_minutes`（精确间隔，覆盖 90/125 等非整小时），保留 misfire_grace_time
- 回归防护：新增单测 mock scheduler.add_job 校验 trigger/args/间隔参数对 15/60/90 分钟三组输入正确。

### A6 期货 tick 涨跌幅分母修正
- 修改后：`(price - pre_close) / pre_close * 100`（`all_ticks` 用 `ZuoJie`），与 exchange_tdx.py:491 口径一致
- 回归防护：新增单测构造报价 dict 验证 rate 数值（昨收 100/现价 110 → 10.0）。

### A7 `__table_args__` 合并
- 修改后：`__table_args__ = (UniqueConstraint(...), {"mysql_collate": "utf8mb4_general_ci"})`（dict 形式与元组形式合并）
- 回归防护：单测断言 `TableByZxGroup.__table__.constraints` 含唯一约束；启动建表/已有库迁移不报错（幂等迁移逻辑未动）。

### B1~B7 说明
- B1 根 conftest.py：`sys.path.insert(0, src)`，各测试文件已有 insert 不冲突，解决组合运行收集失败。
- B2 默认配置字典提为 `_DEFAULT_CHART_CONFIG` 模块常量，`query_cl_chart_config` 返回 `copy.deepcopy` 防调用方改写污染共享常量（行为等价：原实现每次新建）。单测：两次调用相互独立修改不串扰。
- B4 索引：模块级惰性 `_stocks_index: dict[code->row]`，查不到走原兜底逻辑；单测验证映射正确性。
- B5 `kline_sync.clear_hist_mark(market, code, freq)` 为唯一路径构造方，kline_cache invalidate 调用它；现有 `tests/test_kline_cache.py` T8/T12 直接回归。
- B6 `fun.singleton` 内加 `threading.Lock`；单测 8 线程并发首调仅一实例。
- B7 `cl.py` 在 `CL_ENGINE` 未设置时 `logging.warning` 提示当前引擎与设置方式，不改默认值。

### 待确认问题（所有者周一裁决）
1. A4 修复使 `begin_start_dt` 首次真正生效——此前所有调用该参数的回测结果可能变化。经查任务化回测 task_runner 实际传入该参数吗？（实现前已核对调用面；若仅交互式回测 UI 使用，影响面可控）
2. A5 改 interval trigger 后，预警任务在面板上"下次运行时间"显示格式会变，是否接受
3. C 表中未做项是否排期

---

## 阶段三~五结果（已回填，2026-12-06）

### 变更清单（14 文件 + 2 新增，全部未 commit）

| 文件 | 变更 |
|------|------|
| src/chanlun/db.py | A1/A2 marks 错表修复；A7 `__table_args__` 合并（ZxGroup + 动态 Klines 两处） |
| src/chanlun/utils.py | A3 删除钉钉死代码（config_get_dingding_keys/send_dd_msg）；飞书 keys 返回拷贝防污染全局 |
| src/chanlun/backtesting/backtest.py | A4 提取 `filter_loop_datetimes()` 并写回生效 |
| web/chanlun_chart/cl_app/alert_tasks.py | A5 args=[id] + interval 触发器（90 分钟等非整小时精确执行） |
| src/chanlun/exchange/exchange_tdx_futures.py | A6 提取 `calc_tick_rate()` 分母修为昨收（ticks/all_ticks 两处） |
| src/chanlun/exchange/exchange_tdx.py | B4 `g_all_stocks_index` dict 索引替代 5000+ 股线性扫描 |
| src/chanlun/cl_utils.py | B2 `_DEFAULT_CHART_CONFIG` 模块常量 + `merge_default_chart_config()` 深拷贝；B3 死分支合并 |
| src/chanlun/kline_cache.py / kline_sync.py | B5 提取 `hist_mark_file()`/`clear_hist_mark()` 收口标记文件路径 |
| src/chanlun/fun.py | B6 singleton 双检锁 |
| src/chanlun/cl.py | B7 未设置 CL_ENGINE 时 warning 提示 |
| src/chanlun/tools/ai_client.py | 附带修复：`_PROVIDER_DEFAULT_URLS` 按 provider 回填默认 URL（存量失败测试 TDD 修复） |
| tests/test_ai_predict.py | 补 CL_ENGINE/src 路径头（原收集即崩）；末端点期望值对齐 c408e101 有意的 ×5 拉伸并注释 |
| **新增** tests/test_arch_optim.py | 10 个测试用例覆盖 A1-A7/B2/B5/B6 |
| **新增** conftest.py | B1 根级 sys.path 注入，修复多文件组合运行收集失败 |
| **新增** ARCH_OPT_REVIEW.md | 本报告 |

### 验证结果
- `py_compile` 全部通过；无新增 warning（cl.py 提示为功能性日志非告警）
- 新增套件 10/10 通过；全量回归 `37 passed`（test_arch_optim/test_kline_cache/test_cl_opensource/test_buy_delay_mode/test_ai_client/test_ai_predict，此前基线为 18 passed + 1 failed，现在零失败）
- 冒烟：全部改动模块 `CL_ENGINE=opensource` 下可正常 import
- 顺带消灭的存量失败：ai_client 2 个（默认 URL 缺失）、ai_predict 1 个（测试与 c408e101 实现脱节且从未跑通过）

### 遗留事项（需人工/后续批次）
1. **A4 行为变化确认**：`begin_start_dt` 此前完全无效，现在过滤真正生效——当前无调用方传参，零影响；未来有调用方时结果与参数语义一致
2. **A5 显示变化**：预警任务"下次运行时间"从整点对齐变为 start_date 起算的固定间隔
3. C 表未做项（DB 拆分、mmd O(n²) 缓存、路由 Blueprint、ioloop 阻塞等）建议按表逐批排期

### 回退方案
所有改动均在未提交的工作区：`git checkout -- <文件>` 逐文件回退即可；新增文件（conftest.py/tests/test_arch_optim.py/ARCH_OPT_REVIEW.md）直接删除。各变更点相互独立，可按文件粒度单独保留或回退。
