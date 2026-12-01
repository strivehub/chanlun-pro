// 常量定义：CHART_CONFIG 由 chart_config.js 提供（与 /help 指标说明页共用同一份颜色配置）

// 防抖函数
function debounce(func, wait) {
  let timeout;
  return function (...args) {
    clearTimeout(timeout);
    timeout = setTimeout(() => func.apply(this, args), wait);
  };
}

// 图表工具类
const ChartUtils = {
  // 创建图表形状
  createShape(chart, points, options = {}) {
    const defaults = {
      lock: true,
      disableSelection: true,
      disableSave: true,
      disableUndo: true,
      showInObjectsTree: false,
      overrides: {},
    };

    const config = { ...defaults, ...options };
    return config.shape === "trend_line" ||
      config.shape === "rectangle" ||
      config.shape === "circle"
      ? chart.createMultipointShape(points, config)
      : chart.createShape(points, config);
  },

  // 创建分型点
  createFxShape(chart, fx, options = {}) {
    const color =
      fx.text === "ding" ? CHART_CONFIG.COLORS.DING : CHART_CONFIG.COLORS.DI;
    return this.createShape(chart, fx.points, {
      shape: "circle",
      overrides: {
        backgroundColor: color,
        color: color,
        linewidth: 4,
        ...options.overrides,
      },
      ...options,
    });
  },

  // 创建线段
  createLineShape(chart, line, options = {}) {
    return this.createShape(chart, line.points, {
      shape: "trend_line",
      overrides: {
        linestyle: parseInt(line.linestyle) || 0,
        linewidth: options.linewidth || 1,
        linecolor: options.color || CHART_CONFIG.COLORS.BI,
        ...options.overrides,
      },
      ...options,
    });
  },

  // 创建中枢
  createZhongshuShape(chart, zs, options = {}) {
    return this.createShape(chart, zs.points, {
      shape: "rectangle",
      overrides: {
        linestyle: parseInt(zs.linestyle) || 0,
        linewidth: options.linewidth || 1,
        linecolor: options.color || CHART_CONFIG.COLORS.BI,
        backgroundColor: options.color || CHART_CONFIG.COLORS.BI,
        transparency: 95,
        color: options.color,
        "trendline.linecolor": options.color,
        fillBackground: true,
        filled: true,
        ...options.overrides,
      },
      ...options,
    });
  },

  // 创建买卖点
  createMmdShape(chart, mmd, options = {}) {
    const isBuy = mmd.text.includes("B");
    // 未定型线上的信号 = 待确认：红色 + 文本追加 "?"
    const unconfirmed = mmd.is_done === false;
    const color = unconfirmed
      ? CHART_CONFIG.COLORS.MMD_UNDONE
      : isBuy
      ? CHART_CONFIG.COLORS.MMD_UP
      : CHART_CONFIG.COLORS.MMD_DOWN;
    const shape = isBuy ? "arrow_up" : "arrow_down";

    return this.createShape(chart, mmd.points, {
      shape,
      text: unconfirmed ? `${mmd.text}?` : mmd.text,
      overrides: {
        // arrow mark 绘图属性：arrowColor=箭头颜色，color=文字颜色（勿设 transparency，会连带把文字变透明）
        arrowColor: color,
        color: color,
        fontsize: 12,
        bold: true,
        ...options.overrides,
      },
      ...options,
    });
  },

  // 创建背驰点
  createBcShape(chart, bc, options = {}) {
    // 气泡配色随图表主题自适应（浅色/深色各一组高对比配色）
    const bcColors = CHART_CONFIG.getBcColors(
      options.theme || Utils.get_local_data("theme")
    );
    return this.createShape(chart, bc.points, {
      shape: "balloon",
      text: bc.text,
      overrides: {
        // balloon 绘图属性：backgroundColor=气泡背景，textColor=文字，transparency=背景透明度（高值在浅色主题下不可见）
        backgroundColor: bcColors.BG,
        textColor: bcColors.TEXT,
        transparency: 15,
        fontsize: 12,
        ...options.overrides,
      },
      ...options,
    });
  },
};

// 图表管理类
class ChartManager {
  constructor(id) {
    this.id = id;
    this.obj_charts = {};
    this.widget = null;
    this.udf_datafeed = null;
    this.chart = null;
    this.save_load_adapter = null;
    this.debouncedDrawChanlun = debounce(() => this.draw_chanlun(), 1000);
  }

  // 初始化图表
  init() {
    const market = Utils.get_market();
    this.initMmdTooltip();
    // 存储作用域：与旧 REST 版本的 client_id 完全一致，保证历史布局/绘图可被找到并懒迁移
    const storage_client_id = "chanlun_pro_" + market + "_" + this.id;
    this.save_load_adapter = TvStorage.createTradingViewSaveLoadAdapter({
      clientId: storage_client_id,
      onWarn: (msg, err) => console.warn(msg, err),
      onSaveNotice: (notice) => this.handle_save_notice(notice),
    });

    this.udf_datafeed = new Datafeeds.UDFCompatibleDatafeed("/tv", 30000);
    this.widget = window.tvWidget = new TradingView.widget({
      debug: false,
      autosize: true,
      fullscreen: false,
      container: "tv_chart_container_" + this.id,
      symbol: market + ":" + Utils.get_code(),
      interval: Utils.get_local_data(market + "_interval_" + this.id),
      datafeed: this.udf_datafeed,
      library_path: "static/charting_library/",
      theme: Utils.get_local_data("theme"),
      numeric_formatting: { decimal_sign: "." },
      time_frames: [],
      timezone: "Asia/Shanghai",
      locale: "zh",
      symbol_search_request_delay: 100,
      auto_save_delay: 5,
      study_count_limit: 100,
      disabled_features: ["go_to_date"],
      enabled_features: [
        "study_templates",
        "seconds_resolution",
        "two_character_bar_marks_labels",
        // 绘图与布局分离存储（按标的归属），配合 save_load_adapter 使用
        "saveload_separate_drawings_storage",
        // 本版本库必须开启该项才会使用 save_load_adapter / load_last_chart
        "saveload_storage_customization",
      ],
      // 布局 / 指标模板 / 画图模板 / 独立绘图全部经由 API 处理器存取
      save_load_adapter: this.save_load_adapter,
      load_last_chart: true,
      custom_indicators_getter: this.getCustomIndicators,
    });

    // 历史布局懒迁移：打开旧布局时由库重新保存一次，把绘图落到独立存储
    TvStorage.setupLayoutMigration(this.widget, this.save_load_adapter);

    this.setupEventListeners();
    return this;
  }

  // 保存结果提示：布局/模板成功给轻提示；绘图保存频繁成功不提示；迁移自动保存不打扰
  handle_save_notice(notice) {
    if (!notice) return;
    if (!notice.ok) {
      console.warn("TradingView 保存失败:", notice.kind, notice.error);
      if (typeof layer !== "undefined" && layer.msg) {
        layer.msg("保存失败：" + (notice.name || notice.kind));
      }
      return;
    }
    if (notice.migration) return;
    const messages = {
      chart: "布局已保存",
      studyTemplate: "指标模板已保存",
      drawingTemplate: "画图模板已保存",
      chartTemplate: "图表模板已保存",
    };
    const message = messages[notice.kind];
    if (message && typeof layer !== "undefined" && layer.msg) {
      layer.msg(message);
    }
  }

  // 获取自定义指标
  getCustomIndicators(PineJS) {
    return Promise.resolve([
      TvIdxAMA.idx(PineJS),
      TvIdxATR.idx(PineJS),
      TvIdxCDBB.idx(PineJS),
      TvIdxCMCM.idx(PineJS),
      TvIdxDemo.idx(PineJS),
      TvIdxFCX.idx(PineJS),
      TvIdxHDLY.idx(PineJS),
      TvIdxHeima.idx(PineJS),
      TvIdxHLBLW.idx(PineJS),
      TvIdxHLFTX.idx(PineJS),
      TvIdxKDJ.idx(PineJS),
      TvIdxLTQS.idx(PineJS),
      TvIdxMA.idx(PineJS),
      TvIdxMACDBL.idx(PineJS),
      TvIdxPinbar.idx(PineJS),
      TvIdxVegasMA.idx(PineJS),
      TvIdxVOL.idx(PineJS),
      TvIdxRSX.idx(PineJS),
    ]);
  }

  // 设置事件监听
  setupEventListeners() {
    // 创建几个 button 按钮
    const global_widget = this.widget;
    const manager = this;
    this.widget.headerReady().then(function () {
      // 重新加载数据的按钮
      var buttonReload = global_widget.createButton();
      buttonReload.textContent = "重新加载数据";
      buttonReload.addEventListener("click", function () {
        global_widget.resetCache();
        global_widget.activeChart().resetData();
      });
      // 增加隐藏标记的按钮
      var buttonDeleteMark = global_widget.createButton();
      buttonDeleteMark.textContent = "隐藏标记";
      buttonDeleteMark.addEventListener("click", function () {
        global_widget.activeChart().clearMarks();
      });
      // 增加删除标记的按钮
      var buttonDeleteMark = global_widget.createButton();
      buttonDeleteMark.textContent = "删除标记";
      buttonDeleteMark.addEventListener("click", function () {
        let symbol = global_widget.symbolInterval();
        console.log(symbol);
        $.post({
          type: "POST",
          url: "/tv/del_marks",
          dataType: "json",
          data: {
            symbol: symbol.symbol,
          },
          success: function (res) {
            if (res.status == "ok") {
              global_widget.activeChart().clearMarks();
              layer.msg("删除标记成功");
            } else {
              layer.msg("删除标记失败");
            }
          },
        });
      });
      var buttonAiPredict = global_widget.createButton();
      buttonAiPredict.textContent = "AI预测";
      buttonAiPredict.addEventListener("click", function () {
        if (window.AIPrediction) {
          window.AIPrediction.predict(manager);
        }
      });
      var buttonLoadAiPredict = global_widget.createButton();
      buttonLoadAiPredict.textContent = "显示AI预测";
      buttonLoadAiPredict.addEventListener("click", function () {
        if (window.AIPrediction) {
          window.AIPrediction.loadLatest(manager);
        }
      });
      var buttonClearAiPredict = global_widget.createButton();
      buttonClearAiPredict.textContent = "清除AI预测";
      buttonClearAiPredict.addEventListener("click", function () {
        if (window.AIPrediction) {
          window.AIPrediction.clear(manager);
        }
      });
      var buttonDeleteAiPredict = global_widget.createButton();
      buttonDeleteAiPredict.textContent = "删除AI预测";
      buttonDeleteAiPredict.addEventListener("click", function () {
        if (window.AIPrediction) {
          window.AIPrediction.deleteLatest(manager);
        }
      });
    });
    this.widget.chartReady().then(() => {
      this.chart = this.widget.activeChart();
      if (!this.chart) {
        console.error("Failed to get active chart");
        return;
      }

      // 订阅事件
      this.chart
        .onSymbolChanged()
        .subscribe(null, (symbol) => this.handleSymbolChange(symbol));
      this.chart
        .onIntervalChanged()
        .subscribe(null, (interval) => this.handleIntervalChange(interval));

      // 数据加载事件
      this.chart
        .onDataLoaded()
        .subscribe(null, () => this.handleDataLoaded(), true);

      // 数据准备事件
      this.chart.dataReady().then(() => this.handleDataReady());

      // 数据更新事件
      this.widget.subscribe("onTick", () => this.handleTick());

      // 可视区域变化事件
      this.chart
        .onVisibleRangeChanged()
        .subscribe(null, () => this.handleVisibleRangeChange());

      // 十字光标移动：买卖点信号悬浮提示（发现日/确认日）
      this.chart.subscribeCrosshairMove((param) =>
        this.handleCrosshairMove(param)
      );
    });
  }

  // 创建买卖点信号悬浮提示 DOM
  initMmdTooltip() {
    if (this.mmdTooltipEl) return;
    const host = document.getElementById("tv_chart_container_" + this.id);
    if (!host) return;
    // TradingView widget 渲染在 host 内部的 iframe/子容器中，提示层挂在 host 上层
    const el = document.createElement("div");
    el.className = "mmd-tooltip";
    el.style.cssText = [
      "position:absolute",
      "display:none",
      "z-index:1000",
      "pointer-events:none",
      "padding:8px 10px",
      "font-size:12px",
      "line-height:1.7",
      "color:#d1d4dc",
      "background:rgba(20,24,33,0.95)",
      "border:1px solid #434651",
      "border-radius:6px",
      "white-space:nowrap",
      "box-shadow:0 4px 12px rgba(0,0,0,0.4)",
    ].join(";");
    host.appendChild(el);
    this.mmdTooltipEl = el;
  }

  // 十字光标处理：命中买卖点K线时显示信号详情提示
  handleCrosshairMove(param) {
    if (
      !param ||
      param.time === undefined ||
      !param.point ||
      !this.obj_charts
    ) {
      this.hideMmdTooltip();
      return;
    }
    let hit = null;
    // 优先当前图表数据对应的容器，避免历史标的的信号误命中
    const symbolKeys = this.currentSymbolKey
      ? [this.currentSymbolKey, ...Object.keys(this.obj_charts).filter((k) => k !== this.currentSymbolKey)]
      : Object.keys(this.obj_charts);
    for (const symbolKey of symbolKeys) {
      const container = this.obj_charts[symbolKey];
      if (!container || !container.mmds) continue;
      hit = container.mmds.find(
        (item) => item.time === param.time && item.mmd
      );
      if (hit) break;
    }
    if (!hit) {
      this.hideMmdTooltip();
      return;
    }
    this.showMmdTooltip(hit.mmd, param.point);
  }

  // 信号悬浮提示格式化
  formatTs(ts) {
    const d = new Date(ts * 1000);
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  }

  // 显示信号悬浮提示
  showMmdTooltip(mmd, point) {
    if (!this.mmdTooltipEl) return;
    const findDate = this.formatTs(mmd.points.time);
    const done = mmd.is_done !== false;
    // 未确认 => "?"；已确认但确认日未估算（段级）=> "-"
    const doneDate = !done
      ? "?"
      : mmd.done_date
      ? this.formatTs(mmd.done_date)
      : "-";
    const rows = [
      `信号：${mmd.text}${done ? "" : "（待确认）"}`,
      `发现日：${findDate}`,
      `确认日：${doneDate}`,
    ];
    this.mmdTooltipEl.innerHTML = rows
      .map((r) => `<div class="mmd-tip-row">${r}</div>`)
      .join("");
    this.mmdTooltipEl.style.display = "block";
    const host = this.mmdTooltipEl.parentElement;
    if (host) {
      const hostRect = host.getBoundingClientRect();
      let x = point.x + 16;
      let y = point.y - 12;
      const w = this.mmdTooltipEl.offsetWidth || 150;
      const h = this.mmdTooltipEl.offsetHeight || 70;
      if (x + w > hostRect.width) x = point.x - w - 12;
      if (y + h > hostRect.height) y = hostRect.height - h - 6;
      if (y < 4) y = 4;
      this.mmdTooltipEl.style.left = `${x}px`;
      this.mmdTooltipEl.style.top = `${y}px`;
    }
  }

  // 隐藏信号悬浮提示
  hideMmdTooltip() {
    if (this.mmdTooltipEl) {
      this.mmdTooltipEl.style.display = "none";
    }
  }

  // 处理标的变化
  handleSymbolChange(symbol) {
    if (!symbol?.ticker) return;

    const [market, code] = symbol.ticker.split(":");
    if (!market || !code) return;

    if (Utils.get_market() !== market) {
      Utils.set_local_data("market", market);
      location.reload();
      return;
    }

    Utils.set_local_data("market", market);
    Utils.set_local_data(`${market}_code`, code);

    console.log(`${this.id} 标的变化：${symbol.ticker}`);

    this.clear_draw_chanlun();
    if (window.AIPrediction) {
      window.AIPrediction.clear(this);
    }

    if (typeof ZiXuan.render_zixuan_opts === "function") {
      ZiXuan.render_zixuan_opts();
    }

    this.debouncedDrawChanlun();
  }

  // 处理周期变化
  handleIntervalChange(interval) {
    if (!interval) return;

    const market = Utils.get_market();
    if (!market) return;

    Utils.set_local_data(`${market}_interval_${this.id}`, interval);
    console.log(`${this.id} 周期变化: ${interval}`);

    if (window.AIPrediction) {
      window.AIPrediction.clear(this);
    }
    this.clear_draw_chanlun();
    this.debouncedDrawChanlun();
  }

  // 处理数据加载
  handleDataLoaded() {
    console.log("数据重新加载");
    this.clear_draw_chanlun();
    this.debouncedDrawChanlun();
  }

  // 处理数据准备
  handleDataReady() {
    console.log("数据准备");
    this.clear_draw_chanlun();
    this.debouncedDrawChanlun();
  }

  // 处理tick事件
  handleTick() {
    console.log("数据更新");
    this.clear_draw_chanlun("last");
    this.debouncedDrawChanlun();
  }

  // 处理可视区域变化
  handleVisibleRangeChange() {
    this.debouncedDrawChanlun();
  }

  // 清除已绘制的图表
  clear_draw_chanlun(clear_type) {
    // 如果  clear_type == 'last' ，则先按 zs_type 聚合，再各自按 time 从低到高排序，删除每组 time 值最大的对象
    console.log("清除已绘制的图表 : " + clear_type);
    // 获取元素的 zs_type（只有中枢对象带该字段，其他图形返回空字符串）
    const getZsType = (item) => {
      try {
        return JSON.parse(item.key)?.zs_type || "";
      } catch (e) {
        return "";
      }
    };
    if (clear_type == "last") {
      for (const symbolKey in this.obj_charts) {
        CHART_CONFIG.CHART_TYPES.forEach((chartType) => {
          const chartItems = this.obj_charts[symbolKey][chartType] || [];
          if (chartItems.length == 0) {
            return;
          }
          // 按 zs_type 聚合，避免多种类型的中枢混在一起排序
          const groups = {};
          chartItems.forEach((item) => {
            const zsType = getZsType(item);
            if (!groups[zsType]) {
              groups[zsType] = [];
            }
            groups[zsType].push(item);
          });
          // 每组分别删除 time 值最大的对象
          const removedItems = new Set();
          Object.values(groups).forEach((groupItems) => {
            const maxTime = Math.max(...groupItems.map((item) => item.time));
            groupItems.forEach((item) => {
              if (item.time == maxTime) {
                item.id.then((_id) => this.chart.removeEntity(_id));
                console.log("remove ", symbolKey, chartType, item);
                removedItems.add(item);
              }
            });
          });
          this.obj_charts[symbolKey][chartType] = chartItems.filter(
            (item) => !removedItems.has(item)
          );
        });
      }
    } else {
      Object.values(this.obj_charts).forEach((symbolData) => {
        CHART_CONFIG.CHART_TYPES.forEach((chartType) => {
          const chartItems = symbolData[chartType] || [];
          chartItems.forEach((item) => {
            try {
              item.id.then((_id) => this.chart.removeEntity(_id));
              console.log("remove ", chartType, item);
            } catch (e) {
              console.warn("Failed to remove chart entity:", e);
            }
          });
          symbolData[chartType] = [];
        });
      });
    }
  }

  // 获取图表数据
  getChartData() {
    const symbolInterval = this.widget.symbolInterval();
    if (!symbolInterval) return null;

    const symbolResKey = `${symbolInterval.symbol
      .toString()
      .toLowerCase()}${symbolInterval.interval.toString().toLowerCase()}`;
    const barsResult =
      this.udf_datafeed?._historyProvider?.bars_result?.get(symbolResKey);
    if (!barsResult) return null;

    const visibleRange = this.chart.getVisibleRange();
    const from = visibleRange?.from || 0;
    const symbolKey = `${symbolInterval.symbol}_${symbolInterval.interval}`;

    console.log("获取图表数据", symbolKey, barsResult, from);

    return { symbolKey, barsResult, from };
  }

  // 计算背驰气泡的绘制锚点（时间严格对齐信号K线，不做任何横向移动）：
  // 1) 垂直放置：信号靠近K线高点 -> 气泡置于该K线上方；靠近低点 -> 置于下方（脱离K线实体，避免遮挡蜡烛）
  // 2) 纵向错开：同一K线已有买卖点标注 -> 加大气泡纵向偏移（排在箭头标注外侧），
  //    多个信息纵向排列，互不遮挡
  // 3) 兜底：找不到对应K线（如跨周期边界）时，退回原始锚点
  calcBcAnchor(bc, barsResult) {
    const bars = barsResult?.bars || [];
    // bars 中的 time 可能为毫秒（>1e12），而信号数据（bc/mmds）为秒，统一归一到秒再比较，
    // 否则 findIndex 会恒命中第一根K线，导致气泡锚定到错误位置（不可见）
    const norm = (t) => (t > 1e12 ? Math.floor(t / 1000) : t);
    const bcTime = norm(bc.points.time);
    const bar = bars.find((b) => norm(b.time) >= bcTime);
    if (!bar) return bc.points;
    const barTime = norm(bar.time);
    const range = (bar.high || 0) - (bar.low || 0);
    const unit =
      range > 0 ? range : Math.max(Math.abs(bar.close || 1) * 0.01, 0.01);
    const isHigh = bc.points.price >= (bar.high + bar.low) / 2;
    const hasMmdSameBar = (barsResult.mmds || []).some(
      (m) => norm(m.points?.time) === bcTime
    );
    const offset = unit * (hasMmdSameBar ? 2.8 : 0.8);
    return {
      time: barTime, // 严格对齐信号K线（秒）
      price: isHigh ? bar.high + offset : bar.low - offset,
    };
  }

  // 初始化图表容器
  initChartContainer(symbolKey) {
    if (!this.obj_charts[symbolKey]) {
      this.obj_charts[symbolKey] = {};
      CHART_CONFIG.CHART_TYPES.forEach((type) => {
        this.obj_charts[symbolKey][type] = [];
      });
    }
    return this.obj_charts[symbolKey];
  }

  // 绘制图表元素
  drawChartElements(chartData) {
    const { symbolKey, barsResult, from } = chartData;
    const chartContainer = this.initChartContainer(symbolKey);

    // console.log("bars result", barsResult);
    // console.log("chart container ", chartContainer);

    this.clear_draw_chanlun("last");

    // 绘制分型
    if (barsResult.fxs) {
      barsResult.fxs.forEach((fx) => {
        if (fx.points?.[0]?.time >= from) {
          const key = JSON.stringify(fx);
          // 检查，如果 chartContainer.fxs 中，有 key 的值，则跳过
          const existed = chartContainer.fxs.find((item) => item.key === key);
          if (existed) return;
          chartContainer.fxs.push({
            time: fx.points[0].time,
            key,
            id: ChartUtils.createFxShape(this.chart, fx),
          });
        }
      });
    }

    // 绘制笔
    if (barsResult.bis) {
      barsResult.bis.forEach((bi) => {
        if (bi.points?.[0]?.time >= from) {
          const key = JSON.stringify(bi);
          const existed = chartContainer.bis.find((item) => item.key === key);
          if (existed) return;
          chartContainer.bis.push({
            time: bi.points[0].time,
            key,
            id: ChartUtils.createLineShape(this.chart, bi, {
              color: CHART_CONFIG.COLORS.BI,
              linewidth: CHART_CONFIG.LINE_WIDTHS.BI,
            }),
          });
        }
      });
    }

    // 绘制线段
    if (barsResult.xds) {
      barsResult.xds.forEach((xd) => {
        if (xd.points?.[0]?.time >= from) {
          const key = JSON.stringify(xd);
          const existed = chartContainer.xds.find((item) => item.key === key);
          if (existed) return;
          chartContainer.xds.push({
            time: xd.points[0].time,
            key,
            id: ChartUtils.createLineShape(this.chart, xd, {
              color: CHART_CONFIG.COLORS.XD,
              linewidth: CHART_CONFIG.LINE_WIDTHS.XD,
            }),
          });
        }
      });
    }

    // 绘制走势段
    if (barsResult.zsds) {
      barsResult.zsds.forEach((zsd) => {
        if (zsd.points?.[0]?.time >= from) {
          const key = JSON.stringify(zsd);
          const existed = chartContainer.zsds.find((item) => item.key === key);
          if (existed) return;
          chartContainer.zsds.push({
            time: zsd.points[0].time,
            key,
            id: ChartUtils.createLineShape(this.chart, zsd, {
              color: CHART_CONFIG.COLORS.ZSD,
              linewidth: CHART_CONFIG.LINE_WIDTHS.ZSD,
            }),
          });
        }
      });
    }

    // 绘制笔中枢
    if (barsResult.bi_zss) {
      barsResult.bi_zss.forEach((bi_zs) => {
        if (bi_zs.points?.[0]?.time >= from) {
          const key = JSON.stringify(bi_zs);
          const existed = chartContainer.bi_zss.find(
            (item) => item.key === key
          );
          if (existed) return;
          chartContainer.bi_zss.push({
            time: bi_zs.points[0].time,
            key,
            id: ChartUtils.createZhongshuShape(this.chart, bi_zs, {
              color: CHART_CONFIG.COLORS.BI_ZSS,
              linewidth: CHART_CONFIG.LINE_WIDTHS.BI_ZSS,
            }),
          });
        }
      });
    }

    // 绘制线段中枢
    if (barsResult.xd_zss) {
      barsResult.xd_zss.forEach((xd_zs) => {
        if (xd_zs.points?.[0]?.time >= from) {
          const key = JSON.stringify(xd_zs);
          const existed = chartContainer.xd_zss.find(
            (item) => item.key === key
          );
          if (existed) return;
          chartContainer.xd_zss.push({
            time: xd_zs.points[0].time,
            key,
            id: ChartUtils.createZhongshuShape(this.chart, xd_zs, {
              color: CHART_CONFIG.COLORS.XD_ZSS,
              linewidth: CHART_CONFIG.LINE_WIDTHS.XD_ZSS,
            }),
          });
        }
      });
    }

    // 绘制走势段中枢
    if (barsResult.zsd_zss) {
      barsResult.zsd_zss.forEach((zsd_zs) => {
        if (zsd_zs.points?.[0]?.time >= from) {
          const key = JSON.stringify(zsd_zs);
          const existed = chartContainer.zsd_zss.find(
            (item) => item.key === key
          );
          if (existed) return;
          chartContainer.zsd_zss.push({
            time: zsd_zs.points[0].time,
            key,
            id: ChartUtils.createZhongshuShape(this.chart, zsd_zs, {
              color: CHART_CONFIG.COLORS.ZSD_ZSS,
              linewidth: CHART_CONFIG.LINE_WIDTHS.ZSD_ZSS,
            }),
          });
        }
      });
    }

    // 绘制背驰
    if (barsResult.bcs) {
      barsResult.bcs.forEach((bc) => {
        if (bc.points?.time >= from) {
          const key = JSON.stringify(bc);
          const existed = chartContainer.bcs.find((item) => item.key === key);
          if (existed) return;
          chartContainer.bcs.push({
            time: bc.points.time,
            key,
            id: ChartUtils.createBcShape(this.chart, {
              ...bc,
              points: this.calcBcAnchor(bc, barsResult),
            }),
          });
        }
      });
    }

    // 绘制买卖点
    if (barsResult.mmds) {
      barsResult.mmds.forEach((mmd) => {
        if (mmd.points?.time >= from) {
          const key = JSON.stringify(mmd);
          const existed = chartContainer.mmds.find((item) => item.key === key);
          if (existed) return;
          chartContainer.mmds.push({
            time: mmd.points.time,
            key,
            mmd,
            id: ChartUtils.createMmdShape(this.chart, mmd),
          });
        }
      });
    }
  }

  // 绘制缠论图表
  draw_chanlun() {
    const code_start = performance.now();

    const chartData = this.getChartData();
    if (!chartData) return;
    this.currentSymbolKey = chartData.symbolKey;

    console.log("Drawing chart for:", chartData.symbolKey);

    // 绘制所有图表元素
    this.drawChartElements(chartData);

    const code_end = performance.now();
    console.log(
      `${chartData.symbolKey} 运行时间: ${code_end - code_start} 毫秒`
    );
  }
}

var Charts = (function () {
  const managers = {};

  return {
    // 图表展示
    show_tv_chart: function (id) {
      const chartManager = new ChartManager(id).init();
      managers[id] = chartManager;
      return chartManager.widget;
    },
    get_manager: function (id) {
      return managers[id];
    },
  };
})();
