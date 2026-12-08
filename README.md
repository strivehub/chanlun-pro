# 缠论市场 WEB 分析工具（开源自研引擎版）

---

[![Documentation Status](https://readthedocs.org/projects/chanlun-pro/badge/?version=latest)](https://chanlun-pro.readthedocs.io/zh_CN/latest/?badge=latest)

基于缠论的市场行情分析工具

[在线缠论分析网址 VIP](http://www.chanlun-trader.com)

[Github 地址](https://github.com/yijixiuxin/chanlun-pro)

[AtomGit 地址](https://atomgit.com/yijixiuxin/chanlun-pro)

[Gitee 地址](https://gitee.com/wang-student/chanlun-pro)

[在线文档](https://chanlun-pro.readthedocs.io/)

[B站视频教程](https://space.bilibili.com/384267873/video)

[更新日志](https://chanlun-pro.readthedocs.io/UPDATE/)

---

## 来源与衍生声明

本工程衍生自开源项目 [chanlun-pro](https://github.com/yijixiuxin/chanlun-pro)，
遵循其原本的 Apache-2.0 开源协议（见 LICENSE 文件），在此对原作者表示感谢。

* **保留自原工程的部分**：行情接口（exchange/）、Web 前端框架、策略/回测
  框架等原有代码结构，以及原工程的 PyArmor 加密核心文件（原样保留，未做修改）；
* **自主改造与新增的部分**：开源自研缠论计算引擎（cl_opensource.py，依据公开
  缠论理论与仓库内明文接口契约独立实现，不依赖加密核心）、计算缓存（CalcCache）、
  图表界面优化、文档等，均由本工程独立开发。

原工程功能与自研部分的边界以上述目录划分为准；如对此有疑问欢迎提 Issue 澄清。

---

## 本版本亮点：开源自研缠论引擎，无需注册授权

本工程在官方版本基础上，完整实现了一套**开源自研缠论引擎**（`CL_ENGINE=opensource`），
**不依赖 `pyarmor.rkey` 授权文件，无需注册即可使用全部功能**：

* **免授权运行**：设置环境变量 `CL_ENGINE=opensource`，`src/chanlun/cl.py` 分发器自动切换到开源自研引擎，
  无需申请/放置任何授权文件；
* **高精度对齐官方引擎**：与官方在线引擎逐票比对 **300 个样本**（100 只股票 × 日/周/30分钟 三周期），
  五项核心指标——笔（bi）、线段（xd）、中枢（zs）、买卖点（mmd）、背驰（bc）——**全部 ≥98% 一致**，
  其中日线笔/线段/中枢/买卖点达 100%（详见 `tests/batch_validate_official.py` 与 `tests/batch_validate_result_3f.csv`）；
* **模块化引擎架构**：引擎按领域拆分为 `src/chanlun/cl_engine/` 包
  （`klines` / `bi` / `utils` / `xd` / `zs` / `mmd` / `idx` 七个 Mixin），
  `cl_opensource.py` 作为组合根门面组装 `CL` 类，结构清晰、易于阅读与二次开发；
* **图表"待确认"信号标记**：尚未确认的笔/线段/买卖点以红色 `?` 标记，悬浮显示发现日与确认日，
  避免把未确认信号当作既成事实；
* **回测买入时机可选**：`buy_delay_mode` 支持 `immediate` / `signal_next` / `confirm_next` 三种模式
  （默认 `confirm_next`，即信号确认后才买入），回测更贴近真实可成交时点；
* **指标说明页面**：Web 端 `/help` 提供各缠论指标的图例与说明，图例与图表配置同源
  （`web/chanlun_chart/cl_app/static/js/chart_config.js`），并内置图例自检面板；
* **可视化策略回测面板**：Web 端 `/backtest_task`（主页菜单「策略回测」）提供任务式回测：
  新建任务（选策略/标的/周期/区间/费率/仓位/买入时机）→ 后台调度执行、实时进度 →
  结果分析（指标卡片、资金曲线、买卖点分类统计、持仓/订单明细、K线复盘），
  任务支持取消 / 重跑 / 删除，结果按需从 pkl 恢复，DB 只存摘要；
* **缠论计算缓存（CalcCache）**：`src/chanlun/calc_cache.py` 以 SQLite 轻量存储计算结果，
  查询时若缓存新鲜（最后一根K线指纹一致）**零计算直接返回**；交易日 17:01 定时对监控列表
  （watchlist）全量重算；盘中增量预热（默认 5 分钟扫描 5m/15m/30m/60m 高频周期，
  总开关默认关闭）；Web 端 `/clcalc` 提供缓存管理页：watchlist 增删改/启停、
  缓存条目状态与手动重算/失效、计算审计（audit_log）查询。
* **K线数据缓存层**：`src/chanlun/kline_cache.py` 行情读取统一走本地缓存，
  读时回填增量拉取（只补缺口不重复下载），锁定盘与代理异常环境下自动降级兜底，
  切换标的/周期秒级出图。
* **双窗口 TradingView 图表**：主页支持双图对比，全量计算接入**进程池**（绕开 GIL）+
  启动预热缓存，冷并发场景下计算耗时大幅缩短；
  背驰气泡为 **DOM 覆盖层**（可拖动、锚点连线随拖动拉伸）、`?` 待确认信号呼吸动画，
  「生成快照」截图自动把背驰/节气/六爻/合率等标注烘焙进图片。
* **24节气与乾卦六爻标注**：日线K线可开启 24 节气标注（开关仅在日线可点）；
  乾卦六爻以笔/线段两级周期状态机标注阶段切换点（潜/见/惕/跃/飞/亢）。
* **合率（趋势一致性）**：日/周/月线上自动对比标的与基准指数同涨同跌比例
  （沪主板→上证指数、科创板→科创50、深市→深证成指、创业板→创业板指），
  图例行右侧一键直读，高度一致（>80%）红显提醒。
* **AI 能力**：AI 预测任务化调用（前端轮询不阻塞）、**预测校准对账闭环**（验证历史预测
  与实际走势并回写 DB）、prompt 系统化拆分与集中管理、自选备注多周期 **AI 分析**
  （天才交易员视角）与历史分析留档。
* **自选组系统**：内置不可删除的「全部」虚拟聚合分组、分组颜色与显示排序、
  可勾选数据列（换手率等）、拖拽排序、备注编辑器（快捷模板 + AI 分析）。
* **策略回测中心**：`/backtest_task` 任务式回测（15 个内置缠论策略、风险控制规则、
  自动前置K线数据准备、逐阶段进度展示、结果分析与K线复盘）。
* **市场情绪模块**：涨停池、情绪脉冲、连板天梯、热榜异动、龙虎榜/龙虎观察、
  资金拓扑、行业矩阵、竞价监控等同花顺数据模块（数据源可用时）。

### 快速开始

```bash
# 1. 安装依赖（建议使用虚拟环境）
pip install -r requirements.txt

# 2. 以开源引擎启动 Web 服务（无需任何授权文件）
# Windows
set CL_ENGINE=opensource
python web/chanlun_chart/app.py
# Linux / macOS
CL_ENGINE=opensource python web/chanlun_chart/app.py

# 3. 浏览器访问 http://127.0.0.1:9900
```

也可以直接使用 `windows_run.bat`（Windows）或 `install_linux.sh` / `install_mac.sh` 一键安装运行，
只需保证启动前设置了 `CL_ENGINE=opensource` 环境变量。

### 关于补丁版 pytdx（必读）

本工程依赖**仓库自带的补丁版 pytdx**（`package/pytdx-1.72r2-py3-none-any.whl`），
**不能用 pip 官方源同名包替代**。`requirements.txt` 已直接指向该 wheel，
正常执行 `pip install -r requirements.txt` 即会自动安装，无需额外操作。

**为什么需要补丁**：官方 pytdx（1.72 及之前）解析股票列表的
`get_security_list` 时，对股票名称使用**严格的 GBK 解码**
（`name_bytes.decode("gbk")`）。TDX 服务器返回的部分名称字节流中存在非标准
GBK 序列，严格解码会抛 `TdxFunctionCallError`，进而导致：

* 拉取沪深全量股票列表时**部分页解析失败**，`all_stocks()` 报错；
* Web 端商品搜索返回空结果（搜索不到任何股票）；
* 行情源健康检查失败，一路兜底切换到 baostock / db，服务行为异常。

补丁版仅改这一处：`decode("gbk", errors="ignore")`——忽略非法字节，其余逻辑
与官方版一致。

**如果此前已经装过官方版 pytdx**，用下面的命令强制替换为补丁版：

```bash
pip install --force-reinstall --no-deps package/pytdx-1.72r2-py3-none-any.whl
```

安装后可用 `pip show pytdx` 验证，补丁版版本号显示为 `1.72.post1`
（wheel 内标记为 `1.72r2`）。替换完成需重启 Web 服务生效。

**本地 wheel 优先策略**：`package/` 目录还为 **ta-lib** 提供了多平台预编译
wheel（cp311–cp314 × Windows/macOS/Linux × x86_64/arm64，无需自行编译 TA-Lib
C 库）。`requirements.txt` 顶部已声明 `--find-links package/`，
并将 ta-lib 约束为本地版本（非 macOS 固定 `0.8.0`；macOS x86_64 允许 `0.8.1`
以兼容旧系统，arm64 自动落回 `0.8.0`），与 `pyproject.toml`（uv 源）的锁定
行为保持一致——**优先以 `package/` 目录内的文件为准**，避免 pip 官方源版本
漂移带来的兼容性问题。

### 工程结构速览

```
src/chanlun/
├── cl.py                 # 引擎分发器：CL_ENGINE=opensource 时切换到开源自研引擎
├── cl_opensource.py      # 开源引擎组合根：CL 类门面 + 默认配置
├── cl_engine/            # 开源引擎实现（按领域拆分的七个 Mixin）
│   ├── klines.py         #   K线包含关系合并
│   ├── bi.py             #   分型与笔
│   ├── xd.py             #   线段（官方算法移植）
│   ├── zs.py             #   中枢
│   ├── mmd.py            #   买卖点
│   ├── idx.py            #   MACD 等指标
│   └── utils.py          #   公共工具
├── cl_bi_replica.py      # 官方笔构造复刻参照（黑盒对照基准，保持单文件不动）
├── calc_cache.py         # 计算缓存（CalcStore：SQLite + 新鲜度短路 + 审计日志）
├── kline_cache.py        # K线数据缓存层（读时回填增量化 + 锁定盘/代理异常兜底）
├── exchange/             # 行情数据源（TDX/baostock/qmt 等）
├── backtesting/          # 回测框架（含 buy_delay_mode 买入时机、策略注册表与任务执行器）
├── tools/                # 工具集
│   ├── trend_sync.py     #   合率（标的 vs 基准指数趋势一致性）
│   ├── jieqi.py          #   24节气
│   ├── qian_stage.py     #   乾卦六爻阶段状态机
│   ├── ai_client.py 等   #   AI 客户端/预测/校准对账/prompt 管理
│   └── ths_*.py          #   同花顺数据模块（涨停池/情绪脉冲/龙虎榜/资金拓扑/行业矩阵等）
└── ...
web/chanlun_chart/        # Flask Web 服务（默认端口 9900）
└── cl_app/
    ├── calc_tasks.py         # 计算缓存定时任务（17:01 全量锚点 + 盘中增量预热）
    ├── calc_cache_routes.py  # /clcalc 缓存管理页路由
    └── ...
tests/                    # 回归与精度验证脚本
```

---

## 功能特性

* 缠论图表展示（双窗口 TradingView 图表、背驰气泡 DOM 覆盖层、快照截图含全部标注）
* 支持市场 : 沪深股市、港股、美股、国内期货、纽约期货、外汇、数字货币 (有数据源皆可接入)
* 行情数据下载 + K线本地缓存层（读时回填增量化，秒级出图）
* 行情监控（背驰、买卖点），可发送飞书或钉钉消息
* 行情回放练习（基于本地行情数据）
* 小周期数据递归计算到高周期图表展示
* 24节气标注（日线）与乾卦六爻周期标注（笔/线段两级状态机）
* 合率：标的与基准指数趋势一致性（日/周/月，自动匹配板块基准）
* 自选组：全部虚拟分组/分组颜色排序/可勾选数据列/拖拽排序/备注+AI分析
* AI 预测与校准对账闭环（任务化调用、历史预测验证回写）
* 选股：缠论多条件 + MACD 等附加指标过滤
* 市场情绪：涨停池、情绪脉冲、连板天梯、热榜异动、龙虎榜、资金拓扑、行业矩阵、竞价等
* 自定义缠论策略进行回测（15 个内置策略 + 风控规则 + 任务化执行与复盘）
* 缠论计算缓存与定时计算（17:01 全量锚点，缓存命中查询零计算等待）
* 全量计算接入进程池 + 启动预热缓存（双窗口冷并发大幅提速）
* 实盘策略交易
* VNPY 策略与实盘支持
* 掘金量化回测与仿真
* TradingView 图表

### 在线网站与本地部署的区别

| | 在线网站 | 本地部署 |
| -- | -------- | -------- |
| 适用人群 | 轻度使用 | 重度缠论爱好者 |
| 技能要求 | 无 | 会 Python 基础编程 |
| 功能 | 图表/监控/选股/历史买卖点等有限功能 | 全部功能，可自由按需求开发 |
| 量化回测 | 不支持 | 支持 |
| 实盘交易 | 不支持 | 支持 |
| 市场 | 沪深、国内期货、纽约期货、数字货币(后期可加入其他市场) | 沪深、港股、美股、国内外期货、外汇、数字货币(可自定义市场) |
| 周期 | 基础周期(1m/5m/15m/30m/60m/d等) | 更多可自定义周期数据 |
| K线 | 2000-2500 根 | 无限制 |
| 数据延迟 | 1分钟内(纽约期货10分钟延迟) | 大多数数据源是实时行情(可加入自己数据源) |
| 价格 | 时长订阅收费 | 免费（开源自研引擎，无需授权） |

### 项目中的计算方法

缠论数据的计算，采用逐Bar方式进行计算，根据当前Bar变化，计算并合并缠论K线，再计算分型、笔、线段、中枢、走势段、背驰、买卖点数据；

再根据下一根K线数据，更新以上缠论数据；

如已经是形成并确认的分型、笔、线段、中枢、走势段等，后续无特殊情况，则不会进行变更；
未确认的信号在图表上以红色 `?` 标记（悬浮显示发现日/确认日），`/help` 页面提供全部指标的图例说明与自检。

如上，程序会给出当下的一个背驰或买卖点信息，至于后续行情如何走，有可能确认，也有可能继续延续，最终背驰或买卖点消失；

这种情况就需要通过其他的辅助加以判断，如均线、布林线等指标，也可以看小级别的走势进行判断，以此来增加成功的概率。

这种计算方式，可以很方便实现增量更新，process_klines 方法可以一直喂数据，内部会判断，已处理的不会重新计算，新K线会重复以上的计算步骤；

在进行策略回测的时候，采用以上的增量计算，可以大大缩减计算时间，从而提升回测的效率；
回测买入时机由 `buy_delay_mode` 控制（`immediate` / `signal_next` / `confirm_next`），避免使用未来数据成交。

在此基础上提供**缠论计算缓存（CalcCache）**：计算结果存入 SQLite（`calc_cache.py`），
查询时缓存新鲜（最后一根K线指纹一致）直接返回，零计算等待；
交易日 17:01 定时对监控列表（watchlist）全量重算覆盖缓存；
盘中增量预热每 5 分钟扫描 5m/15m/30m/60m 高频周期（默认关闭，`/clcalc` 管理页可开启）。
当前缓存条目均为全量计算结果，不失真由「全量重算 = 现有行为」天然保证，
所有计算事件记录于审计日志（audit_log）供追溯。

### 精度验证

引擎以官方在线引擎为基准做了系统性批量比对（`tests/batch_validate_official.py`）：
随机抽取 100 只A股，对 日/周/30分钟 三个周期共 300 个样本，
逐票比对笔、线段、中枢、买卖点、背驰五项指标，**全部 ≥98% 一致**（日线笔/线段/中枢/买卖点 100%）。
每次引擎改动可通过 `tests/bi_rep30_cascade.py`（离线 18 样本五指标应 100%）快速回归。

### 感兴趣可加微信进行了解

> 扫码添加作者微信，备注 ：“chanlun-pro”

### 作者微信

![Wechat](cookbook/docs/img/wx.jpg)

### QQ 群

![QQ](cookbook/docs/img/qq.png)

### 在线网站【缠论交易园】飞书交流群

![飞书](cookbook/docs/img/feishu.jpg)

### 实际运行效果展示

![股票行情页面](cookbook/docs/img/stock.png)

* 支持切换深色与浅色主题
* 支持切换单图或双图模式

**通过掘金量化进行回测**

![掘金量化回测](cookbook/docs/img/my_quant_backtest.png)

**通过 Jupyterlab 进行策略回测，图表展示回测结果；并展示回测标的历史行情，并标注买卖订单，从而进行策略优化**

![策略回测结果查看](cookbook/docs/img/back_test_1.png)

**项目的回测没有资金与仓位管理，每次下单固定金额10W，主要用于测试策略信号的胜率与盈亏比**

![策略回测结果查看](cookbook/docs/img/back_test_2.png)
![策略回测结果查看](cookbook/docs/img/back_test_3.png)
![策略回测结果查看](cookbook/docs/img/back_test_4.png)
![策略回测结果查看](cookbook/docs/img/back_test_5.png)

![监控任务管理](cookbook/docs/img/check.png)
