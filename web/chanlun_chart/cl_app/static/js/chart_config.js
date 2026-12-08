// 图表公共配置（唯一颜色来源）
// charts.js（图表渲染）与 /help 指标说明页（图例展示）共用此文件，
// 保证说明页图例的颜色、线宽与图表实际渲染完全一致；修改颜色只改这里。
const CHART_CONFIG = {
  COLORS: {
    DING: "#FA8072", // 顶分型圆点
    DI: "#1E90FF", // 底分型圆点
    BI: "#708090", // 笔 / 笔中枢
    XD: "#00BFFF", // 线段 / 线段中枢
    ZSD: "#FFA710", // 走势段 / 走势段中枢
    BI_ZSS: "#708090", // 笔中枢矩形
    XD_ZSS: "#00BFFF", // 线段中枢矩形
    ZSD_ZSS: "#FFA710", // 走势段中枢矩形
    BCS: "#B45309", // 背驰气泡背景（浅色主题）
    BC_TEXT: "#FFF7ED", // 背驰气泡文字（浅色主题）
    MMD_UP: "#FA8072", // 买点箭头与文字
    MMD_DOWN: "#1E90FF", // 卖点箭头与文字
    MMD_UNDONE: "#FF3B30", // 待确认信号（未定型线上的买卖点）
    AI_PRED: "#8E44AD", // AI 预测区带
    // 注：K线涨跌色已迁移至下方 CHART_OVERRIDES（传入 TV widget），
    // 不再以 COLORS.UP/DOWN 形式存在（曾有零引用死配置，已清理）
  },
  // K线主图涨跌配色 overrides（涨红跌绿，A股习惯）
  // 传入 TradingView.widget 的 overrides 参数；成交量指标颜色在 chart_idx_vol.js 中同色
  CHART_OVERRIDES: {
    "mainSeriesProperties.candleStyle.upColor": "#FF3232",
    "mainSeriesProperties.candleStyle.borderUpColor": "#FF3232",
    "mainSeriesProperties.candleStyle.wickUpColor": "#FF3232",
    "mainSeriesProperties.candleStyle.downColor": "#00A843",
    "mainSeriesProperties.candleStyle.borderDownColor": "#00A843",
    "mainSeriesProperties.candleStyle.wickDownColor": "#00A843",
    "mainSeriesProperties.barStyle.upColor": "#FF3232",
    "mainSeriesProperties.barStyle.downColor": "#00A843",
    // 主图叠加的内置 Volume 指标配色（独立于 candleStyle，须单独覆盖）
    "mainSeriesProperties.volumeStyle.upColor": "#FF3232",
    "mainSeriesProperties.volumeStyle.downColor": "#00A843",
  },
  LINE_STYLES: {
    SOLID: 0,
    DOTTED: 1,
    DASHED: 2,
  },
  // 背驰气泡深色主题配色（浅色主题用 COLORS.BCS / COLORS.BC_TEXT）
  // /help 指标说明页图例展示的是浅色主题配色；图表渲染按当前主题取色
  BC_THEME: {
    dark: { BG: "#F59E0B", TEXT: "#431407" },
  },
  // 按图表主题取背驰气泡配色（主题值大小写不统一："dark"/"Light"，需归一后判断）
  getBcColors(theme) {
    return String(theme).toLowerCase() === "dark"
      ? { BG: this.BC_THEME.dark.BG, TEXT: this.BC_THEME.dark.TEXT }
      : { BG: this.COLORS.BCS, TEXT: this.COLORS.BC_TEXT };
  },
  // 各图形在图表上的线宽（与 charts.js drawChartElements 保持一致）
  LINE_WIDTHS: {
    BI: 1,
    XD: 2,
    ZSD: 3,
    BI_ZSS: 1,
    XD_ZSS: 2,
    ZSD_ZSS: 2,
  },
  CHART_TYPES: [
    "fxs",
    "bis",
    "xds",
    "zsds",
    "bi_zss",
    "xd_zss",
    "zsd_zss",
    "bcs",
    "mmds",
  ],
};
