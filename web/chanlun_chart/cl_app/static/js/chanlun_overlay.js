// 背驰椭圆气泡 + 待确认"?"号 的 DOM 自绘覆盖层
//
// 背景：TradingView 内置图形（balloon / arrow）不支持发光呼吸动画，
// 也不支持"气泡可拖动、K线锚点固定、连接段随拖动拉伸"的自定义交互，
// 因此这两类元素以 DOM 覆盖层实现（挂在 TV 图表 iframe 内主图 pane 上）：
// 1. 背驰椭圆气泡：默认贴近K线锚点（小尖尖朝下抵住锚点）；鼠标可拖动，
//    拖动后锚点处保留固定小圆点，连接线段从锚点拉伸到气泡椭圆边缘，始终可见；
//    拖动偏移仅会话内有效（刷新页面/切换标的周期后回到默认位置）。
// 2. 待确认"?"号（未定型线上的买卖点）：独立底色方框 + 方向小尖 + 问号加粗，
//    问号做发光呼吸动画（尺寸 0.5x ~ 1.8x 渐变，光晕最弱时不消失）。
//
// 坐标换算：TV 公开 API 无坐标转换（此库版本），走内部接口：
//   x = chart.getTimeScale()._timeScale.timeToCoordinate(time)   （相对主 pane 左缘）
//   y = chart.chartModel().mainSeries().priceScale().priceToCoordinate(price)（相对主 pane 顶）
/* global Utils, CHART_CONFIG */

class ChanlunOverlay {
  constructor(manager) {
    this.manager = manager;
    this.chart = manager.chart;
    this.theme = Utils.get_local_data("theme");
    this.items = []; // 当前已创建的 DOM 项
    this._offsets = {}; // 气泡拖动偏移 {key: {x, y, dragged}}，仅会话内有效
    this._root = null; // 覆盖层根容器（iframe 内，覆盖主 pane）
    this._svg = null; // 连接线/锚点 SVG
    this._doc = null; // iframe document
    this._iwin = null; // iframe window
    this._paneEl = null; // 主图 pane 元素
    this._api = null; // 坐标换算函数缓存（随标的/周期变化失效）
    this._dragging = null;
  }

  // 定位 TV iframe 与主 pane，创建覆盖层容器、注入样式、订阅重定位事件
  attach() {
    this._injectStyles(document);
    this._waitForFrame(0);
  }

  // iframe 异步创建：轮询直到找到（最多 ~15s）
  _waitForFrame(times) {
    if (times > 60) {
      console.warn("ChanlunOverlay: iframe 未找到，覆盖层未启用");
      return;
    }
    const host = document.getElementById(
      "tv_chart_container_" + this.manager.id
    );
    const iframe =
      host && host.querySelector("iframe") ? host.querySelector("iframe") : null;
    if (!iframe || !iframe.contentDocument) {
      setTimeout(() => this._waitForFrame(times + 1), 250);
      return;
    }
    this._iwin = iframe.contentWindow;
    this._doc = iframe.contentDocument;
    this._injectStyles(this._doc);
    this._ensureRoot(true);
    // 图表平移/缩放：实时重定位（不等 1s 防抖重绘）
    this.chart
      .onVisibleRangeChanged()
      .subscribe(null, () => this.reposition());
    // pane 尺寸变化（窗口缩放）
    this._iwin.addEventListener("resize", () => {
      this._syncRootBounds();
      this.reposition();
    });
    // 监听主 pane 元素尺寸变化：增删指标 pane 时主 pane 高度变化而
    // window/body 尺寸不变，只有 pane 级 ResizeObserver 能捕获；
    // pane 元素可能因布局变化重建，回调内懒重查并重新观察
    if (typeof ResizeObserver !== "undefined" && this._doc.body) {
      this._ro = new ResizeObserver(() => {
        const prevPane = this._paneEl;
        this._ensureRoot(false);
        if (this._paneEl !== prevPane && this._paneEl) {
          this._ro.disconnect();
          this._ro.observe(this._paneEl);
        }
        this._syncRootBounds();
        this.reposition();
      });
      this._roTarget = null;
      const startObserve = () => {
        const pane = this._doc.querySelector(".chart-markup-table.pane");
        if (pane && pane !== this._roTarget) {
          this._ro.disconnect();
          this._ro.observe(pane);
          this._roTarget = pane;
        }
        if (!this._roTarget) setTimeout(startObserve, 500);
      };
      startObserve();
    }
  }

  // 覆盖层样式（注入父文档与 iframe 文档，类名统一 cl-ov- 前缀避免冲突）
  _injectStyles(doc) {
    if (doc.getElementById("cl-ov-styles")) return;
    const undC = CHART_CONFIG.COLORS.MMD_UNDONE || "#FF3B30";
    const style = doc.createElement("style");
    style.id = "cl-ov-styles";
    style.textContent = `
.cl-ov-root{position:absolute;pointer-events:none;overflow:hidden;z-index:4;}
.cl-ov-svg{position:absolute;left:0;top:0;width:100%;height:100%;}
.cl-ov-bc{position:absolute;pointer-events:auto;cursor:grab;display:flex;align-items:center;
  justify-content:center;font-size:12px;font-weight:600;white-space:nowrap;padding:1px 6px;
  line-height:1.2;user-select:none;-webkit-user-select:none;touch-action:none;}
.cl-ov-bc.cl-ov-dragging{cursor:grabbing;}
.cl-ov-mmd{position:absolute;pointer-events:none;display:flex;align-items:center;justify-content:center;
  padding:2px 8px;font-size:12px;font-weight:700;white-space:nowrap;border-radius:6px;user-select:none;}
.cl-ov-mmd .cl-ov-mmd-q{display:inline-block;margin-left:2px;font-weight:900;transform-origin:center;
  animation:clQPulse 1.5s ease-in-out infinite;}
@keyframes clQPulse{
  0%,100%{transform:scale(.5);text-shadow:0 0 2px ${undC}cc,0 0 4px ${undC}99;}
  50%{transform:scale(1.8);text-shadow:0 0 8px ${undC},0 0 14px ${undC}e6,0 0 22px ${undC}cc;}
}
`;
    (doc.head || doc.documentElement).appendChild(style);
  }

  // 确保根容器挂在主 pane 上（pane 元素可能因布局变化重建，懒重查）
  _ensureRoot(force) {
    if (!this._doc) return false;
    const panes = this._doc.querySelectorAll(".chart-markup-table.pane");
    const paneEl = panes.length > 0 ? panes[0] : null; // 第一个 pane 即主图（主序列）
    if (!paneEl) return false;
    // pane 重建后旧元素脱离文档（body 尺寸不变，仅靠 root 脱离检测不够）
    if (
      force ||
      !this._paneEl ||
      !this._doc.contains(this._root) ||
      !this._doc.contains(this._paneEl)
    ) {
      this._paneEl = paneEl;
      if (!this._root) {
        this._root = this._doc.createElement("div");
        this._root.className = "cl-ov-root";
        this._svg = this._doc.createElementNS(
          "http://www.w3.org/2000/svg",
          "svg"
        );
        this._svg.setAttribute("class", "cl-ov-svg");
        this._root.appendChild(this._svg);
        this._doc.body.appendChild(this._root);
      }
      this._syncRootBounds();
    }
    return true;
  }

  // 根容器覆盖主 pane 区域（pane 相对 iframe 视口定位）
  _syncRootBounds() {
    if (!this._root || !this._paneEl) return;
    const rect = this._paneEl.getBoundingClientRect();
    this._root.style.left = rect.left + "px";
    this._root.style.top = rect.top + "px";
    this._root.style.width = rect.width + "px";
    this._root.style.height = rect.height + "px";
  }

  // 坐标换算（内部 API，缓存；标的/周期变化后由 clearAll 失效）
  _apiFns() {
    if (this._api) return this._api;
    let ts, ps;
    try {
      ts = this.chart.getTimeScale()._timeScale;
      ps = this.chart.chartModel().mainSeries().priceScale();
    } catch (e) {
      return null;
    }
    this._api = {
      x: (t) => {
        try {
          return ts.timeToCoordinate(t);
        } catch (e) {
          return null;
        }
      },
      y: (p) => {
        try {
          return ps.priceToCoordinate(p);
        } catch (e) {
          return null;
        }
      },
    };
    return this._api;
  }

  // 全量重建（drawChartElements 每次调用；DOM 重建很轻）
  render(bcs, mmds) {
    this._clearItems();
    if (!this._ensureRoot(false)) return;
    const bcColors = CHART_CONFIG.getBcColors(this.theme);
    bcs.forEach((bc) => this._addBc(bc, bcColors));
    mmds.forEach((mmd) => this._addMmd(mmd));
    this.reposition();
    this._watchStart();
  }

  // 轮询守卫：价格刻度拖动/自动缩放切换等改变 priceToCoordinate 结果，
  // 但 TV 无对应公开事件、时间轴/窗口/pane 事件均不触发（实测 reposition 0 调用）。
  // 有元素时每 250ms 检测首个锚点坐标，变化才全量重定位（空闲仅 2 次纯计算）
  _watchStart() {
    if (this._watchTimer) return;
    this._lastWatch = null;
    this._watchTimer = setInterval(() => {
      if (!this._root || this.items.length === 0) {
        clearInterval(this._watchTimer);
        this._watchTimer = null;
        return;
      }
      const api = this._apiFns();
      if (!api) return;
      const it = this.items[0];
      const ax = api.x(it.time);
      const ay = api.y(it.price);
      if (ax == null || ay == null) return;
      const last = this._lastWatch;
      if (last && Math.abs(ax - last.ax) < 0.5 && Math.abs(ay - last.ay) < 0.5)
        return;
      this._lastWatch = { ax, ay };
      this.reposition();
    }, 250);
  }

  // 移除全部 DOM 项（根容器保留复用）
  _clearItems() {
    this.items.forEach((it) => {
      if (it.el && it.el.parentNode) it.el.parentNode.removeChild(it.el);
      if (it.line) it.line.remove();
      if (it.tip) it.tip.remove();
    });
    this.items = [];
    this._dragging = null;
  }

  // 清空（clear_draw_chanlun 调用）："last" 保留拖动偏移（tick 场景勿打断用户拖动结果），
  // 全量清除（切标的/周期/加载）同时失效坐标缓存与拖动偏移
  clearAll(clearType) {
    this._clearItems();
    this._api = null;
    if (clearType !== "last") {
      this._offsets = {};
    }
  }

  // 创建背驰气泡（可拖动、连接线）
  // 形状与原 TV balloon 一致：宽度自适应文字的圆角长方形（四角椭圆弧度），非正圆椭圆
  _addBc(bc, bcColors) {
    const doc = this._doc;
    const el = doc.createElement("div");
    el.className = "cl-ov-bc";
    el.style.background = this._hexToRgba(bcColors.BG, 0.68);
    el.style.color = bcColors.TEXT;
    el.style.border = "1px solid " + this._hexToRgba(bcColors.BG, 0.9);
    el.textContent = bc.text;
    el.title = "背驰（可拖动）";
    const ns = "http://www.w3.org/2000/svg";
    const line = doc.createElementNS(ns, "line");
    line.setAttribute("stroke", this._hexToRgba(bcColors.BG, 0.85));
    line.setAttribute("stroke-width", "1.5");
    const tip = doc.createElementNS(ns, "polygon");
    tip.setAttribute("fill", this._hexToRgba(bcColors.BG, 0.9));
    this._svg.appendChild(line);
    this._svg.appendChild(tip);
    this._root.appendChild(el);
    // 尺寸自适应文字：先按内容布局，再测量实际宽高（胶囊高度=文字行高+上下内边距+边框）
    const w = el.offsetWidth || Math.max(40, bc.text.length * 12);
    const h = el.offsetHeight || 20;
    el.style.borderRadius = h / 2 + "px"; // 四角椭圆弧度（胶囊圆角）
    const item = {
      kind: "bc",
      key: bc.key,
      time: bc.time,
      price: bc.price,
      w,
      h,
      el,
      line,
      tip,
      off: this._offsets[bc.key] || { x: 0, y: 0, dragged: false },
    };
    this.items.push(item);
    this._bindDrag(item);
  }

  // 创建待确认"?"号方框（底色方框 + 方向小尖 + 问号发光呼吸）
  _addMmd(mmd) {
    const doc = this._doc;
    const c = CHART_CONFIG.COLORS.MMD_UNDONE || "#FF3B30";
    const el = doc.createElement("div");
    el.className = "cl-ov-mmd";
    el.style.background = this._hexToRgba(c, 0.16);
    el.style.border = "1px solid " + c;
    el.style.color = c;
    el.style.boxShadow = "0 0 6px " + this._hexToRgba(c, 0.35);
    const textSpan = doc.createElement("span");
    textSpan.textContent = mmd.text;
    const qSpan = doc.createElement("span");
    qSpan.className = "cl-ov-mmd-q";
    qSpan.textContent = "?";
    el.appendChild(textSpan);
    el.appendChild(qSpan);
    // 方向小尖：保持 arrow_up（买点在K线下方尖朝上）/ arrow_down 语义
    const tipEl = doc.createElement("div");
    tipEl.style.cssText = `position:absolute;left:50%;transform:translateX(-50%);
      width:0;height:0;border-left:5px solid transparent;border-right:5px solid transparent;`;
    if (mmd.isBuy) {
      tipEl.style.top = "-6px";
      tipEl.style.borderBottom = "6px solid " + c;
    } else {
      tipEl.style.bottom = "-6px";
      tipEl.style.borderTop = "6px solid " + c;
    }
    el.appendChild(tipEl);
    this._root.appendChild(el);
    this.items.push({
      kind: "mmd",
      key: mmd.key,
      time: mmd.time,
      price: mmd.price,
      isBuy: mmd.isBuy,
      el,
      w: 0, // append 后测量
      h: 0,
    });
  }

  // 重定位全部项（图表平移/缩放/resize/high-frequency 调用，保持轻量）
  reposition() {
    if (!this._root || this.items.length === 0) return;
    const api = this._apiFns();
    if (!api) return;
    // pane 位置可能因增删指标 pane 变化，顺带同步
    this._syncRootBounds();
    this.items.forEach((it) => this._repositionItem(it, api));
  }

  _repositionItem(item, api) {
    const ax = api.x(item.time);
    const ay = api.y(item.price);
    if (ax == null || ay == null) {
      item.el.style.display = "none";
      if (item.line) item.line.style.display = "none";
      if (item.tip) item.tip.style.display = "none";
      return;
    }
    item.el.style.display = "flex";
    if (item.kind === "mmd") {
      if (!item.w) {
        // 首次定位时测量实际尺寸
        item.w = item.el.offsetWidth || 46;
        item.h = item.el.offsetHeight || 22;
      }
      const dir = item.isBuy ? 1 : -1; // 买点在K线下方，卖点在上方
      item.el.style.left = ax - item.w / 2 + "px";
      item.el.style.top = ay + dir * (item.h / 2 + 12) - item.h / 2 + "px";
      return;
    }

    // ---- bc 气泡 ----
    const off = item.off.dragged
      ? item.off
      : { x: 0, y: -(item.h / 2 + 8) }; // 默认：气泡下缘贴近锚点上方
    const cx = ax + off.x;
    const cy = ay + off.y;
    item.el.style.left = cx - item.w / 2 + "px";
    item.el.style.top = cy - item.h / 2 + "px";
    if (!item.off.dragged) {
      // 默认状态：小尖尖从气泡底边正中抵住K线锚点（经典 balloon 尾巴），连线隐藏
      item.line.style.display = "none";
      item.tip.style.display = "";
      item.tip.setAttribute(
        "points",
        `${ax - 5},${ay - 8} ${ax + 5},${ay - 8} ${ax},${ay}`
      );
      return;
    }
    // 拖动状态：锚点固定小方块，连接线从锚点拉伸到气泡圆角矩形边界（连接始终保留）
    const dx = cx - ax;
    const dy = cy - ay;
    // 矩形边界参数（<1 锚点在矩形外；圆角半径小，按矩形近似即可）
    const tx = dx !== 0 ? item.w / 2 / Math.abs(dx) : Infinity;
    const ty = dy !== 0 ? item.h / 2 / Math.abs(dy) : Infinity;
    const tEdge = Math.min(tx, ty);
    item.tip.setAttribute(
      "points",
      `${ax - 3.2},${ay} ${ax + 3.2},${ay} ${ax + 3.2},${ay - 3.2} ${ax - 3.2},${ay - 3.2}`
    ); // 锚点小方块（固定于K线）
    item.tip.style.display = "";
    item.line.style.display = "";
    item.line.setAttribute("x1", ax);
    item.line.setAttribute("y1", ay);
    item.line.setAttribute("x2", tEdge >= 1 ? ax : cx - dx * tEdge);
    item.line.setAttribute("y2", tEdge >= 1 ? ay : cy - dy * tEdge);
  }

  // 气泡拖动（pointer capture；仅平移气泡中心偏移，锚点/K线不动）
  _bindDrag(item) {
    const el = item.el;
    el.addEventListener("pointerdown", (ev) => {
      ev.stopPropagation();
      ev.preventDefault();
      // 合成事件等场景 capture 可能抛异常，失败不阻断拖动
      try {
        el.setPointerCapture(ev.pointerId);
      } catch (e) {
        /* noop */
      }
      el.classList.add("cl-ov-dragging");
      const base = item.off.dragged
        ? item.off
        : { x: 0, y: -(item.h / 2 + 8) };
      this._dragging = {
        item,
        px: ev.clientX,
        py: ev.clientY,
        base,
      };
    });
    el.addEventListener("pointermove", (ev) => {
      if (!this._dragging || this._dragging.item !== item) return;
      ev.stopPropagation();
      const drag = this._dragging;
      item.off = {
        x: drag.base.x + (ev.clientX - drag.px),
        y: drag.base.y + (ev.clientY - drag.py),
        dragged: true,
      };
      this._offsets[item.key] = item.off;
      const api = this._apiFns();
      if (api) this._repositionItem(item, api);
    });
    const endDrag = () => {
      if (this._dragging && this._dragging.item === item) {
        this._dragging = null;
        el.classList.remove("cl-ov-dragging");
      }
    };
    el.addEventListener("pointerup", endDrag);
    el.addEventListener("pointercancel", endDrag);
  }

  // 将当前 DOM 标注层烘焙进截图 canvas（快照拦截时调用）。
  // TV takeClientSnapshot 的 canvas 尺寸=iframe 视口×dpr，DOM 标注坐标为
  // iframe 视口 CSS 坐标，故 ctx.scale 后按 CSS 坐标直接绘制即可。
  bakeTo(canvas) {
    if (!this._root || !this._doc || !canvas || this.items.length === 0) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const rootRect = this._root.getBoundingClientRect(); // 相对 iframe 视口
    const docEl = this._doc.documentElement;
    const sx = canvas.width / (docEl.clientWidth || 1);
    const sy = canvas.height / (docEl.clientHeight || 1);
    ctx.save();
    ctx.scale(sx, sy);
    this.items.forEach((it) => {
      if (!it.el || it.el.style.display === "none") return;
      const x = rootRect.left + (parseFloat(it.el.style.left) || 0);
      const y = rootRect.top + (parseFloat(it.el.style.top) || 0);
      if (it.kind === "mmd") {
        this._bakeMmd(ctx, it, x, y);
      } else {
        this._bakeBc(ctx, it, x, y, rootRect);
      }
    });
    ctx.restore();
  }

  _bakeBc(ctx, it, x, y, rootRect) {
    const w = it.w || it.el.offsetWidth;
    const h = it.h || it.el.offsetHeight;
    // 连接线（拖动态可见；SVG 坐标相对 root 原点）
    if (it.line && it.line.style.display !== "none") {
      ctx.strokeStyle = it.line.getAttribute("stroke") || "#999";
      ctx.lineWidth = parseFloat(it.line.getAttribute("stroke-width")) || 1.5;
      ctx.beginPath();
      ctx.moveTo(
        rootRect.left + (+it.line.getAttribute("x1") || 0),
        rootRect.top + (+it.line.getAttribute("y1") || 0)
      );
      ctx.lineTo(
        rootRect.left + (+it.line.getAttribute("x2") || 0),
        rootRect.top + (+it.line.getAttribute("y2") || 0)
      );
      ctx.stroke();
    }
    // 尖角/锚点方块（polygon）
    if (it.tip && it.tip.style.display !== "none") {
      const pts = (it.tip.getAttribute("points") || "")
        .trim()
        .split(/\s+/)
        .map((p) => p.split(",").map(Number))
        .filter((p) => p.length === 2 && !isNaN(p[0]) && !isNaN(p[1]));
      if (pts.length >= 3) {
        ctx.fillStyle = it.tip.getAttribute("fill") || "#999";
        ctx.beginPath();
        pts.forEach((p, i) => {
          const px = rootRect.left + p[0];
          const py = rootRect.top + p[1];
          if (i === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });
        ctx.closePath();
        ctx.fill();
      }
    }
    // 胶囊圆角矩形（背景+边框）
    const cs = this._doc.defaultView.getComputedStyle(it.el);
    const r = h / 2;
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
    ctx.fillStyle = it.el.style.background || "rgba(153,153,153,0.68)";
    ctx.fill();
    ctx.strokeStyle = cs.borderTopColor || "rgba(153,153,153,0.9)";
    ctx.lineWidth = 1;
    ctx.stroke();
    this._bakeText(ctx, it.el, x + w / 2, y + h / 2);
  }

  _bakeMmd(ctx, it, x, y) {
    const w = it.w || it.el.offsetWidth || 46;
    const h = it.h || it.el.offsetHeight || 22;
    const cs = this._doc.defaultView.getComputedStyle(it.el);
    const borderColor = cs.borderTopColor || "#FF3B30";
    // 方向小尖（CSS border 三角：买点上尖、卖点下尖）
    const cx = x + w / 2;
    ctx.beginPath();
    if (it.isBuy) {
      ctx.moveTo(cx, y - 6);
      ctx.lineTo(cx - 5, y);
      ctx.lineTo(cx + 5, y);
    } else {
      ctx.moveTo(cx, y + h + 6);
      ctx.lineTo(cx - 5, y + h);
      ctx.lineTo(cx + 5, y + h);
    }
    ctx.closePath();
    ctx.fillStyle = borderColor;
    ctx.fill();
    // 圆角方框（背景+边框）
    const r = 6;
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
    ctx.fillStyle = it.el.style.background || "rgba(255,59,48,0.16)";
    ctx.fill();
    ctx.strokeStyle = borderColor;
    ctx.lineWidth = 1;
    ctx.stroke();
    // 文字 + 问号（两个 span 合并）
    this._bakeText(ctx, it.el, x + w / 2, y + h / 2);
  }

  _bakeText(ctx, el, cx, cy) {
    const cs = this._doc.defaultView.getComputedStyle(el);
    ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    ctx.fillStyle = cs.color;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(el.textContent, cx, cy);
  }

  _hexToRgba(hex, alpha) {
    let h = (hex || "#999999").replace("#", "");
    if (h.length === 3) {
      h = h
        .split("")
        .map((c) => c + c)
        .join("");
    }
    const n = parseInt(h, 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
  }
}
