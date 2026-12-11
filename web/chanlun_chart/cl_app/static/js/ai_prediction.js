var AIPrediction = (function () {
  const resolutionToFrequency = {
    "10S": "10s",
    "30S": "30s",
    "1": "1m",
    "2": "2m",
    "3": "3m",
    "5": "5m",
    "10": "10m",
    "15": "15m",
    "30": "30m",
    "60": "60m",
    "120": "120m",
    "180": "3h",
    "240": "4h",
    "1D": "d",
    "2D": "2d",
    "1W": "w",
    "1M": "m",
    "12M": "y",
  };

  function symbolInfo(manager) {
    const symbolInterval = manager.widget.symbolInterval();
    const symbol = symbolInterval.symbol || "";
    const parts = symbol.split(":");
    const market = parts[0] || Utils.get_market();
    const code = parts[1] || Utils.get_code();
    const frequency =
      resolutionToFrequency[String(symbolInterval.interval)] ||
      String(symbolInterval.interval);
    return { market, code, frequency };
  }

  function ensureContainer(manager) {
    const chartData = manager.getChartData();
    const symbolKey = chartData
      ? chartData.symbolKey
      : manager.widget.symbolInterval().symbol +
        "_" +
        manager.widget.symbolInterval().interval;
    const container = manager.initChartContainer(symbolKey);
    container.ai_pred_bis = container.ai_pred_bis || [];
    container.ai_pred_levels = container.ai_pred_levels || [];
    return container;
  }

  function removeItems(manager, items) {
    items.forEach(function (item) {
      try {
        item.id.then(function (_id) {
          manager.chart.removeEntity(_id);
        });
      } catch (e) {
        console.warn("Failed to remove AI prediction entity:", e);
      }
    });
  }

  function classificationClasses(completeClassification) {
    if (
      completeClassification &&
      Array.isArray(completeClassification.classes)
    ) {
      return completeClassification.classes;
    }
    return [];
  }

  function classColor(predictionClass, index) {
    const colors = {
      up: "#16A085",
      down: "#C0392B",
      range: "#8E44AD",
      shock: "#8E44AD",
    };
    return (
      predictionClass.color ||
      colors[predictionClass.direction] ||
      [CHART_CONFIG.COLORS.AI_PRED, "#2874A6", "#D68910"][index % 3]
    );
  }

  function escapeHtml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // ---------- 顶栏下拉菜单（唯一"AI预测"按钮点击展开） ----------

  let menuEl = null;

  function closeMenu() {
    if (menuEl) {
      menuEl.remove();
      menuEl = null;
      document.removeEventListener("mousedown", onDocMouseDown, true);
    }
  }

  function onDocMouseDown(ev) {
    if (menuEl && !menuEl.contains(ev.target)) closeMenu();
  }

  // TV iframe 同源：在 iframe document 中按文本找到"AI预测"按钮，
  // 换算成父页面坐标；找不到时回退到图表容器右上（工具栏下方）
  function locateTvButton(manager) {
    try {
      const host = document.getElementById(
        "tv_chart_container_" + manager.id
      );
      const iframe = host ? host.querySelector("iframe") : null;
      if (!iframe || !iframe.contentDocument) return null;
      const fdoc = iframe.contentDocument;
      const nodes = fdoc.querySelectorAll(
        ".apply-common-tooltip, button, [role=button]"
      );
      let btn = null;
      for (let i = 0; i < nodes.length; i++) {
        const el = nodes[i];
        if (el.offsetParent === null || el.textContent === null) continue;
        const text = el.textContent.trim();
        if (text === "AI预测" && el.textContent.length <= 8 && !btn) {
          // 取最内层匹配，避免容器误命中
          btn = el;
        }
      }
      if (!btn) return null;
      const fRect = iframe.getBoundingClientRect();
      const bRect = btn.getBoundingClientRect();
      return {
        left: fRect.left + bRect.left,
        top: fRect.top + bRect.bottom,
        right: fRect.right,
      };
    } catch (e) {
      return null;
    }
  }

  function toggleMenu(manager) {
    if (menuEl) {
      closeMenu();
      return;
    }
    const items = [
      { text: "AI 预测", act: function () { predict(manager); } },
      { text: "显示预测", act: function () { loadLatest(manager); } },
      { text: "隐藏预测", act: function () { clear(manager); } },
      { text: "删除预测", act: function () { deleteLatest(manager); } },
    ];
    const menu = document.createElement("div");
    menu.className = "ai-prediction-menu";
    menu.style.position = "absolute";
    menu.style.zIndex = "2000";
    menu.style.minWidth = "132px";
    menu.style.padding = "4px";
    menu.style.background = "rgba(255,255,255,0.97)";
    menu.style.border = "1px solid rgba(0,0,0,0.12)";
    menu.style.borderRadius = "6px";
    menu.style.boxShadow = "0 6px 24px rgba(0,0,0,0.18)";
    menu.style.fontSize = "13px";
    menu.style.color = "#1F2933";
    items.forEach(function (item) {
      const li = document.createElement("div");
      li.textContent = item.text;
      li.style.padding = "7px 14px";
      li.style.borderRadius = "4px";
      li.style.cursor = "pointer";
      li.style.whiteSpace = "nowrap";
      li.addEventListener("mouseenter", function () {
        li.style.background = "rgba(64,128,255,0.12)";
      });
      li.addEventListener("mouseleave", function () {
        li.style.background = "transparent";
      });
      li.addEventListener("click", function () {
        closeMenu();
        item.act();
      });
      menu.appendChild(li);
    });
    document.body.appendChild(menu);

    const rect = locateTvButton(manager);
    const vw = window.innerWidth;
    let left;
    let top;
    if (rect) {
      left = Math.min(rect.left, vw - menu.offsetWidth - 8);
      top = rect.top + 4;
    } else {
      const host = document.getElementById(
        "tv_chart_container_" + manager.id
      );
      const hRect = host ? host.getBoundingClientRect() : null;
      left = hRect ? hRect.right - menu.offsetWidth - 70 : vw - 200;
      top = hRect ? hRect.top + 46 : 46;
    }
    menu.style.left = Math.max(4, left) + "px";
    menu.style.top = Math.max(4, top) + "px";

    menuEl = menu;
    document.addEventListener("mousedown", onDocMouseDown, true);
  }

  // ---------- 面板（右上折叠详情） ----------

  function panelRoot(manager) {
    if (typeof document === "undefined") return null;
    const id = manager && manager.id ? "tv_chart_container_" + manager.id : "";
    const root = id ? document.getElementById(id) : null;
    if (!root) return null;
    const position =
      typeof getComputedStyle === "function"
        ? getComputedStyle(root).position
        : root.style.position;
    if (!position || position === "static") {
      root.style.position = "relative";
    }
    return root;
  }

  function classPanelHtml(predictionClass, index, color) {
    const probability = Math.round(Number(predictionClass.probability || 0) * 100);
    const open = index === 0 ? " open" : "";
    return (
      "<details class=\"ai-prediction-class\"" +
      open +
      ">" +
      "<summary>" +
      "<span style=\"display:inline-block;width:8px;height:8px;border-radius:50%;background:" +
      color +
      ";margin-right:6px;\"></span>" +
      escapeHtml(predictionClass.name || "完全分类") +
      " <strong>" +
      probability +
      "%</strong>" +
      "</summary>" +
      "<div class=\"ai-prediction-detail\">" +
      detailRow("触发", predictionClass.trigger) +
      detailRow("边界", predictionClass.boundary) +
      detailRow("应对", predictionClass.action) +
      detailRow("依据", predictionClass.basis) +
      "</div>" +
      "</details>"
    );
  }

  function detailRow(label, value) {
    if (!value) return "";
    return (
      "<div class=\"ai-prediction-row\"><b>" +
      label +
      "：</b>" +
      escapeHtml(value) +
      "</div>"
    );
  }

  function renderPanel(manager, container, completeClassification, classes) {
    const root = panelRoot(manager);
    if (!root) return;
    if (container.ai_pred_panel) {
      container.ai_pred_panel.remove();
      container.ai_pred_panel = null;
    }
    const panel = document.createElement("div");
    panel.className = "ai-prediction-panel";
    panel.style.position = "absolute";
    panel.style.top = "44px";
    panel.style.right = "66px";
    panel.style.width = "360px";
    panel.style.maxWidth = "42%";
    panel.style.maxHeight = "52%";
    panel.style.overflowY = "auto";
    panel.style.zIndex = "20";
    panel.style.padding = "10px 12px";
    panel.style.border = "1px solid rgba(142, 68, 173, 0.22)";
    panel.style.borderRadius = "6px";
    panel.style.background = "rgba(255, 255, 255, 0.92)";
    panel.style.boxShadow = "0 4px 18px rgba(0, 0, 0, 0.14)";
    panel.style.fontSize = "12px";
    panel.style.lineHeight = "1.55";
    panel.style.color = "#1F2933";
    panel.style.pointerEvents = "auto";
    panel.innerHTML =
      "<div style=\"font-weight:700;font-size:13px;margin-bottom:6px;\">AI完全分类</div>" +
      "<div style=\"margin-bottom:6px;color:#4B5563;\">" +
      escapeHtml(completeClassification.summary || "") +
      "</div>" +
      "<div style=\"margin-bottom:8px;color:#6B7280;\">" +
      escapeHtml(completeClassification.current_structure || "") +
      "</div>" +
      classes
        .map(function (predictionClass, index) {
          return classPanelHtml(predictionClass, index, classColor(predictionClass, index));
        })
        .join("");
    root.appendChild(panel);
    container.ai_pred_panel = panel;
  }

  // ---------- DOM 多行标签层（解决 TV balloon 不换行/截断/重叠） ----------
  //
  // 背景：TV balloon 实测不支持换行（\n 被压成一行且长文本截断），
  // 未来区域多标签互相覆盖。因此预测文字统一改为 TV iframe 内 DOM 标签卡：
  // 每个分类一张卡（锚定首根笔终点），卡内多行分行列出类名+概率、
  // 各笔说明与边界文字；相邻卡片重叠时纵向错开（只纵向，不横移锚点）。

  function hexToRgba(hex, alpha) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ""));
    if (!m) return hex;
    const n = parseInt(m[1], 16);
    return (
      "rgba(" +
      ((n >> 16) & 255) +
      "," +
      ((n >> 8) & 255) +
      "," +
      (n & 255) +
      "," +
      alpha +
      ")"
    );
  }

  function injectLabelStyles(fdoc) {
    if (fdoc.getElementById("cl-ai-label-styles")) return;
    const style = fdoc.createElement("style");
    style.id = "cl-ai-label-styles";
    style.textContent = `
.cl-ai-label-card{position:absolute;pointer-events:auto;z-index:5;
  max-width:150px;padding:6px 9px;font-size:11px;line-height:1.6;
  color:#1F2933;background:rgba(255,255,255,0.9);
  border:1px solid rgba(0,0,0,0.1);border-left:3px solid #2874A6;
  border-radius:5px;box-shadow:0 2px 10px rgba(0,0,0,0.12);
  word-break:break-all;white-space:normal;
  cursor:grab;user-select:none;-webkit-user-select:none;touch-action:none;}
.cl-ai-label-card.cl-ai-dragging{cursor:grabbing;box-shadow:0 4px 16px rgba(0,0,0,0.22);}
.cl-ai-label-svg{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;z-index:4;}
.cl-ai-label-title{font-weight:700;margin-bottom:2px;}
`;
    (fdoc.head || fdoc.documentElement).appendChild(style);
  }

  function ensureLabelLayer(manager) {
    let layer = manager._aiLabelLayer;
    if (layer) return layer;
    const host = document.getElementById("tv_chart_container_" + manager.id);
    const iframe = host ? host.querySelector("iframe") : null;
    if (!iframe || !iframe.contentDocument) return null;
    const fdoc = iframe.contentDocument;
    injectLabelStyles(fdoc);
    const root = fdoc.createElement("div");
    root.className = "cl-ai-label-root";
    root.style.position = "absolute";
    root.style.pointerEvents = "none";
    root.style.zIndex = "5";
    // 连线/锚点 SVG 层（连线始终显示，颜色随分类；拖动后拉伸跟随）
    const svg = fdoc.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "cl-ai-label-svg");
    root.appendChild(svg);
    root.style.left = "0";
    root.style.top = "0";
    root.style.width = "100%";
    root.style.height = "100%";
    root.style.overflow = "hidden";
    fdoc.body.appendChild(root);
    layer = {
      iframe: iframe,
      fdoc: fdoc,
      root: root,
      svg: svg,
      cards: [],
      api: null,
      sub: null,
      onResize: null,
      dragging: null,
    };
    // 平移/缩放实时重定位
    layer.sub = function () {
      repositionLabels(manager);
    };
    try {
      manager.chart
        .onVisibleRangeChanged()
        .subscribe(null, layer.sub);
    } catch (e) {
      console.warn("AI prediction label: subscribe failed", e);
    }
    layer.onResize = function () {
      repositionLabels(manager);
    };
    iframe.contentWindow.addEventListener("resize", layer.onResize);
    manager._aiLabelLayer = layer;
    return layer;
  }

  function labelApiFns(manager, layer) {
    if (layer.api) return layer.api;
    let ts, ps;
    try {
      ts = manager.chart.getTimeScale()._timeScale;
      ps = manager.chart.chartModel().mainSeries().priceScale();
    } catch (e) {
      return null;
    }
    layer.api = {
      x: function (t) {
        try {
          return ts.timeToCoordinate(t);
        } catch (e) {
          return null;
        }
      },
      y: function (p) {
        try {
          return ps.priceToCoordinate(p);
        } catch (e) {
          return null;
        }
      },
    };
    return layer.api;
  }

  function buildLabelCard(manager, layer, classes, index) {
    const prediction = classes[index];
    const color = classColor(prediction, index);
    const probability = Math.round(
      Number(prediction.probability || 0) * 100
    );
    const fdoc = layer.fdoc;
    const el = fdoc.createElement("div");
    el.className = "cl-ai-label-card";
    el.style.borderLeftColor = color;
    let html =
      '<div class="cl-ai-label-title" style="color:' +
      escapeHtml(color) +
      '">' +
      escapeHtml(prediction.name || "完全分类") +
      " " +
      probability +
      "%</div>";
    (prediction.bis || []).forEach(function (bi) {
      if (bi.text) {
        html += "<div>· " + escapeHtml(bi.text) + "</div>";
      }
    });
    (prediction.levels || []).forEach(function (level) {
      if (level.text) {
        html += "<div>— " + escapeHtml(level.text) + "</div>";
      }
    });
    el.innerHTML = html;
    el.title = "可拖动；双击回到默认位置";
    layer.root.appendChild(el);
    // 锚点：首根笔终点（笔说明与边界线汇聚处，语义上的"预测起点"）
    const firstBiEnd =
      prediction.bis && prediction.bis[0] && prediction.bis[0].points
        ? prediction.bis[0].points[1]
        : null;
    if (!firstBiEnd) {
      el.remove();
      return null;
    }
    // 连线（锚点→卡片边界，始终显示）+ 锚点小圆点，随分类配色
    const ns = "http://www.w3.org/2000/svg";
    const line = fdoc.createElementNS(ns, "line");
    line.setAttribute("stroke", color);
    line.setAttribute("stroke-opacity", "0.75");
    line.setAttribute("stroke-width", "1.2");
    const dot = fdoc.createElementNS(ns, "circle");
    dot.setAttribute("r", "2.6");
    dot.setAttribute("fill", color);
    layer.svg.appendChild(line);
    layer.svg.appendChild(dot);
    const card = {
      el: el,
      line: line,
      dot: dot,
      time: firstBiEnd.time,
      price: firstBiEnd.price,
      w: el.offsetWidth || 150,
      h: el.offsetHeight || 40,
      off: { x: 0, y: 0, dragged: false }, // 相对默认位置的拖动偏移
    };
    bindCardDrag(manager, layer, card);
    return card;
  }

  // 卡片拖动（与背驰气泡一致的 pointer capture 模式）；
  // 双击重置：off 复位并回到默认自动避让位置
  function bindCardDrag(manager, layer, card) {
    const el = card.el;
    el.addEventListener("pointerdown", function (ev) {
      ev.stopPropagation();
      ev.preventDefault();
      try {
        el.setPointerCapture(ev.pointerId);
      } catch (e) {
        /* capture 失败不阻断拖动 */
      }
      el.classList.add("cl-ai-dragging");
      layer.dragging = {
        card: card,
        px: ev.clientX,
        py: ev.clientY,
        base: { x: card.off.x, y: card.off.y },
      };
    });
    el.addEventListener("pointermove", function (ev) {
      const drag = layer.dragging;
      if (!drag || drag.card !== card) return;
      ev.stopPropagation();
      card.off = {
        x: drag.base.x + (ev.clientX - drag.px),
        y: drag.base.y + (ev.clientY - drag.py),
        dragged: true,
      };
      repositionLabels(manager);
    });
    const endDrag = function () {
      if (layer.dragging && layer.dragging.card === card) {
        layer.dragging = null;
        el.classList.remove("cl-ai-dragging");
      }
    };
    el.addEventListener("pointerup", endDrag);
    el.addEventListener("pointercancel", endDrag);
    el.addEventListener("dblclick", function (ev) {
      ev.stopPropagation();
      card.off = { x: 0, y: 0, dragged: false };
      repositionLabels(manager);
    });
  }

  function renderLabels(manager, container, classes) {
    destroyLabelLayer(manager, false);
    const layer = ensureLabelLayer(manager);
    if (!layer) return;
    for (let i = 0; i < classes.length; i++) {
      const card = buildLabelCard(manager, layer, classes, i);
      if (card) layer.cards.push(card);
    }
    repositionLabels(manager);
    container.ai_pred_labels_dom = true;
  }

  function repositionLabels(manager) {
    const layer = manager._aiLabelLayer;
    if (!layer || layer.cards.length === 0) return;
    const api = labelApiFns(manager, layer);
    if (!api) return;
    const placed = [];
    const rootW = layer.root.clientWidth || 800;
    const rootH = layer.root.clientHeight || 400;
    layer.cards.forEach(function (card) {
      const ax = api.x(card.time);
      const ay = api.y(card.price);
      if (ax == null || ay == null) {
        card.el.style.display = "none";
        card.line.style.display = "none";
        card.dot.style.display = "none";
        return;
      }
      card.el.style.display = "block";
      card.line.style.display = "";
      card.dot.style.display = "";
      // 默认位置每次从当前锚点重算（锚点右侧 + 边界收缩 + 纵向避让），
      // 使拖动偏移始终相对"锚点锚定的默认位"，平移/缩放后卡片跟随锚点
      let left = Math.round(ax) + 8;
      let top = Math.round(ay) - card.h / 2;
      // 边界收缩：不出主 pane 可视区
      if (left + card.w > rootW - 4) {
        left = Math.max(4, rootW - card.w - 4);
      }
      // 纵向避让：与已放置卡片相交时向下错开（只纵向，不横移锚点）
      for (let i = 0; i < placed.length; i++) {
        const p = placed[i];
        if (
          left < p.left + p.w &&
          left + card.w > p.left &&
          top < p.top + p.h &&
          top + card.h > p.top
        ) {
          top = p.top + p.h + 6;
        }
      }
      if (top + card.h > rootH - 4) top = Math.max(4, rootH - card.h - 4);
      // 叠加用户拖动偏移（默认位锚定锚点，偏移即用户手动放置意图）
      if (card.off.dragged) {
        left += card.off.x;
        top += card.off.y;
      }
      // 拖动后仍整体限制在可视区内
      if (left + card.w > rootW - 4) left = Math.max(4, rootW - card.w - 4);
      if (left < 4) left = 4;
      if (top + card.h > rootH - 4) top = Math.max(4, rootH - card.h - 4);
      if (top < 4) top = 4;
      card.el.style.left = left + "px";
      card.el.style.top = top + "px";
      // 连线：锚点 → 卡片矩形边界（沿锚点到卡片中心方向求交，锚点在卡内则收到中心）
      const cx = left + card.w / 2;
      const cy = top + card.h / 2;
      const dx = cx - ax;
      const dy = cy - ay;
      const tx = dx !== 0 ? (card.w / 2) / Math.abs(dx) : Infinity;
      const ty = dy !== 0 ? (card.h / 2) / Math.abs(dy) : Infinity;
      const tEdge = Math.min(tx, ty);
      const ex = tEdge >= 1 ? cx : cx - dx * tEdge;
      const ey = tEdge >= 1 ? cy : cy - dy * tEdge;
      card.line.setAttribute("x1", ax);
      card.line.setAttribute("y1", ay);
      card.line.setAttribute("x2", ex);
      card.line.setAttribute("y2", ey);
      card.dot.setAttribute("cx", ax);
      card.dot.setAttribute("cy", ay);
      placed.push({ left: left, top: top, w: card.w, h: card.h });
    });
  }

  function destroyLabelLayer(manager, full) {
    const layer = manager._aiLabelLayer;
    if (!layer) return;
    try {
      if (layer.sub) {
        manager.chart.onVisibleRangeChanged().unsubscribe(null, layer.sub);
      }
    } catch (e) {
      /* 忽略反订阅失败 */
    }
    if (layer.iframe && layer.iframe.contentWindow && layer.onResize) {
      layer.iframe.contentWindow.removeEventListener("resize", layer.onResize);
    }
    if (layer.root && layer.root.parentNode) {
      layer.root.parentNode.removeChild(layer.root);
    }
    layer.cards = [];
    layer.root = null;
    layer.svg = null;
    layer.dragging = null;
    layer.api = null;
    layer.sub = null;
    manager._aiLabelLayer = null;
    if (full) {
      Object.values(manager.obj_charts || {}).forEach(function (container) {
        delete container.ai_pred_labels_dom;
      });
    }
  }

  // ---------- 边界线（价格水平参考线，文字并入标签卡分行显示） ----------

  function drawLevel(manager, container, predictionClass, level, color, alpha) {
    if (!level || !level.price) return;
    const firstBi =
      predictionClass.bis &&
      predictionClass.bis[0] &&
      predictionClass.bis[0].points
        ? predictionClass.bis[0]
        : null;
    const startTime =
      level.time || (firstBi && firstBi.points[0] ? firstBi.points[0].time : null);
    if (!startTime) return;
    const endTime =
      firstBi && firstBi.points[1]
        ? firstBi.points[1].time
        : startTime + 1;
    const line = {
      points: [
        { time: startTime, price: level.price },
        { time: Math.max(endTime, startTime + 1), price: level.price },
      ],
      linestyle: level.type === "invalid" ? "2" : "1",
    };
    const key = JSON.stringify({ classKey: predictionClass.key, level, color });
    container.ai_pred_levels.push({
      time: startTime,
      key,
      id: ChartUtils.createLineShape(manager.chart, line, {
        color: color,
        linewidth: 1,
        overrides: {
          transparency: level.type === "invalid" ? 35 : alpha,
          linestyle: parseInt(line.linestyle) || 1,
        },
      }),
    });
  }

  function draw(manager, completeClassification) {
    if (!manager || !manager.chart) return;
    const classes = classificationClasses(completeClassification);
    if (!classes.length) return;

    clear(manager);
    const container = ensureContainer(manager);
    renderPanel(manager, container, completeClassification, classes);
    classes.forEach(function (prediction, predictionIndex) {
      const alpha = Math.max(35, 90 - predictionIndex * 20);
      const color = classColor(prediction, predictionIndex);
      (prediction.bis || []).forEach(function (bi, biIndex) {
        if (!bi.points || bi.points.length !== 2) return;
        const key = JSON.stringify({ predictionIndex, biIndex, bi });
        const line = {
          points: bi.points,
          linestyle: bi.linestyle || "2",
        };
        // 笔/路径线用 TV shape 画；文字标签由 DOM 标签层分行显示（勿用 balloon：
        // TV balloon 不换行且长文本截断，多标签重叠）
        container.ai_pred_bis.push({
          time: bi.points[0].time,
          key,
          id: ChartUtils.createLineShape(manager.chart, line, {
            color: color,
            linewidth: 2,
            overrides: {
              transparency: alpha,
              linestyle: parseInt(line.linestyle) || 2,
            },
          }),
        });
      });
      (prediction.levels || []).forEach(function (level) {
        drawLevel(manager, container, prediction, level, color, alpha);
      });
    });
    renderLabels(manager, container, classes);
  }

  function clear(manager) {
    if (!manager) return;
    closeMenu();
    // DOM 标签层整体移除（含 iframe 内事件反订阅）
    destroyLabelLayer(manager, true);
    if (!manager.obj_charts) return;
    Object.values(manager.obj_charts).forEach(function (container) {
      removeItems(manager, container.ai_pred_bis || []);
      removeItems(manager, container.ai_pred_levels || []);
      container.ai_pred_bis = [];
      container.ai_pred_levels = [];
      if (container.ai_pred_panel) {
        container.ai_pred_panel.remove();
        container.ai_pred_panel = null;
      }
    });
  }

  function loadLatest(manager) {
    const info = symbolInfo(manager);
    $.get({
      url: "/ai/predict_records/" + info.market,
      dataType: "json",
      data: {
        code: info.code,
        frequency: info.frequency,
        page: 1,
        limit: 1,
      },
      success: function (res) {
        if (res.count <= 0 || res.data.length === 0) {
          layer.msg("暂无AI预测记录");
          return;
        }
        draw(manager, res.data[0].complete_classification);
        layer.msg("AI预测已显示");
      },
      error: function () {
        layer.msg("获取AI预测失败");
      },
    });
  }

  function predict(manager) {
    const info = symbolInfo(manager);
    var loadingHandle = window.BullLoading
      ? window.BullLoading.show("AI预测中")
      : null;
    var loadingIndex = loadingHandle
      ? null
      : layer.msg("AI预测中", { icon: 16, shade: 0.3, time: 0 });
    function closeLoading() {
      if (loadingHandle) window.BullLoading.hide(loadingHandle);
      else layer.close(loadingIndex);
    }
    $.post({
      url: "/ai/predict",
      dataType: "json",
      data: info,
      success: function (res) {
        // 后端已任务化：提交返回 task_id，轮询 /ai/task/<id> 取结果
        if (res.task_id) {
          Utils.pollAiTask(res.task_id, function (task) {
            closeLoading();
            var result = task.result;
            if (result && result.ok === true) {
              draw(manager, result.complete_classification);
              layer.msg("AI预测完成");
              return;
            }
            layer.msg((result && result.msg) || "AI预测失败");
          }, closeLoading);
          return;
        }
        closeLoading();
        if (res.ok === true) {
          draw(manager, res.complete_classification);
          layer.msg("AI预测完成");
          return;
        }
        layer.msg(res.msg || "AI预测失败");
      },
      error: function () {
        closeLoading();
        layer.msg("AI预测失败，查看控制台确认错误");
      },
    });
  }

  function deleteLatest(manager) {
    const info = symbolInfo(manager);
    $.get({
      url: "/ai/predict_records/" + info.market,
      dataType: "json",
      data: {
        code: info.code,
        frequency: info.frequency,
        page: 1,
        limit: 1,
      },
      success: function (res) {
        if (res.count <= 0 || res.data.length === 0) {
          layer.msg("暂无可删除AI预测记录");
          return;
        }
        $.post({
          url: "/ai/predict_del/" + info.market + "/" + res.data[0].id,
          dataType: "json",
          success: function (delRes) {
            if (delRes.ok === true) {
              clear(manager);
              layer.msg("AI预测已删除");
              return;
            }
            layer.msg("AI预测删除失败");
          },
        });
      },
      error: function () {
        layer.msg("获取AI预测记录失败");
      },
    });
  }

  return {
    predict,
    loadLatest,
    clear,
    deleteLatest,
    draw,
    toggleMenu,
  };
})();

window.AIPrediction = AIPrediction;
