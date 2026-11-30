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
    BCS: "#D1D4DC", // 背驰气泡背景
    BC_TEXT: "#AD1457", // 背驰气泡文字
    MMD_UP: "#FA8072", // 买点箭头与文字
    MMD_DOWN: "#1E90FF", // 卖点箭头与文字
    MMD_UNDONE: "#FF3B30", // 待确认信号（未定型线上的买卖点）
    AI_PRED: "#8E44AD", // AI 预测区带
  },
  LINE_STYLES: {
    SOLID: 0,
    DOTTED: 1,
    DASHED: 2,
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
