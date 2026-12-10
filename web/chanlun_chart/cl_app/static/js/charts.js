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
        transparency: 35, // 透明底：15 基础上增加 20%，更透出下层K线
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
    // 首次加载历史数据时，图表区域显示“计算中…”转圈，避免后端计算期间空白
    this._setupChartLoading();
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
      // K线涨红跌绿（A股习惯），配置集中在 chart_config.js
      overrides: CHART_CONFIG.CHART_OVERRIDES,
      custom_indicators_getter: this.getCustomIndicators,
    });

    // 历史布局懒迁移：打开旧布局时由库重新保存一次，把绘图落到独立存储
    TvStorage.setupLayoutMigration(this.widget, this.save_load_adapter);

    this.setupEventListeners();
    return this;
  }

  // 首次加载历史数据时显示“计算中…”转圈（后端计算可能较慢）；成功后隐藏
  _setupChartLoading() {
    const datafeed = this.udf_datafeed;
    if (!datafeed || typeof datafeed.getBars !== "function") return;
    const originalGetBars = datafeed.getBars.bind(datafeed);
    datafeed.getBars = (symbolInfo, resolution, periodParams, onResult, onError) => {
      const isFirstRequest =
        !!periodParams && periodParams.firstDataRequest === true;
      if (isFirstRequest) this._showChartLoading();
      let finished = false;
      const finish = () => {
        if (!isFirstRequest || finished) return;
        finished = true;
        this._hideChartLoading();
      };
      return originalGetBars(
        symbolInfo,
        resolution,
        periodParams,
        (...args) => {
          finish();
          onResult(...args);
        },
        (...args) => {
          finish();
          if (typeof onError === "function") onError(...args);
        }
      );
    };
  }

  _showChartLoading() {
    const host = document.getElementById("tv_chart_container_" + this.id);
    if (!host) return;
    if (window.BullLoading) {
      if (this._chartLoadingHandle) return;
      this._chartLoadingHandle = window.BullLoading.show("计算中…", {
        container: host,
        compact: true,
      });
      return;
    }
    if (getComputedStyle(host).position === "static") {
      host.style.position = "relative";
    }
    this._ensureChartLoadingStyle();
    if (!this._chartLoadingEl || !this._chartLoadingEl.isConnected) {
      const el = document.createElement("div");
      el.className = "cl-chart-loading";
      el.innerHTML =
        '<span class="cl-chart-loading-spinner"></span><span>计算中…</span>';
      host.appendChild(el);
      this._chartLoadingEl = el;
    }
    this._chartLoadingEl.style.display = "flex";
  }

  _hideChartLoading() {
    if (this._chartLoadingHandle && window.BullLoading) {
      window.BullLoading.hide(this._chartLoadingHandle);
      this._chartLoadingHandle = null;
    }
    if (this._chartLoadingEl) {
      this._chartLoadingEl.style.display = "none";
    }
  }

  _ensureChartLoadingStyle() {
    if (document.getElementById("cl-chart-loading-style")) return;
    const style = document.createElement("style");
    style.id = "cl-chart-loading-style";
    style.textContent = `
.cl-chart-loading{position:absolute;inset:0;z-index:20;display:flex;align-items:center;
  justify-content:center;gap:8px;background:rgba(128,128,128,.10);color:#2962ff;
  font-size:13px;pointer-events:none;}
.cl-chart-loading-spinner{width:16px;height:16px;border:2px solid rgba(41,98,255,.25);
  border-top-color:#2962ff;border-radius:50%;animation:clChartLoadingSpin .8s linear infinite;}
@keyframes clChartLoadingSpin{to{transform:rotate(360deg)}}
`;
    document.head.appendChild(style);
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
      // 24节气开关：仅日线生效；开启后节气以椭圆气泡标注在K线上方
      // （同K线有背驰气泡时节气文字并入同一气泡；停牌/休市标注到下一交易日K线）
      var buttonJieqi = global_widget.createButton();
      manager._jieqiBtn = buttonJieqi;
      buttonJieqi.addEventListener("click", function () {
        if (manager._jieqiDisabled) return; // 非日线禁用
        var enabled =
          Utils.get_local_data(Charts.JIEQI_ENABLED_KEY) === "1";
        Utils.set_local_data(
          Charts.JIEQI_ENABLED_KEY,
          enabled ? "0" : "1"
        );
        manager._syncToggleButtons();
        manager.clear_draw_chanlun();
        manager.debouncedDrawChanlun();
      });
      // 乾卦六爻开关（默认关闭）：笔/线段两级六爻阶段切换点以气泡标注K线上方；
      // 同K线有背驰/节气气泡 → 六爻文字并入同一气泡；不限周期
      var buttonQian = global_widget.createButton();
      manager._qianBtn = buttonQian;
      buttonQian.addEventListener("click", function () {
        var enabled =
          Utils.get_local_data(Charts.QIAN_ENABLED_KEY) === "1";
        Utils.set_local_data(
          Charts.QIAN_ENABLED_KEY,
          enabled ? "0" : "1"
        );
        manager._syncToggleButtons();
        manager.clear_draw_chanlun();
        manager.debouncedDrawChanlun();
      });
      manager._syncToggleButtons();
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
      // 该 TV 版本 activeChart 无此 API（实测 undefined），需保护避免
      // TypeError 中断 chartReady 回调，导致后续快照拦截/按钮同步不执行
      if (typeof this.chart.subscribeCrosshairMove === "function") {
        this.chart.subscribeCrosshairMove((param) =>
          this.handleCrosshairMove(param)
        );
      }

      // 十字线跨图同步（多图布局）：鼠标在任一图的十字位置，
      // 以同一时间点在其他图表上绘制贯穿虚线
      this.setupCrosshairSync();

      // 拦截 TV"生成快照"按钮：截图包含 DOM 标注层（背驰/节气/六爻/合率）
      this._setupSnapshotIntercept();
      // widget 就绪后校正开关按钮初始状态（headerReady 时 symbolInterval 可能未就绪）
      this._syncToggleButtons();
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

  // 十字线跨图同步（多图布局）：本 TV 库版本无 setCrosshairPosition 等写接口，
  // 通过 crossHairMoved 事件取源图十字时间，再在目标图上用
  // getTimeScale().coordinateToTime 二分反演该时间的 x 坐标，
  // 以 DOM 虚线覆盖层绘制贯穿线（时间对齐，而非同像素对齐——
  // 双图周期/标的可能不同，同 x 像素不代表同一根K线）
  setupCrosshairSync() {
    if (!this.chart || typeof this.chart.crossHairMoved !== "function") {
      return;
    }
    this.chart.crossHairMoved().subscribe(null, (param) => {
      if (param && param.time != null) {
        Charts.sync_crosshair_time(this.id, param.time);
      } else {
        Charts.hide_crosshair_lines();
      }
    });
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

    this._syncToggleButtons();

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

    this._syncToggleButtons();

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
    // DOM 覆盖层（背驰气泡/待确认?号）同步清空；"last" 保留拖动偏移，全量清除时重置
    if (this.clOverlay) {
      this.clOverlay.clearAll(clear_type);
    }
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
            // DOM 覆盖层项无 shape id，不参与实体删除（由 clOverlay 负责）
            const shapeItems = groupItems.filter((item) => !item.overlay);
            if (shapeItems.length == 0) {
              return;
            }
            const maxTime = Math.max(...shapeItems.map((item) => item.time));
            shapeItems.forEach((item) => {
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
            if (item.overlay) return; // DOM 覆盖层项无 shape id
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

    // 绘制背驰气泡：DOM 覆盖层渲染（可拖动、锚点固定、连接线随拖动拉伸），
    // 层级：K线之上、其余标记之下；不再使用 TV balloon shape
    const overlayBcs = [];
    if (barsResult.bcs) {
      barsResult.bcs.forEach((bc) => {
        if (bc.points?.time >= from) {
          overlayBcs.push({
            key: JSON.stringify(bc),
            time: bc.points.time,
            price: bc.points.price,
            text: bc.text,
          });
        }
      });
    }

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

    // 24节气标注（打开开关且日线）：节气并入/扩展背驰气泡列表，与背驰共用同一样式与拖动逻辑
    if (this._jieqiWanted(symbolKey) && this._jieqiList) {
      this._mergeJieqiIntoBcs(overlayBcs, barsResult);
    }

    // 乾卦六爻阶段标注（打开开关，不限周期）：
    // 笔/线段两级阶段切换事件并入气泡列表，同K线多信号并入同一气泡
    if (this._qianWanted() && barsResult.qian_stages) {
      this._mergeQianIntoBcs(overlayBcs, barsResult.qian_stages);
    }

    // 绘制买卖点
    // 待确认（未定型线）"?"号改走 DOM 覆盖层（底色方框+问号发光呼吸），
    // 已确认买卖点仍用 TV arrow shape；overlay 项仍登记进 mmds 供悬浮提示
    const overlayMmds = [];
    if (barsResult.mmds) {
      barsResult.mmds.forEach((mmd) => {
        if (mmd.points?.time >= from) {
          const key = JSON.stringify(mmd);
          if (mmd.is_done === false) {
            overlayMmds.push({
              key,
              time: mmd.points.time,
              price: mmd.points.price,
              text: mmd.text,
              isBuy: mmd.text.includes("B"),
            });
          }
          const existed = chartContainer.mmds.find((item) => item.key === key);
          if (existed) return;
          if (mmd.is_done === false) {
            // 无 shape：清除/删除时跳过 removeEntity（overlay:true 标记）
            chartContainer.mmds.push({
              time: mmd.points.time,
              key,
              mmd,
              overlay: true,
            });
          } else {
            chartContainer.mmds.push({
              time: mmd.points.time,
              key,
              mmd,
              id: ChartUtils.createMmdShape(this.chart, mmd),
            });
          }
        }
      });
    }

    // DOM 覆盖层渲染（背驰气泡 + 待确认"?"号），全量重建后立即重定位
    // 覆盖层懒创建：draw_chanlun 时 chart 必然已 ready，避免依赖 chartReady 回调时序
    if (!this.clOverlay && typeof ChanlunOverlay !== "undefined") {
      this.clOverlay = new ChanlunOverlay(this);
      this.clOverlay.attach();
    }
    if (this.clOverlay) {
      this.clOverlay.render(overlayBcs, overlayMmds);
    }

    // 合率徽标：日/周/月线在 TV 内置图例行内追加显示（分钟/指数自身无数据则移除）
    this._updateHeliBadge(barsResult);
  }

  // ===================== 开关按钮状态同步 =====================
  // √ 严格跟随"图上实际正在显示"：
  // - 24节气：开关开启且当前为日线 → "24节气 ✓"；非日线 → 按钮灰色禁用（不可点击、无√）
  // - 六爻：不限周期，开启即 "六爻 ✓"
  // 点击、周期/标的切换后均会调用，保证按钮与图面一致
  _syncToggleButtons() {
    try {
      const si = this.widget && this.widget.symbolInterval();
      const isDaily = !!si && si.interval === "1D";
      const jieqiOn =
        Utils.get_local_data(Charts.JIEQI_ENABLED_KEY) === "1";
      const qianOn = Utils.get_local_data(Charts.QIAN_ENABLED_KEY) === "1";
      this._jieqiDisabled = !isDaily;
      if (this._jieqiBtn) {
        this._jieqiBtn.textContent =
          jieqiOn && isDaily ? "24节气 ✓" : "24节气";
        this._jieqiBtn.style.opacity = isDaily ? "" : "0.4";
        this._jieqiBtn.style.cursor = isDaily ? "" : "not-allowed";
        this._jieqiBtn.title = isDaily
          ? ""
          : "24节气标注仅支持日线，请切换到日线周期";
      }
      if (this._qianBtn) {
        this._qianBtn.textContent = qianOn ? "六爻 ✓" : "六爻";
      }
    } catch (e) {
      console.warn("开关按钮状态同步失败：", e);
    }
  }

  // ===================== 图表快照（含 DOM 标注层） =====================
  // TV"生成快照"按钮只截 canvas，不含背驰/节气/六爻等 DOM 覆盖层标注；
  // 拦截该按钮改为自研流程：takeClientScreenshot 拿到 canvas 后，
  // 把 ChanlunOverlay 标注与合率徽标烘焙上去，再下载保存
  _setupSnapshotIntercept() {
    const host = document.getElementById("tv_chart_container_" + this.id);
    const iframe = host ? host.querySelector("iframe") : null;
    const doc = iframe && iframe.contentDocument;
    if (!doc) return;
    const self = this;
    const bindBtns = () => {
      if (!doc.body) return;
      const btns = doc.querySelectorAll(
        'button[aria-label="生成快照"]'
      );
      btns.forEach((btn) => {
        if (btn.__clSnapshotBound) return;
        btn.__clSnapshotBound = true;
        btn.addEventListener(
          "click",
          (ev) => {
            ev.stopImmediatePropagation();
            ev.preventDefault();
            self._captureSnapshot();
          },
          true
        );
      });
    };
    bindBtns();
    // TV 工具栏按钮可能重建（切主题/布局），轮询补绑（开销极小）
    this._snapshotBindTimer = setInterval(bindBtns, 2000);
  }

  async _captureSnapshot() {
    try {
      const canvas = await this.widget.takeClientScreenshot();
      if (!canvas) {
        layer.msg("截图失败：未获取到图表画布");
        return;
      }
      // 烘焙 DOM 覆盖层标注（背驰/节气/六爻气泡、连线、尖角、问号方框）
      if (this.clOverlay && typeof this.clOverlay.bakeTo === "function") {
        this.clOverlay.bakeTo(canvas);
      }
      // 烘焙合率徽标（日/周/月在显示时）
      this._bakeHeliBadgeTo(canvas);
      // 触发下载保存
      const a = document.createElement("a");
      const si = this.widget.symbolInterval();
      const name =
        "chart_" +
        (si ? si.symbol.replace(/[:\/]/g, "_") + "_" + si.interval : "snapshot") +
        ".png";
      a.href = canvas.toDataURL("image/png");
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      layer.msg("快照已保存（含背驰/节气/六爻标注）");
    } catch (e) {
      console.warn("快照生成失败：", e);
      layer.msg("快照生成失败：" + (e && e.message ? e.message : e));
    }
  }

  // 合率徽标烘焙到快照 canvas（与屏幕位置一致的纯文字绘制）
  _bakeHeliBadgeTo(canvas) {
    try {
      const host = document.getElementById("tv_chart_container_" + this.id);
      const iframe = host ? host.querySelector("iframe") : null;
      const doc = iframe && iframe.contentDocument;
      if (!doc) return;
      const el = doc.getElementById("cl-heli-badge");
      if (!el || el.style.display === "none") return;
      const r = el.getBoundingClientRect();
      if (!r.width) return;
      const ctx = canvas.getContext("2d");
      const sx = canvas.width / doc.documentElement.clientWidth;
      const sy = canvas.height / doc.documentElement.clientHeight;
      ctx.save();
      ctx.scale(sx, sy);
      // 逐段绘制：总合率行 + 四项方向概率（各自颜色/字号/位置）
      const nodes = el.querySelectorAll(
        ".cl-heli-label, .cl-heli-value, .cl-heli-meta, " +
        ".cl-heli-symbol, .cl-heli-rate"
      );
      nodes.forEach((node) => {
        const nr = node.getBoundingClientRect();
        if (!nr.width) return;
        const style = iframe.contentWindow.getComputedStyle(node);
        ctx.font =
          style.fontStyle +
          " " +
          style.fontWeight +
          " " +
          style.fontSize +
          " " +
          style.fontFamily;
        ctx.fillStyle = style.color;
        ctx.textBaseline = "middle";
        ctx.fillText(node.textContent, nr.left, nr.top + nr.height / 2 + 1);
      });
      ctx.restore();
    } catch (e) {
      console.warn("合率徽标烘焙失败：", e);
    }
  }

  // ===================== 合率徽标（趋势一致性，纯提示层） =====================
  // 后端在 日/周/月 线的 /tv/history 返回 heli 字段（标的 vs 基准指数同涨同跌比例）；
  // 徽标绝对定位在 TV 图例行（"开= 高= …"）右侧同一行（图例是 flex 布局，
  // 直接 append 会被 wrappable 挤换行，故按 legend 矩形定位）：
  // 高度一致 >80% 或高度相反 <20% 红色，其余绿色
  _updateHeliBadge(barsResult) {
    try {
      const heli = barsResult && barsResult.heli;
      const host = document.getElementById("tv_chart_container_" + this.id);
      const iframe = host ? host.querySelector("iframe") : null;
      const doc = iframe && iframe.contentDocument;
      if (!doc) return;
      let el = doc.getElementById("cl-heli-badge");
      if (!heli) {
        if (el) el.remove();
        return;
      }
      const legend =
        doc.querySelector(".chart-gui-wrapper__legend") ||
        doc.querySelector('[class*="chart-gui-wrapper__legend"]');
      if (!legend) {
        if (el) el.remove();
        return;
      }
      if (!el) {
        el = doc.createElement("div");
        el.id = "cl-heli-badge";
        this._injectHeliStyle(doc);
        doc.body.appendChild(el);
      } else if (!el.isConnected) {
        doc.body.appendChild(el);
      }
      const rate = heli.rate || 0;
      const isAlert = rate > 0.8 || rate < 0.2; // 高度一致 / 高度相反
      const isDark = Utils.get_local_data("theme") === "dark";
      const alertColor = isDark ? "#ff5b5b" : "#e02f2f";
      const normalColor = isDark ? "#3ddc97" : "#1a9e56";
      const fmtRate = (value) =>
        value == null || isNaN(value)
          ? "—"
          : (Number(value) * 100).toFixed(1) + "%";
      const upNum = heli.up_num || 0;
      const downNum = heli.down_num || 0;
      const upTitle = "上涨合率：大盘上涨时标的同涨概率（有效样本 " + upNum + "）";
      const downTitle = "下跌合率：大盘下跌时标的同跌概率（有效样本 " + downNum + "）";
      const upDiffTitle = "涨异概率：大盘上涨、标的下跌（有效样本 " + upNum + "）";
      const downDiffTitle = "跌异概率：大盘下跌、标的上涨（有效样本 " + downNum + "）";
      el.innerHTML =
        '<div class="cl-heli-row">' +
        '<span class="cl-heli-label">合率</span>' +
        '<span class="cl-heli-value" style="color:' +
        (isAlert ? alertColor : normalColor) +
        '">' +
        (rate * 100).toFixed(1) +
        "%</span>" +
        '<span class="cl-heli-meta">vs ' +
        heli.benchmark_name +
        "（" +
        heli.num +
        "根/" +
        heli.years +
        "年）</span>" +
        "</div>" +
        '<div class="cl-heli-row cl-heli-split">' +
        '<span class="cl-heli-item" title="' +
        upTitle +
        '">' +
        '<span class="cl-heli-symbol" style="color:' +
        alertColor +
        '">↑</span>' +
        '<span class="cl-heli-rate" style="color:' +
        alertColor +
        '">' +
        fmtRate(heli.up_rate) +
        "</span>" +
        "</span>" +
        '<span class="cl-heli-item" title="' +
        downTitle +
        '">' +
        '<span class="cl-heli-symbol" style="color:' +
        normalColor +
        '">↓</span>' +
        '<span class="cl-heli-rate" style="color:' +
        normalColor +
        '">' +
        fmtRate(heli.down_rate) +
        "</span>" +
        "</span>" +
        '<span class="cl-heli-item" title="' +
        upDiffTitle +
        '">' +
        '<span class="cl-heli-symbol cl-heli-dot" style="color:' +
        alertColor +
        '">●</span>' +
        '<span class="cl-heli-rate" style="color:' +
        alertColor +
        '">' +
        fmtRate(heli.up_diff_rate) +
        "</span>" +
        "</span>" +
        '<span class="cl-heli-item" title="' +
        downDiffTitle +
        '">' +
        '<span class="cl-heli-symbol cl-heli-dot cl-heli-dot--small" style="color:' +
        normalColor +
        '">●</span>' +
        '<span class="cl-heli-rate" style="color:' +
        normalColor +
        '">' +
        fmtRate(heli.down_diff_rate) +
        "</span>" +
        "</span>" +
        "</div>";
      // 对齐图例行：图例固定在图表左上，跟随 legend 矩形定位到其右侧同行；
      // 视口过窄放不下时贴右缘显示（避免溢出被裁剪）
      const legendRect = legend.getBoundingClientRect();
      const badgeWidth = el.offsetWidth || 190;
      const priceAxis =
        doc.querySelector(".price-axis") ||
        doc.querySelector(".price-axis-container");
      const axisLeft = priceAxis
        ? priceAxis.getBoundingClientRect().left
        : doc.documentElement.clientWidth;
      const desiredLeft = legendRect.right + 16;
      const maxLeft = axisLeft - badgeWidth - 8;
      el.style.left = Math.max(0, Math.min(desiredLeft, maxLeft)) + "px";
      el.style.top = legendRect.top + "px";
    } catch (e) {
      console.warn("合率徽标更新失败：", e);
    }
  }

  // 徽标样式注入 TV iframe 文档（仅一次），跟随图例字体
  _injectHeliStyle(doc) {
    if (doc.getElementById("cl-heli-style")) return;
    const style = doc.createElement("style");
    style.id = "cl-heli-style";
    style.textContent =
      "#cl-heli-badge{position:fixed;display:flex;flex-direction:column;" +
      "align-items:flex-start;gap:2px;white-space:nowrap;z-index:1000;" +
      "pointer-events:none;font-family:inherit;}" +
      "#cl-heli-badge .cl-heli-row{display:flex;align-items:center;gap:5px;}" +
      "#cl-heli-badge .cl-heli-label{font-size:13px;}" +
      "#cl-heli-badge .cl-heli-value{font-size:14px;font-weight:600;}" +
      "#cl-heli-badge .cl-heli-meta{font-size:11px;opacity:.6;}" +
      "#cl-heli-badge .cl-heli-split{gap:9px;}" +
      "#cl-heli-badge .cl-heli-item{display:inline-flex;align-items:center;gap:2px;" +
      "pointer-events:auto;cursor:help;}" +
      "#cl-heli-badge .cl-heli-symbol{font-size:12px;font-weight:600;line-height:1;}" +
      "#cl-heli-badge .cl-heli-dot{font-size:9px;}" +
      "#cl-heli-badge .cl-heli-dot--small{font-size:8px;}" +
      "#cl-heli-badge .cl-heli-rate{font-size:12px;font-weight:600;}";
    if (doc.head) doc.head.appendChild(style);
  }

  // ===================== 乾卦六爻阶段标注（不限周期） =====================
  // 纯提示层：笔(bi)/线段(xd)两级六爻阶段切换事件并入气泡通道；
  // 同K线已有气泡（背驰/节气/六爻）→ 文字并入同一气泡显示
  _qianWanted() {
    return Utils.get_local_data(Charts.QIAN_ENABLED_KEY) === "1";
  }

  // 将乾卦六爻阶段事件并入气泡列表（同K线多信号并入同一气泡）
  _mergeQianIntoBcs(overlayBcs, qianStages) {
    if (!Array.isArray(qianStages)) return;
    qianStages.forEach((st) => {
      if (!st || !st.points || !st.points.time) return;
      const levelName = st.level === "bi" ? "笔" : st.level === "xd" ? "段" : "";
      const text = `${levelName}·${st.text || st.yao || ""}`;
      const existed = overlayBcs.find((item) => item.time === st.points.time);
      if (existed) {
        existed.text = existed.text ? `${existed.text} ${text}` : text;
      } else {
        overlayBcs.push({
          key: JSON.stringify({
            qian: st.points.time,
            level: st.level,
            yao: st.yao,
          }),
          time: st.points.time,
          price: st.points.price,
          text,
        });
      }
    });
  }

  // ===================== 24节气标注（仅日线） =====================
  // 复用背驰椭圆气泡逻辑：同K线已有背驰气泡 → 节气文字并入该气泡一起显示；
  // 否则节气单独以同样式气泡挂在该K线上方；停牌/休市 → 标注到下一根K线
  _jieqiWanted(symbolKey) {
    return (
      Utils.get_local_data(Charts.JIEQI_ENABLED_KEY) === "1" &&
      /_1D$/.test(symbolKey)
    );
  }

  // 拉取当前K线时间范围内的节气列表（带缓存：范围变化才重新请求）
  _ensureJieqiList(chartData) {
    const bars = chartData.barsResult.bars;
    if (!bars || bars.length === 0) return Promise.resolve(null);
    const key =
      chartData.symbolKey +
      "_" +
      bars[0].time +
      "_" +
      bars[bars.length - 1].time;
    if (this._jieqiKey === key && this._jieqiList) {
      return Promise.resolve(this._jieqiList);
    }
    if (this._jieqiLoadingKey === key) {
      return this._jieqiLoadingPromise || Promise.resolve(null);
    }
    this._jieqiLoadingKey = key;
    this._jieqiLoadingPromise = $.get(
      "/tv/jieqi",
      {
        from: Math.floor(bars[0].time / 1000),
        to: Math.floor(bars[bars.length - 1].time / 1000),
      },
      null,
      "json"
    )
      .then((res) => {
        if (res && res.s === "ok" && Array.isArray(res.list)) {
          if (this._jieqiLoadingKey === key) {
            this._jieqiKey = key;
            this._jieqiList = res.list;
          }
          return res.list;
        }
        return null;
      })
      .catch(() => null)
      .always(() => {
        if (this._jieqiLoadingKey === key) this._jieqiLoadingKey = null;
      });
    return this._jieqiLoadingPromise;
  }

  // 将节气并入气泡列表（修改 overlayBcs / 返回新增项）
  _mergeJieqiIntoBcs(overlayBcs, barsResult) {
    const bars = barsResult.bars;
    if (!bars || bars.length === 0 || !this._jieqiList) return;
    // K线日期按交易所时区偏移（小时）取自然日；A股/港/期货 +8，美股 -5
    const tzOffsets = {
      a: 8,
      hk: 8,
      futures: 8,
      currency: 8,
      currency_spot: 8,
      fx: 8,
      us: -5,
      ny_futures: -5,
    };
    const tz = (tzOffsets[Utils.get_market()] || 8) * 3600 * 1000;
    const barDateStr = (t) =>
      new Date(t + tz).toISOString().slice(0, 10);
    this._jieqiList.forEach((jq) => {
      // 找节气日起的第一根K线（停牌/休市标注到下一交易日）
      let anchor = null;
      for (let i = 0; i < bars.length; i++) {
        if (barDateStr(bars[i].time) >= jq.date) {
          anchor = bars[i];
          break;
        }
      }
      if (!anchor) return;
      // 覆盖层坐标 api 使用"秒"级时间（与 bc.points.time 一致），
      // bars[].time 为毫秒，须除以 1000 对齐，否则 x() 返回 null 气泡全部隐藏
      const anchorTimeSec = Math.floor(anchor.time / 1000);
      // 同K线已有背驰气泡：节气文字并入同一气泡；
      // 多个节气落到同一根K线（长停牌/长假）时仅显示最近的一个（用户要求）
      const existed = overlayBcs.find(
        (bc) => bc.time === anchorTimeSec
      );
      if (existed) {
        const isJieqiOnly = existed.key.indexOf('"jieqi"') >= 0;
        if (isJieqiOnly) {
          // 纯节气气泡：直接替换为最近的节气（key 不变以保留拖动偏移）
          existed.text = jq.name;
        } else if (existed.text.indexOf(jq.name) < 0) {
          // 真实背驰气泡：保留背驰文字，节气部分替换为最近的一个
          existed.text = existed.text.split("｜")[0] + "｜" + jq.name;
        }
        return;
      }
      // 无背驰气泡：节气单独成气泡（锚在该K线高点上方）
      overlayBcs.push({
        key: JSON.stringify({ jieqi: jq.date, name: jq.name }),
        time: anchorTimeSec,
        price: anchor.high,
        text: jq.name,
      });
    });
  }

  // 绘制缠论图表
  draw_chanlun() {
    const code_start = performance.now();

    const chartData = this.getChartData();
    if (!chartData) return;
    this.currentSymbolKey = chartData.symbolKey;

    console.log("Drawing chart for:", chartData.symbolKey);

    // 24节气开关开启且为日线：先确保节气数据就绪再绘制（缓存命中时同步绘制）
    if (this._jieqiWanted(chartData.symbolKey)) {
      const listPromise = this._ensureJieqiList(chartData);
      if (
        !this._jieqiList ||
        !listPromise ||
        listPromise !== Promise.resolve(this._jieqiList)
      ) {
        listPromise.then(() => {
          // 节气数据到位后重绘一次（标的/周期未变时）
          const latest = this.getChartData();
          if (latest && latest.symbolKey === chartData.symbolKey) {
            this.drawChartElements(latest);
          }
        });
        return;
      }
    } else {
      this._jieqiList = null;
      this._jieqiKey = null;
    }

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
  // 跨图贯穿虚线元素缓存 {chartId: HTMLElement}，避免 mousemove 高频查询 DOM
  const crosshairLines = {};
  let crosshairClearBound = false;

  return {
    // 24节气开关的 localStorage 持久化 key
    JIEQI_ENABLED_KEY: "cl_jieqi_enabled",

    // 乾卦六爻开关的 localStorage 持久化 key（默认关闭）
    QIAN_ENABLED_KEY: "cl_qian_enabled",

    // 图表展示
    show_tv_chart: function (id) {
      const chartManager = new ChartManager(id).init();
      managers[id] = chartManager;
      this._bind_crosshair_clear_on_leave();
      return chartManager.widget;
    },
    get_manager: function (id) {
      return managers[id];
    },

    // ---------- 十字线跨图同步（多图布局贯穿虚线） ----------

    // 源图十字时间 -> 在其他图表容器上按同一时间绘制虚线
    sync_crosshair_time: function (sourceId, time) {
      const ids = Object.keys(managers);
      if (ids.length < 2) return;
      for (let i = 0; i < ids.length; i++) {
        if (ids[i] === sourceId) continue;
        const m = managers[ids[i]];
        let x = null;
        try {
          if (m && m.chart) x = this._time_to_x(m.chart, time);
        } catch (e) {
          x = null;
        }
        if (x == null) {
          this._hide_crosshair_line(ids[i]);
        } else {
          this._show_crosshair_line(ids[i], x);
        }
      }
    },

    // 二分反演：目标图上时间 -> x 像素。
    // coordinateToTime(x) 随 x 单调不减；先粗采样定位包含 time 的区间，
    // 再二分细化；目标图可见数据不含该时间则返回 null（不画线）
    _time_to_x: function (chart, time) {
      const ts =
        chart && typeof chart.getTimeScale === "function"
          ? chart.getTimeScale()
          : null;
      if (!ts || typeof ts.coordinateToTime !== "function") return null;
      const width = Math.floor(ts.width());
      if (!(width > 0)) return null;
      const tAt = (x) => {
        try {
          const t = ts.coordinateToTime(x);
          return typeof t === "number" ? t : null;
        } catch (e) {
          return null;
        }
      };
      // 粗采样：48 段定位夹住 time 的相邻两点
      const STEPS = 48;
      let prevX = null;
      let prevT = null;
      for (let s = 0; s <= STEPS; s++) {
        const x = Math.round((width * s) / STEPS);
        const t = tAt(x);
        if (t != null) {
          if (t >= time) {
            if (prevT != null) {
              // 在 (prevX, x] 区间二分细化
              return this._bisect_time(tAt, prevT, prevX, t, x, time);
            }
            // 采样起点即超过目标时间：目标在可见数据左侧之外
            return null;
          }
          prevX = x;
          prevT = t;
        }
      }
      // 全部采样点均小于目标时间：目标在可见数据右侧之外
      return null;
    },

    // 在已知 t1 < time <= t2 的区间 [x1, x2] 内二分求 x
    _bisect_time: function (tAt, t1, x1, t2, x2, time) {
      let lo = x1;
      let hi = x2;
      while (hi - lo > 1) {
        const mid = (lo + hi) >> 1;
        const tm = tAt(mid);
        if (tm == null) {
          // 中点无数据（理论上不应发生，防御）：向左收缩
          hi = mid;
          continue;
        }
        if (tm < time) {
          lo = mid;
        } else {
          hi = mid;
        }
      }
      return hi;
    },

    // 在指定图表容器上显示贯穿虚线（x 为图内像素坐标）
    _show_crosshair_line: function (id, x) {
      const host = document.getElementById("tv_chart_container_" + id);
      if (!host) return;
      let line = crosshairLines[id];
      if (!line || !line.isConnected) {
        line = document.createElement("div");
        line.className = "crosshair-sync-line";
        line.style.cssText =
          "position:absolute;top:0;bottom:0;width:0;" +
          "border-left:1px dashed rgba(150,155,165,0.75);" +
          "pointer-events:none;z-index:900;display:none;";
        if (getComputedStyle(host).position === "static") {
          host.style.position = "relative";
        }
        host.appendChild(line);
        crosshairLines[id] = line;
      }
      line.style.left = x + "px";
      line.style.display = "block";
    },

    // 隐藏指定图表的贯穿虚线
    _hide_crosshair_line: function (id) {
      const line = crosshairLines[id];
      if (line && line.style.display !== "none") {
        line.style.display = "none";
      }
    },

    // 隐藏所有贯穿虚线
    hide_crosshair_lines: function () {
      const ids = Object.keys(crosshairLines);
      for (let i = 0; i < ids.length; i++) {
        this._hide_crosshair_line(ids[i]);
      }
    },

    // 鼠标移出图表区域（回到父页面元素上）时清除贯穿虚线：
    // crossHairMoved 只在图内触发，离开无事件，需在父文档兜底
    _bind_crosshair_clear_on_leave: function () {
      if (crosshairClearBound) return;
      crosshairClearBound = true;
      document.addEventListener("mousemove", () => {
        this.hide_crosshair_lines();
      });
    },
  };
})();
