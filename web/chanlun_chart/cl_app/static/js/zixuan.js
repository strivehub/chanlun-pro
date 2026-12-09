var ZiXuan = (function () {
  var zx_group = "我的关注";
  var zx_stock_count = 0;
  // 添加自选下拉菜单的数据缓存，避免下拉菜单渲染时数据尚未返回导致显示“暂无数据”
  var zixuan_opts_data = [];

  // ===================== 自选列表可配置数据列 =====================
  // key 与 /ticks 返回字段对齐（bkgn 为 /get_zixuan_stocks 返回的静态板块数据）
  // def:true 为默认显示列；其余列通过 "☰列" 按钮勾选后显示（localStorage 持久化）
  var tick_cols = [
    { key: "price", title: "现价", def: true, width: 60 },
    {
      key: "rate",
      title: "涨跌幅",
      def: true,
      width: 66,
      suffix: "%",
      signColor: true,
    },
    {
      key: "hsl",
      title: "换手率",
      def: true,
      width: 62,
      suffix: "%",
    },
    { key: "zf", title: "振幅", width: 56, suffix: "%" },
    { key: "open", title: "今开", width: 56 },
    { key: "high", title: "最高", width: 56 },
    { key: "low", title: "最低", width: 56 },
    { key: "volume", title: "成交量", width: 74, fmt: "volume" },
    { key: "amount", title: "成交额", width: 66, fmt: "amount" },
    { key: "zsz", title: "总市值", width: 64, suffix: "亿" },
    { key: "ltsz", title: "流通市值", width: 70, suffix: "亿" },
    { key: "bkgn", title: "所属板块", width: 150, static: true },
    {
      key: "memo",
      title: "备注",
      def: true,
      width: 180,
      static: true,
      editable: true,
    },
  ];
  var zx_cols_storage_key = "zx_tick_visible_cols";
  // 备注列一次性迁移标记：老用户的已保存列配置中没有 memo，
  // 只在首次升级后自动追加一次（之后由用户自主勾选/取消勾选，不再强制）
  var zx_memo_migrated_key = "zx_tick_memo_col_migrated";
  // 备注编辑器 document 捕获监听只绑定一次（render_zixuan_stocks 每次重渲染不重复绑定）
  var zixuanMemoEditorBound = false;

  // ===================== 分组颜色 =====================
  // 分组预设备选色板（与股票颜色体系一致）；空串 = 清除颜色
  var zx_group_colors = [
    "#ff5722", // 红
    "#ffb800", // 橙
    "#16baaa", // 绿
    "#1e9fff", // 蓝
    "#a233c6", // 紫
    "#778899", // 灰
  ];

  // 读取当前显示的列 key 列表（从未设置过则返回默认列）
  function get_visible_cols() {
    try {
      var saved = JSON.parse(localStorage.getItem(zx_cols_storage_key));
      if (saved && Array.isArray(saved) && saved.length > 0) {
        // 老配置无 memo 且未做过迁移：一次性把 memo 追加到末尾（新列默认显示）
        if (
          !saved.includes("memo") &&
          localStorage.getItem(zx_memo_migrated_key) !== "1"
        ) {
          saved.push("memo");
          localStorage.setItem(zx_cols_storage_key, JSON.stringify(saved));
          localStorage.setItem(zx_memo_migrated_key, "1");
        }
        // 过滤掉已下线的列 key，保持配置向后兼容
        var valid = saved.filter(function (k) {
          return tick_cols.some(function (c) {
            return c.key === k;
          });
        });
        if (valid.length > 0) return valid;
      }
    } catch (e) {}
    return tick_cols.filter((c) => c.def).map((c) => c.key);
  }

  // 数据列数值格式化（key 对应 /ticks 字段）
  function fmt_tick_value(col, v) {
    if (v === null || v === undefined || isNaN(v)) return "-";
    if (col.fmt === "volume") {
      // 成交量：手 → 万手
      return v >= 10000
        ? (v / 10000).toFixed(2) + "万手"
        : v + "手";
    }
    if (col.fmt === "amount") {
      // 成交额：元 → 亿 / 万
      return v >= 100000000
        ? (v / 100000000).toFixed(2) + "亿"
        : (v / 10000).toFixed(0) + "万";
    }
    return Number(v).toFixed(2) + (col.suffix || "");
  }

  var zx_measure_canvas = null;

  function measure_text_width(text, font) {
    if (!zx_measure_canvas) zx_measure_canvas = document.createElement("canvas");
    var ctx = zx_measure_canvas.getContext("2d");
    ctx.font = font;
    return ctx.measureText(text == null ? "" : String(text)).width;
  }

  function get_font(el, fallback) {
    if (!el) return fallback || "15px sans-serif";
    var font = window.getComputedStyle(el).font;
    return font && font !== "normal" ? font : fallback || "15px sans-serif";
  }

  // 列宽按内容自适应：表头 + 当前所有行取最大文本宽度（保持横向滚动）
  function adjust_zx_col_widths() {
    var view = document.querySelector(
      '.layui-table-view[lay-table-id="table_zixuan_list"]'
    );
    if (!view) return;
    // 隐藏状态守卫：右侧栏收起（display:none）期间渲染宽度为 0，
    // 此时测量/写入样式会把布局锁死为 0，展开后表格不可见（须重选分组才恢复）。
    // 隐藏期间跳过，保留上次可见时的正确样式。
    if (!view.getBoundingClientRect().width) return;

    var widths = {};
    var headerCells = view.querySelectorAll(
      ".layui-table-header th[data-field] > .layui-table-cell"
    );
    headerCells.forEach(function (cell) {
      var field = cell.parentElement.getAttribute("data-field");
      var w = measure_text_width(
        cell.parentElement.getAttribute("title") || cell.textContent,
        get_font(cell)
      );
      widths[field] = Math.max(widths[field] || 0, w);
    });

    var bodyCells = view.querySelectorAll(
      ".layui-table-main tbody td[data-field]"
    );
    bodyCells.forEach(function (td) {
      var field = td.getAttribute("data-field");
      var cell = td.querySelector(".layui-table-cell");
      if (!cell) return;
      var w;
      if (field === "code") {
        var nameEl = cell.querySelector(".zx-stock-name");
        var codeEl = cell.querySelector(".zx-stock-code");
        var nameW = measure_text_width(
          nameEl ? nameEl.textContent : "",
          get_font(nameEl, get_font(cell))
        );
        var codeW = measure_text_width(
          codeEl ? codeEl.textContent : "",
          get_font(codeEl, get_font(cell))
        );
        // 预留 hover 删除按钮的空间
        w = Math.max(nameW, codeW) + 18;
      } else {
        var textEl = cell.querySelector(".zx-tick-cell, span");
        w = measure_text_width(
          textEl ? textEl.textContent : cell.textContent,
          get_font(textEl, get_font(cell))
        );
      }
      widths[field] = Math.max(widths[field] || 0, w);
    });

    var rules = [];
    var codeWidth = 0;
    Object.keys(widths).forEach(function (field) {
      var th = view.querySelector(
        '.layui-table-header th[data-field="' + field + '"]'
      );
      var cell = th ? th.querySelector(".layui-table-cell") : null;
      if (!cell) return;
      var cls = null;
      for (var i = 0; i < cell.classList.length; i++) {
        if (cell.classList[i].indexOf("laytable-cell-") === 0) {
          cls = cell.classList[i];
          break;
        }
      }
      if (!cls) return;
      var width = Math.ceil(widths[field]) + 16;
      if (field === "code") codeWidth = width;
      if (field === "memo" && codeWidth) {
        // 备注列：内容宽度自适应，但上限不超过标的列宽
        // （两行预览已截断，点击整格弹大窗查看/编辑全部，无需整列展开）
        width = Math.min(width, codeWidth);
      }
      rules.push(
        ".zx-stocks-table ." + cls + "{width:" + width + "px !important;}"
      );
    });

    var style = document.getElementById("zx-stocks-col-width-style");
    if (!style) {
      style = document.createElement("style");
      style.id = "zx-stocks-col-width-style";
      document.head.appendChild(style);
    }
    var css = rules.join("\n");
    if (style.textContent !== css) style.textContent = css;

    var fixedLeft = view.querySelector(".layui-table-fixed-l");
    if (fixedLeft && codeWidth) fixedLeft.style.width = codeWidth + "px";
  }

  // 表格高度自适应：最多显示 10 行，超出后表体内部上下滚动；不足 10 行时收起空白
  function adjust_zx_table_height(count) {
    if (typeof count === "number") zx_stock_count = count;
    var view = document.querySelector(
      '.layui-table-view[lay-table-id="table_zixuan_list"]'
    );
    if (!view) return;
    // 隐藏状态守卫：同 adjust_zx_col_widths（隐藏期间行高/表头高均为 0）
    if (!view.getBoundingClientRect().width) return;

    var box = view.querySelector(".layui-table-box");
    var main = view.querySelector(".layui-table-body.layui-table-main");
    var fixed = view.querySelector(".layui-table-fixed-l");
    var fixedBody = fixed ? fixed.querySelector(".layui-table-body") : null;
    var header = view.querySelector(".layui-table-header");
    if (!box || !main) return;

    var row = main.querySelector("tbody tr");
    var isTablet = window.matchMedia("(max-width: 1199px)").matches;
    var rowH = row
      ? Math.round(row.getBoundingClientRect().height)
      : isTablet
        ? 45
        : 41;
    var scrollbarH = Math.max(0, main.offsetHeight - main.clientHeight);
    var headerH = header
      ? Math.round(header.getBoundingClientRect().height)
      : 31;
    var rows = Math.min(Math.max(zx_stock_count, 1), 10);
    var bodyH = rows * rowH + scrollbarH;

    var rules = [
      '.layui-table-view[lay-table-id="table_zixuan_list"] .layui-table-box{height:' +
        (headerH + bodyH) +
        "px !important;}",
      '.layui-table-view[lay-table-id="table_zixuan_list"] .layui-table-body.layui-table-main{height:' +
        bodyH +
        "px !important;}",
    ];
    if (fixed) {
      rules.push(
        '.layui-table-view[lay-table-id="table_zixuan_list"] .layui-table-fixed-l{height:' +
          (headerH + bodyH - scrollbarH) +
          "px !important;}"
      );
    }
    if (fixedBody) {
      rules.push(
        '.layui-table-view[lay-table-id="table_zixuan_list"] .layui-table-fixed-l .layui-table-body{height:' +
          (bodyH - scrollbarH) +
          "px !important;}"
      );
    }
    var style = document.getElementById("zx-stocks-height-style");
    if (!style) {
      style = document.createElement("style");
      style.id = "zx-stocks-height-style";
      document.head.appendChild(style);
    }
    var css = rules.join("\n");
    if (style.textContent !== css) style.textContent = css;
  }

  return {
    // 展开右侧栏后重调自选表格布局（守卫保证隐藏态下调用为无害 no-op）
    refresh_zx_layout: function () {
      adjust_zx_col_widths();
      adjust_zx_table_height();
    },
    render_zixuan_opts: function () {
      $.ajax({
        type: "GET",
        url:
          "/get_stock_zixuan/" +
          Utils.get_market() +
          "/" +
          Utils.get_code().replace("/", "__"),
        dataType: "json",
        success: function (res) {
          let data = [];
          layui.each(res, function (i, e) {
            if (e["exists"] === 0) {
              templet =
                '<span><input type="checkbox" /> ' + e["zx_name"] + "</span>";
            } else {
              templet =
                '<span><input type="checkbox" checked /> ' +
                e["zx_name"] +
                "</span>";
            }
            data.push({
              title: e["zx_name"],
              id: i,
              templet: templet,
              exists: e["exists"],
              code: e["code"],
            });
          });
          // 再重新请求一遍自选列表，刷新
          zixuan_opts_data = data;
          $("#zixuan_groups").change();
          layui.dropdown.reloadData("add_zixuan", {
            data: data,
          });
        },
      });
    },
    stocks_update_rate: function () {
      // 更新自选列表所有 /ticks 驱动的数据列（现价/涨跌幅/换手率等可见列）
      let codes = [];
      $(".zx-tick-cell").each(function () {
        let c = $(this).data("code");
        if (!codes.includes(c)) codes.push(c);
      });
      if (codes.length === 0) {
        console.log("没有自选股票");
        return true;
      }
      $.ajax({
        type: "POST",
        url: "/ticks",
        data: { market: Utils.get_market(), codes: JSON.stringify(codes) },
        dataType: "json",
        success: function (ticks) {
          for (let i = 0; i < ticks["ticks"].length; i++) {
            let tick = ticks["ticks"][i];
            // 涨跌着色：红涨绿跌，平盘灰色
            let sign_color =
              tick["rate"] > 0
                ? "#ff5722"
                : tick["rate"] < 0
                ? "#16baaa"
                : "#999999";
            $('.zx-tick-cell[data-code="' + tick["code"] + '"]').each(
              function () {
                let $cell = $(this);
                let col = tick_cols.filter(function (c) {
                  return c.key === $cell.data("field");
                })[0];
                if (!col) return;
                $cell.text(fmt_tick_value(col, tick[col.key]));
                // 涨跌幅列平盘显示灰色；涨/跌时现价等列跟随同色（保持原有效果）
                let cell_color =
                  col.key === "rate" || tick["rate"] > 0 || tick["rate"] < 0
                    ? sign_color
                    : "";
                if (cell_color) $cell.css("color", cell_color);
                else $cell.css("color", "");
              }
            );
          }
          adjust_zx_col_widths();
          let now_trading = ticks["now_trading"];
          if (now_trading !== true) {
            // 非交易时段：停止轮询省请求；页面开着到开盘时间会在下次
            // render（切分组/增删自选）触发本函数时按 now_trading 恢复
            if (window.interval_update_rates) {
              console.log("非交易时段，停止更新自选列表行情");
              clearInterval(window.interval_update_rates);
              window.interval_update_rates = null;
            }
          } else if (!window.interval_update_rates) {
            // 交易日开盘后自动恢复 10 秒轮询（修复：清掉后不重启）
            window.interval_update_rates = setInterval(
              ZiXuan.stocks_update_rate,
              10000
            );
          }
        },
      });
    },
    render_zixuan_stocks: function () {
      // 自选列表渲染与操作
      layui.use(["table", "dropdown", "util", "layer"], function () {
        var laytpl = layui.laytpl;
        let table = layui.table;
        let dropdown = layui.dropdown;
        var layer = layui.layer;
        // 行 hover 显示的"✕"删除入口（右键菜单的显性化补充，委托绑定避免表格重渲染失效）
        $(document)
          .off("click", ".zx-row-del")
          .on("click", ".zx-row-del", function () {
            var $btn = $(this);
            var code = $btn.data("code");
            var sname = $btn.data("name") || code;
            layer.confirm(
              '将 "' + sname + '" 从当前分组移除吗？其备注将一并删除。',
              { icon: 3, title: "移除自选" },
              function (index) {
                layer.close(index);
                $.ajax({
                  type: "POST",
                  url: "/set_stock_zixuan",
                  data: {
                    opt: "DEL",
                    market: Utils.get_market(),
                    group_name: ZiXuan.zx_group,
                    code: code,
                    color: "",
                    direction: "",
                  },
                  dataType: "json",
                  success: function (res) {
                    if (res["ok"]) {
                      layer.msg("已移除");
                      ZiXuan.render_zixuan_stocks();
                      ZiXuan.stocks_update_rate();
                    } else {
                      layer.msg("移除失败");
                    }
                  },
                });
              }
            );
          });
        // 备注列：点击整格弹出大窗编辑。
        // 必须用"捕获阶段"native 监听 + stopPropagation 拦截：
        // layui table.on("row") 在表格容器层监听（冒泡先于 document），
        // document 冒泡层的 stopPropagation 拦不住，会导致点备注格时 K 线也跟着切换。
        // 捕获阶段 document 最先收到事件，可彻底阻断后续所有点击处理。
        if (!zixuanMemoEditorBound) {
          zixuanMemoEditorBound = true;
          document.addEventListener(
            "click",
            function (e) {
              var cell = e.target && e.target.closest(".zx-memo-cell");
              if (!cell) return;
              e.stopPropagation();
              e.preventDefault();
              var $cell = $(cell);
              var code = $cell.data("code");
              var sname = $cell.data("name") || code;
              var memo = String($cell.data("memo") || "");
              var memoCreated = String($cell.attr("data-memo-created") || "");
              var memoUpdated = String($cell.attr("data-memo-updated") || "");
              // 快捷模板（骨架文本，纯可选：插入光标处、不覆盖已有内容）
              var _now = new Date();
              var _today =
                _now.getFullYear() +
                "-" +
                String(_now.getMonth() + 1).padStart(2, "0") +
                "-" +
                String(_now.getDate()).padStart(2, "0");
              var memoTemplates = {
                plan: "买入逻辑：\n仓位：\n止损：（价位/条件）\n目标：\n盈亏比：\n失效条件：",
                watch: "关注原因：\n触发买入：\n触发放弃：",
                levels: "支撑：\n压力：\n备注：",
                log: "—— " + _today + " ——\n操作：\n理由：",
              };
              // 响应式尺寸：桌面 840x630（原 560x420 放大 50%），
              // 小屏（手机/平板）按视口百分比自适应
              var areaW = Math.min(Math.round(window.innerWidth * 0.92), 840);
              var areaH = Math.min(Math.round(window.innerHeight * 0.88), 630);
              // AI 分析：周期勾选行（用户勾选、最多 3 项，默认 d），
              // 选项来自当前市场支持周期（index.html 注入的全局 market_frequencys）
              var freqOptions =
                (typeof market_frequencys !== "undefined" &&
                  market_frequencys[Utils.get_market()]) ||
                ["d"];
              var freqBoxes = freqOptions
                .map(function (f) {
                  var checked =
                    f === "d" ||
                    (freqOptions.indexOf("d") < 0 && freqOptions[0] === f);
                  return (
                    '<label class="zx-memo-freq"><input type="checkbox" class="zx-memo-freq-ck" value="' +
                    f +
                    '"' +
                    (checked ? " checked" : "") +
                    "> " +
                    f +
                    "</label>"
                  );
                })
                .join(" ");
              // 备注AI分析结果/历史的展示辅助
              function stripMdCodeBlock(md) {
                var s = String(md || "");
                var start = s.match(/^```(?:markdown)?\s*/i);
                var end = s.match(/\s*```\s*$/);
                if (start && end) {
                  return s.slice(start[0].length, s.length - end[0].length);
                }
                return s;
              }
              function renderMemoVerifyTag(r) {
                var m = { hit: ["命中", "#5FB878"], invalid: ["失效", "#FF5722"], undecided: ["未决", "#999"] };
                if (r.verified !== "done" || !r.verify_result) {
                  return '<span class="zx-memo-vtag" style="color:#999">待对账</span>';
                }
                var t = m[r.verify_result] || [r.verify_result, "#999"];
                return (
                  '<span class="zx-memo-vtag" style="color:' +
                  t[1] +
                  '">' +
                  t[0] +
                  "</span>"
                );
              }
              // 历史分析弹窗（自增强入口：用户查阅自己分析历史与实际差距）
              function openMemoAiHistory() {
                var loadIdx = layer.load(2);
                $.ajax({
                  type: "GET",
                  url: "/ai/memo_history",
                  data: {
                    market: Utils.get_market(),
                    code: code,
                    group_name: ZiXuan.zx_group,
                  },
                  dataType: "json",
                  success: function (res) {
                    layer.close(loadIdx);
                    if (!res["ok"]) {
                      layer.msg("历史记录获取失败");
                      return;
                    }
                    var rows = res["data"] || [];
                    var html =
                      '<div class="zx-memo-history">';
                    if (rows.length === 0) {
                      html += '<div style="padding:20px;text-align:center;color:#999;">暂无历史分析记录</div>';
                    }
                    for (var i = 0; i < rows.length; i++) {
                      var r = rows[i];
                      html +=
                        '<details class="zx-memo-history-item"' +
                        (i === 0 ? " open" : "") +
                        "><summary>" +
                        "<b>" +
                        r["dt"] +
                        "</b> ｜ 周期 " +
                        (r["frequencys"] || "-") +
                        " ｜ 决策 <b>" +
                        (r["decision"] || "-") +
                        "</b> ｜ " +
                        renderMemoVerifyTag(r) +
                        "</summary><div class='zx-memo-history-msg'>" +
                        marked.parse(stripMdCodeBlock(r["msg"])) +
                        "</div></details>";
                    }
                    html += "</div>";
                    layer.open({
                      type: 1,
                      title: "历史AI分析 - " + sname + " (" + code + ")",
                      area: [areaW + "px", areaH + "px"],
                      content: html,
                    });
                  },
                  error: function () {
                    layer.close(loadIdx);
                    layer.msg("历史记录获取失败");
                  },
                });
              }
              // AI 分析结果弹窗（Markdown 渲染，底部历史分析/关闭）
              function openMemoAiResult(msgMd) {
                var rw = Math.min(Math.round(window.innerWidth * 0.86), 720);
                var rh = Math.min(Math.round(window.innerHeight * 0.8), 560);
                layer.open({
                  type: 1,
                  title: "AI分析建议 - " + sname + " (" + code + ")",
                  area: [rw + "px", rh + "px"],
                  content:
                    '<div style="display:flex;flex-direction:column;height:100%;box-sizing:border-box;">' +
                    '<div class="zx-memo-ai-result" style="flex:1;overflow-y:auto;padding:14px;">' +
                    marked.parse(stripMdCodeBlock(msgMd)) +
                    "</div>" +
                    '<div style="padding:10px 14px;text-align:right;">' +
                    ' <button type="button" class="layui-btn layui-btn-primary zx-memo-ai-history">历史分析</button>' +
                    ' <button type="button" class="layui-btn zx-memo-ai-close">关闭</button>' +
                    "</div></div>",
                  success: function (layero) {
                    layero.find(".zx-memo-ai-history").click(function () {
                      openMemoAiHistory();
                    });
                    layero.find(".zx-memo-ai-close").click(function () {
                      layer.closeAll("page");
                    });
                  },
                });
              }
              // "全部"聚合视图：备注只读（可查看内容与历史分析，不可编辑/AI分析/保存）
              if (ZiXuan.zx_group === "全部") {
                var readonlyMemo = String(memo || "")
                  .replace(/&/g, "&amp;")
                  .replace(/</g, "&lt;")
                  .replace(/>/g, "&gt;");
                layer.open({
                  type: 1,
                  title: "备注（只读） - " + sname + " (" + code + ")",
                  area: [areaW + "px", areaH + "px"],
                  content:
                    '<div style="display:flex;flex-direction:column;height:100%;box-sizing:border-box;padding:14px;">' +
                    '<div class="layui-font-12 layui-font-gray" style="margin-bottom:8px;">"全部"为聚合视图，备注只读；编辑备注或发起 AI 分析请到具体分组。</div>' +
                    '<pre style="flex:1;overflow:auto;margin:0;padding:10px;border:1px solid #d2d2d2;border-radius:4px;font-size:13px;line-height:1.6;white-space:pre-wrap;word-break:break-word;">' +
                    (readonlyMemo ||
                      '<span style="color:#999;">（暂无备注）</span>') +
                    "</pre>" +
                    '<div style="padding-top:10px;text-align:right;">' +
                    ' <button type="button" class="layui-btn layui-btn-primary zx-memo-ro-history">历史分析</button>' +
                    ' <button type="button" class="layui-btn zx-memo-ro-close">关闭</button>' +
                    "</div></div>",
                  success: function (layero) {
                    layero.find(".zx-memo-ro-history").click(function () {
                      openMemoAiHistory();
                    });
                    layero.find(".zx-memo-ro-close").click(function () {
                      layer.closeAll("page");
                    });
                  },
                });
                return;
              }
              layer.open({
                type: 1,
                title: "编辑备注 - " + sname + " (" + code + ")",
                area: [areaW + "px", areaH + "px"],
                content:
                  '<div style="padding:14px;display:flex;flex-direction:column;height:100%;box-sizing:border-box;">' +
                  '<div class="zx-memo-tplbar">' +
                  '<span class="zx-memo-tpl-label">快捷模板：</span>' +
                  ' <button type="button" class="layui-btn layui-btn-sm layui-btn-primary zx-memo-tpl" data-tpl="plan">交易计划</button>' +
                  ' <button type="button" class="layui-btn layui-btn-sm layui-btn-primary zx-memo-tpl" data-tpl="watch">观察触发</button>' +
                  ' <button type="button" class="layui-btn layui-btn-sm layui-btn-primary zx-memo-tpl" data-tpl="levels">关键位</button>' +
                  ' <button type="button" class="layui-btn layui-btn-sm layui-btn-primary zx-memo-tpl" data-tpl="log">操作记录</button>' +
                  '<span class="zx-memo-ts">' +
                  (memoCreated ? "创建：" + memoCreated : "") +
                  (memoCreated && memoUpdated ? " ｜ " : "") +
                  (memoUpdated ? "更新：" + memoUpdated : "") +
                  "</span></div>" +
                  '<div class="zx-memo-aibar">' +
                  '<span class="zx-memo-tpl-label">AI分析周期（最多3项）：</span>' +
                  freqBoxes +
                  ' <button type="button" class="layui-btn layui-btn-sm layui-btn-warm zx-memo-ai">AI分析</button>' +
                  ' <button type="button" class="layui-btn layui-btn-sm layui-btn-primary zx-memo-ai-history-btn">历史分析</button>' +
                  "</div>" +
                  '<textarea class="zx-memo-editor" style="flex:1;resize:none;padding:10px;border:1px solid #d2d2d2;border-radius:4px;font-size:13px;line-height:1.6;" ' +
                  'placeholder="记录自己的信息，如：买入理由/观察点/止损位…">' +
                  memo
                    .replace(/&/g, "&amp;")
                    .replace(/</g, "&lt;")
                    .replace(/>/g, "&gt;") +
                  "</textarea>" +
                  '<div style="padding-top:10px;text-align:right;">' +
                  ' <button type="button" class="layui-btn layui-btn-primary zx-memo-cancel">取消</button>' +
                  ' <button type="button" class="layui-btn zx-memo-save">保存</button>' +
                  "</div></div>",
                success: function (layero) {
                  var $editor = layero.find(".zx-memo-editor");
                  // AI分析周期勾选限制：最多 3 项，超选回退本次勾选
                  layero.find(".zx-memo-freq-ck").change(function () {
                    if (
                      this.checked &&
                      layero.find(".zx-memo-freq-ck:checked").length > 3
                    ) {
                      this.checked = false;
                      layer.msg("最多可选 3 个分析周期");
                    }
                  });
                  layero.find(".zx-memo-ai-history-btn").click(function () {
                    openMemoAiHistory();
                  });
                  // AI分析：周期勾选 + textarea 实时值（无需先保存）→ 任务化轮询
                  layero.find(".zx-memo-ai").click(function () {
                    var freqs = [];
                    layero.find(".zx-memo-freq-ck:checked").each(function () {
                      freqs.push(this.value);
                    });
                    if (freqs.length === 0) {
                      layer.msg("请至少勾选一个分析周期");
                      return;
                    }
                    var $aiBtn = layero.find(".zx-memo-ai");
                    $aiBtn
                      .addClass("layui-btn-disabled")
                      .attr("disabled", true)
                      .html("分析中...");
                    $.ajax({
                      type: "POST",
                      url: "/ai/memo_analyse",
                      data: {
                        market: Utils.get_market(),
                        group_name: ZiXuan.zx_group,
                        code: code,
                        memo: $editor.val(),
                        frequencys: freqs.join(","),
                      },
                      dataType: "json",
                      success: function (res) {
                        if (res.task_id) {
                          Utils.pollAiTask(
                            res.task_id,
                            function (task) {
                              var result = task.result || {};
                              if (result["ok"] === true) {
                                openMemoAiResult(result["msg"] || "");
                              } else {
                                layer.msg(result["msg"] || "AI分析失败");
                              }
                              $aiBtn
                                .removeClass("layui-btn-disabled")
                                .attr("disabled", false)
                                .html("AI分析");
                            },
                            function () {
                              $aiBtn
                                .removeClass("layui-btn-disabled")
                                .attr("disabled", false)
                                .html("AI分析");
                              layer.msg("AI分析任务丢失");
                            }
                          );
                          return;
                        }
                        $aiBtn
                          .removeClass("layui-btn-disabled")
                          .attr("disabled", false)
                          .html("AI分析");
                        layer.msg(res["msg"] || "AI分析失败");
                      },
                      error: function () {
                        $aiBtn
                          .removeClass("layui-btn-disabled")
                          .attr("disabled", false)
                          .html("AI分析");
                        layer.msg("AI分析失败，查看控制台，查找错误问题");
                      },
                    });
                  });
                  layero.find(".zx-memo-tpl").click(function () {
                    var text = memoTemplates[$(this).data("tpl")] || "";
                    if (!text) return;
                    var ta = $editor.get(0);
                    var s = ta.selectionStart;
                    var ePos = ta.selectionEnd;
                    var before = ta.value.slice(0, s);
                    var after = ta.value.slice(ePos);
                    // 自动补换行分隔，不覆盖已有内容；光标停到插入文本末尾
                    if (before && !before.endsWith("\n")) before += "\n";
                    if (after && !after.startsWith("\n")) after = "\n" + after;
                    ta.value = before + text + after;
                    var pos = (before + text).length;
                    ta.focus();
                    ta.setSelectionRange(pos, pos);
                  });
                  layero.find(".zx-memo-cancel").click(function () {
                    layer.closeAll("page");
                  });
                  layero.find(".zx-memo-save").click(function () {
                    var value = layero
                      .find(".zx-memo-editor")
                      .val()
                      .trim();
                    // 保存中状态：整页置灰转圈，成功才关闭；10s 超时恢复可重试
                    var $btns = layero.find(
                      ".zx-memo-save,.zx-memo-cancel,.zx-memo-ai,.zx-memo-tpl,.zx-memo-ai-history-btn"
                    );
                    $btns
                      .addClass("layui-btn-disabled")
                      .attr("disabled", true);
                    var $mask = $(
                      '<div style="position:absolute;inset:0;background:rgba(255,255,255,0.65);' +
                        'display:flex;align-items:center;justify-content:center;flex-direction:column;' +
                        'z-index:99;text-align:center;">' +
                        '<i class="layui-icon layui-icon-loading layui-anim layui-anim-rotate layui-anim-loop" ' +
                        'style="font-size:34px;color:#1E9FFF;"></i>' +
                        '<div style="margin-top:8px;color:#1E9FFF;">保存中...</div></div>'
                    );
                    layero.css("position", "relative").append($mask);
                    var done = false;
                    var timer = null;
                    // 结束保存中状态（失败/超时），恢复编辑器可再次保存
                    var restore = function (msg, isTimeout) {
                      if (done) return;
                      done = true;
                      if (timer) clearTimeout(timer);
                      $mask.remove();
                      $btns
                        .removeClass("layui-btn-disabled")
                        .removeAttr("disabled");
                      layer.msg(
                        msg ||
                          (isTimeout
                            ? "保存超时（10s），请重试"
                            : "保存失败，请重试")
                      );
                    };
                    var xhr = $.ajax({
                      type: "POST",
                      url: "/set_stock_zixuan",
                      data: {
                        opt: "MEMO",
                        market: Utils.get_market(),
                        group_name: ZiXuan.zx_group,
                        code: code,
                        memo: value,
                        color: "",
                        direction: "",
                      },
                      dataType: "json",
                      timeout: 10000, // 10s 上限：失败/超时回到待保存页面
                      success: function (res) {
                        if (done) return; // 已按超时提示失败，忽略迟到响应
                        if (res["ok"]) {
                          done = true;
                          if (timer) clearTimeout(timer);
                          layer.closeAll("page");
                          layer.msg(value ? "备注已保存" : "备注已清空");
                          ZiXuan.render_zixuan_stocks();
                          ZiXuan.stocks_update_rate();
                        } else {
                          restore("保存失败，请重试");
                        }
                      },
                      error: function (jqXhr, textStatus) {
                        if (textStatus === "timeout") {
                          restore(null, true);
                        } else {
                          restore("保存失败，请重试");
                        }
                      },
                    });
                    // 双保险：jQuery timeout 生效前页面已提示超时并释放
                    timer = setTimeout(function () {
                      if (!done) {
                        try {
                          xhr.abort();
                        } catch (e) {
                          /* noop */
                        }
                        restore(null, true);
                      }
                    }, 10000);
                  });
                },
              });
            },
            true
          );
        }
        // 虚拟分组"全部"：聚合视图，不可增删/排序/着色，仅可查看与打开资讯
        var isAll = ZiXuan.zx_group === "全部";
        var code_show_tpl = laytpl(
          "<div style='color:{{= d.color }}' class='layui-font-14 zx-stock-name' title='{{= d.name }}'>{{= d.name }}</div>" +
            "<div class='layui-font-12 layui-font-gray zx-stock-code' title='{{= d.code }}'>{{= d.code }}</div>"
        );
        // 动态构建数据列：标的列 fixed 左侧冻结，勾选的数据列按序追加，
        // 列总宽超出容器自动横向滚动（可左右拖动查看）
        var visible_keys = get_visible_cols();
        var cols = [
          {
            field: "code",
            title: "标的",
            sort: false,
            fixed: "left",
            width: 160,
            align: "center",
            templet: function (d) {
              return (
                code_show_tpl.render({
                  color: d.color,
                  name: d.name,
                  code: d.code,
                }) +
                (isAll
                  ? ""
                  : '<span class="zx-row-del" data-code="' +
                    d.code +
                    '" data-name="' +
                    d.name +
                    '" title="从当前分组移除">✕</span>')
              );
            },
          },
        ];
        layui.each(tick_cols, function (i, col) {
          if (!visible_keys.includes(col.key)) return;
          cols.push({
            field: col.key,
            title: col.title,
            sort: false,
            width: col.width,
            templet: function (d) {
              if (col.key === "memo" && col.editable) {
                // 备注列：静态数据 + 点击整格弹出大窗编辑；
                // 列格预览最多两行（-webkit-line-clamp），保证止损/触发价等关键字段可见
                // "全部"聚合视图下备注只读（点击仅查看，不可编辑/分析）
                var memo = d.memo || "";
                var escaped = String(memo)
                  .replace(/&/g, "&amp;")
                  .replace(/</g, "&lt;")
                  .replace(/>/g, "&gt;")
                  .replace(/"/g, "&quot;");
                var view = escaped
                  ? '<span class="zx-memo-view">' + escaped + "</span>"
                  : isAll
                    ? '<span class="layui-font-12 layui-font-gray">-</span>'
                    : '<span class="layui-font-12 layui-font-gray">＋备注</span>';
                return (
                  '<span class="zx-memo-cell" data-code="' +
                  d.code +
                  '" data-name="' +
                  (d.name || d.code) +
                  '" data-memo="' +
                  escaped +
                  '" data-memo-created="' +
                  (d.memo_created || "") +
                  '" data-memo-updated="' +
                  (d.memo_updated || "") +
                  '" title="' +
                  (isAll ? "点击查看备注（全部视图只读）" : "点击编辑备注") +
                  '">' +
                  view +
                  "</span>"
                );
              }
              if (col.static) {
                // 板块列：静态数据（/get_zixuan_stocks 返回），hover 显示全称
                var bk = d.bkgn || [];
                if (bk.length === 0) return "-";
                return (
                  '<span class="layui-font-12" title="' +
                  bk.join(" / ") +
                  '">' +
                  bk.slice(0, 2).join(" / ") +
                  (bk.length > 2 ? " …" : "") +
                  "</span>"
                );
              }
              // 行情列：先渲染占位 span，/ticks 返回后由 stocks_update_rate 填充
              return (
                '<span class="zx-tick-cell" data-code="' +
                d.code +
                '" data-field="' +
                col.key +
                '">-</span>'
              );
            },
          });
        });
        // 创建自选列表渲染实例
        // 表格固定高度（约 10 行 + 表头），超出部分表体内部滚动：
        // 横向滚动条贴在显示框底部，无需滚动到底才能左右拖动列
        table.render({
          elem: "#table_zixuan_list",
          height: 560,
          defaultContextmenu: false,
          url:
            "/get_zixuan_stocks/" + Utils.get_market() + "/" + ZiXuan.zx_group,
          page: false,
          className: "layui-font-12 zx-stocks-table",
          size: "sm",
          loading: true,
          // 空分组给出引导文案（layui 默认"暂无数据"语义歧义：像加载失败）
          text: {
            none: '该分组暂无自选股<br><span class="layui-font-12 layui-font-gray">搜索代码后点击右侧 ＋ 添加</span>',
          },
          cols: [cols],
          done: function (res) {
            var count = res && res.count ? res.count : 0;
            adjust_zx_col_widths();
            adjust_zx_table_height(count);
            setTimeout(function () {
              adjust_zx_table_height(count);
            }, 0);
            ZiXuan.stocks_update_rate();
          },
        });
        $(window)
          .off("resize.zx_table_height")
          .on("resize.zx_table_height", function () {
            setTimeout(function () {
              adjust_zx_table_height(zx_stock_count);
            }, 0);
          });
        // 行单击事件( 双击事件为: rowDouble )
        table.on("row(table_zixuan_list)", function (obj) {
          const data = obj.data; // 获取当前行数据
          const code = data.code;
          change_chart_ticker(Utils.get_market(), code);
          $("#ai_code").val(code);
          table.setRowChecked("table_zixuan_list", {
            index: "all", // 所有行
            checked: false,
          });
          table.setRowChecked("table_zixuan_list", {
            index: obj.index, // 选中行的下标。 0 表示第一行
          });
        });
        // 右键菜单
        table.on("rowContextmenu(table_zixuan_list)", function (obj) {
          let data = obj.data; // 获取当前行数据
          // 右键操作（"全部"为虚拟聚合分组：不提供 删除/置顶/置底/色彩 操作）
          let menu_data = isAll
            ? []
            : [
                { title: "删除", id: "del" },
                { title: "置顶", id: "sort_1", direction: "top" },
                { title: "置底", id: "sort_2", direction: "bottom" },
                {
                  title: "色彩",
                  id: "color_1",
                  color: "#ff5722",
                  templet: function () {
                    return '<div class="layui-bg-red">红色</div>';
                  },
                },
                {
                  title: "色彩",
                  id: "color_2",
                  color: "#ffb800",
                  templet: function () {
                    return '<div class="layui-bg-orange">橙色</div>';
                  },
                },
                {
                  title: "色彩",
                  id: "color_3",
                  color: "#16baaa",
                  templet: function () {
                    return '<div class="layui-bg-green">绿色</div>';
                  },
                },
                {
                  title: "色彩",
                  id: "color_4",
                  color: "#1e9fff",
                  templet: function () {
                    return '<div class="layui-bg-blue">蓝色</div>';
                  },
                },
                {
                  title: "色彩",
                  id: "color_5",
                  color: "#a233c6",
                  templet: function () {
                    return '<div class="layui-bg-purple">紫色</div>';
                  },
                },
                {
                  title: "色彩",
                  id: "color_6",
                  color: "#778899",
                  templet: function () {
                    return '<div class="layui-bg-gray">灰色</div>';
                  },
                },
                {
                  title: "色彩",
                  id: "color_7",
                  color: "",
                  templet: function () {
                    return '<div class="layui-bg-gray">清除颜色</div>';
                  },
                },
              ];
          if (Utils.get_market() === "a") {
            menu_data.splice(3, 0, { title: "操盘必读", id: "dfcf" });
            menu_data.splice(4, 0, { title: "相关资讯", id: "news" });
            menu_data.splice(5, 0, { title: "股吧", id: "guba" });
            menu_data.splice(
              6,
              0,
              { title: "同花顺财务体检", id: "ths_financial" },
              { title: "同花顺异动解读", id: "ths_anomaly" },
              { title: "同花顺龙虎榜", id: "ths_institution" },
              { title: "同花顺热榜走势", id: "ths_hot_rank" },
            );
          }
          dropdown.render({
            trigger: "contextmenu",
            show: true,
            className: "ths-context-menu",
            data: menu_data,
            click: function (menuData, othis) {
              if (menuData["id"] === "del") {
                $.ajax({
                  type: "POST",
                  url: "/set_stock_zixuan",
                  data: {
                    opt: "DEL",
                    market: Utils.get_market(),
                    group_name: ZiXuan.zx_group,
                    code: data.code,
                    color: "",
                    direction: "",
                  },
                  dataType: "json",
                  success: function (res) {
                    if (res["ok"]) {
                      layer.msg("删除成功");
                      obj.del();
                    } else {
                      layer.msg("删除失败");
                    }
                  },
                });
              } else if (menuData["title"] === "色彩") {
                $.ajax({
                  type: "POST",
                  url: "/set_stock_zixuan",
                  data: {
                    opt: "COLOR",
                    market: Utils.get_market(),
                    group_name: ZiXuan.zx_group,
                    code: data.code,
                    color: menuData["color"],
                    direction: "",
                  },
                  dataType: "json",
                  success: function (res) {
                    obj.update(
                      {
                        color: menuData["color"],
                      },
                      true
                    );
                    ZiXuan.stocks_update_rate();
                  },
                });
              } else if (
                menuData["id"] === "sort_1" ||
                menuData["id"] === "sort_2"
              ) {
                $.ajax({
                  type: "POST",
                  url: "/set_stock_zixuan",
                  data: {
                    opt: "SORT",
                    market: Utils.get_market(),
                    group_name: ZiXuan.zx_group,
                    code: data.code,
                    color: "",
                    direction: menuData["direction"],
                  },
                  dataType: "json",
                  success: function (res) {
                    // 再重新请求一遍自选列表，刷新
                    ZiXuan.render_zixuan_stocks();
                    ZiXuan.stocks_update_rate();
                  },
                });
              } else if (menuData["id"] === "dfcf") {
                window.open(
                  "https://emweb.securities.eastmoney.com/pc_hsf10/pages/index.html?type=web&code=" +
                    data.code.replace(".", "")
                );
              } else if (menuData["id"] === "news") {
                window.open(
                  "https://so.eastmoney.com/news/s?keyword=(" +
                    data.code.split(".")[1] +
                    ")(" +
                    data.name +
                    ")"
                );
              } else if (menuData["id"] === "guba") {
                window.open(
                  "https://guba.eastmoney.com/list," +
                    data.code.split(".")[1] +
                    ".html"
                );
              } else if (menuData["id"] === "ths_financial") {
                if (window.ThsSpecial) {
                  ThsSpecial.open_financial_health(data.code, data.name);
                }
              } else if (menuData["id"] === "ths_anomaly") {
                if (window.ThsSpecial) {
                  ThsSpecial.open_stock_anomaly(data.code, data.name);
                }
              } else if (menuData["id"] === "ths_institution") {
                if (window.ThsSpecial) {
                  ThsSpecial.open_institution(data.code, data.name);
                }
              } else if (menuData["id"] === "ths_hot_rank") {
                if (window.ThsSpecial) {
                  ThsSpecial.open_hot_rank(data.code, data.name);
                }
              }
            },
          });
        });
      });
    },
    init_zixuan_opts: function () {
      // 自选操作下拉菜单
      layui.use(function () {
        var layer = layui.layer;
        var dropdown = layui.dropdown;
        var form = layui.form;

        // 获取自选组（首次进入页面：加载后默认选中第一组）
        ZiXuan.refresh_groups(true);

        dropdown.render({
          elem: "#add_zixuan",
          data: zixuan_opts_data,
          click: function (data, othis) {
            let opt = data["exists"] === 1 ? "DEL" : "ADD";
            let checkbox = othis.find("input[type=checkbox]");
            // 请求失败时还原复选框的勾选状态
            let revert_checkbox = function () {
              checkbox.prop("checked", data["exists"] === 1);
            };
            $.ajax({
              type: "POST",
              url: "/set_stock_zixuan",
              data: {
                opt: opt,
                market: Utils.get_market(),
                group_name: data["title"],
                code: data["code"],
                color: "",
                direction: "",
              },
              dataType: "json",
              success: function (res) {
                if (!res["ok"]) {
                  revert_checkbox();
                  layer.msg(opt === "ADD" ? "添加自选失败" : "移除自选失败");
                  return;
                }
                data["exists"] = opt === "ADD" ? 1 : 0;
                checkbox.prop("checked", data["exists"] === 1);
                if (data["title"] === ZiXuan.zx_group) {
                  ZiXuan.render_zixuan_opts();
                  ZiXuan.render_zixuan_stocks();
                }
              },
              error: function () {
                revert_checkbox();
                layer.msg(opt === "ADD" ? "添加自选失败" : "移除自选失败");
              },
            });
            return false;
          },
        });
        // 自选组变化
        form.on("select(select_zx_group)", function (data) {
          ZiXuan.zx_group = data.value;
          ZiXuan.render_zixuan_stocks();
        });
        // 刷新自选操作
        $("#refresh_zixuan").click(function () {
          ZiXuan.render_zixuan_stocks();
        });

        // "☰列"按钮：勾选自选列表显示的数据项（默认 现价/涨跌幅/换手率），localStorage 持久化
        var build_cols_menu_data = function () {
          var visible = get_visible_cols();
          // 注意：layui dropdown 的 item templet 是静态 HTML 字符串（非 laytpl 模板），需直接插值
          return tick_cols.map(function (c, i) {
            var checked = visible.includes(c.key) ? " checked" : "";
            return {
              id: i,
              key: c.key,
              title: c.title,
              templet:
                '<span><input type="checkbox"' + checked + " /> " + c.title + "</span>",
            };
          });
        };
        dropdown.render({
          elem: "#zx_cols_cfg",
          data: build_cols_menu_data(),
          // 注意：不能用 ready + reloadData 刷新勾选状态——
          // reloadData 会再次触发 ready，相互调用导致栈溢出
          click: function (data, othis) {
            // 切换勾选状态（至少保留一列，全取消则还原默认列）
            var key = data.key;
            var visible = get_visible_cols();
            if (visible.includes(key)) {
              visible = visible.filter(function (k) {
                return k !== key;
              });
            } else {
              visible.push(key);
            }
            // 按定义顺序重排，保持列顺序稳定
            var newVisible = [];
            layui.each(tick_cols, function (i, c) {
              if (visible.includes(c.key)) newVisible.push(c.key);
            });
            visible = newVisible;
            if (visible.length === 0) {
              visible = tick_cols
                .filter(function (c) {
                  return c.def;
                })
                .map(function (c) {
                  return c.key;
                });
              layer.msg("至少显示一列，已还原默认列");
            }
            localStorage.setItem(zx_cols_storage_key, JSON.stringify(visible));
            layui.dropdown.reloadData("zx_cols_cfg", {
              data: build_cols_menu_data(),
            });
            ZiXuan.render_zixuan_stocks();
          },
        });

        // 代码搜索
        const searchSelect = xmSelect.render({
          el: "#code_search",
          filterable: true,
          remoteSearch: true,
          radio: true,
          clickClose: true,
          tips: "商品代码搜索",
          empty: "没有搜索商品",
          theme: {
            color: "#e54d42",
            // hover: '#e54d42',
          },
          delay: 1000,
          // 搜索结果项右侧渲染"＋"按钮：点击弹出"加入自选组"浮层（不影响点选项本身切换图表）
          // 注意：xm-select 的 template 回调会丢弃自定义字段（desc 拿不到），
          // 名称从 item.name（格式 "SH.600519:贵州茅台"）解析
          template: function (item) {
            var parts = (item.name || "").split(":");
            var sname = parts.length > 1 ? parts.slice(1).join(":") : "";
            return (
              item.name +
              ' <span class="zx-search-add" data-code="' +
              item.value +
              '" data-name="' +
              sname +
              '" title="加入自选组">＋</span>'
            );
          },
          remoteMethod: function (val, cb, show) {
            if (val) {
              $.ajax({
                type: "GET",
                url:
                  "/tv/search?limit=30&type=&query=" +
                  val +
                  "&exchange=" +
                  Utils.get_market(),
                dataType: "json",
                success: function (res) {
                  let lst = [];
                  layui.each(res, function (i, r) {
                    lst.push({
                      name: r["symbol"] + ":" + r["description"],
                      value: r["symbol"],
                      desc: r["description"],
                    });
                  });
                  cb(lst);
                },
              });
            } else {
              // 远程搜索时，文本框内物搜索关键字，使用缓存的历史记录展示
              let storedItems =
                JSON.parse(
                  localStorage.getItem(Utils.get_market() + "_selectedItems")
                ) || [];
              cb(storedItems);
            }
          },
          show: function () {
            // 展开折叠面板加载历史记录
            let storedItems =
              JSON.parse(
                localStorage.getItem(Utils.get_market() + "_selectedItems")
              ) || [];
            searchSelect.update({
              data: storedItems,
            });
          },
          on: function (data) {
            if (data.arr.length > 0) {
              change_chart_ticker(Utils.get_market(), data.arr[0]["value"]);
              Utils.add_to_cache(data);
            }
          },
          data: [],
        });

        // 捕获阶段拦截 xm-select 下拉里"＋"按钮的点击：
        // xm-select 自身的选项选中处理器在下拉 DOM（更近层级、冒泡先执行），
        // 必须在捕获阶段拦截，才能避免触发选项选中（切换图表）行为
        document.addEventListener(
          "click",
          function (e) {
            var btn = e.target.closest
              ? e.target.closest(".zx-search-add")
              : null;
            if (btn) {
              e.stopPropagation();
              e.preventDefault();
              ZiXuan.show_add_selector(
                btn.getAttribute("data-code"),
                btn.getAttribute("data-name")
              );
            }
          },
          true
        );

        // 分组管理入口（组下拉旁 ⚙ 按钮）
        $("#zx_manage").click(function () {
          ZiXuan.show_groups_manager();
        });
      });
    },

    // 刷新组下拉（可重复调用：管理操作后联动，避免 option 重复追加）
    refresh_groups: function (first_load) {
      $.ajax({
        type: "GET",
        url: "/get_zixuan_groups/" + Utils.get_market(),
        dataType: "json",
        success: function (res) {
          let zixuan_groups = $("#zixuan_groups");
          $(zixuan_groups).empty();
          // 组名 -> 颜色映射（用于渲染后给下拉选项着色）
          var colorMap = {};
          layui.each(res, function (i, r) {
            if (r.color) colorMap[r.name] = r.color;
            $(zixuan_groups).append(
              "<option value='" + r.name + "'>" + r.name + "</option>"
            );
          });
          layui.form.render($(zixuan_groups));
          // layui select 的 dd 为纯文本渲染，form.render 后需后处理注入着色 span：
          // 标题输入框取值走 dd 的 text()（自动剥离 HTML 标签），选中后仍只显示组名
          var applyGroupColors = function () {
            $(zixuan_groups)
              .siblings("div.layui-form-select")
              .find("dl dd")
              .each(function () {
                var _v = $(this).attr("lay-value");
                if (_v && colorMap[_v]) {
                  $(this).html(
                    "<span style='color:" +
                      colorMap[_v] +
                      ";'>" +
                      _v +
                      "</span>"
                  );
                }
              });
          };
          applyGroupColors();
          if (first_load) {
            // 首次加载：模拟点击第一个选项，触发默认选中逻辑
            $(zixuan_groups)
              .siblings("div.layui-form-select")
              .find("dl")
              .find("dd")[0]
              .click();
          } else if (ZiXuan.zx_group) {
            // 联动刷新：保持当前选中组（被删除则回落到第一组，不触发选中变化事件，由调用方自行刷新列表）
            $(zixuan_groups).val(ZiXuan.zx_group);
            layui.form.render($(zixuan_groups));
            applyGroupColors();
          }
        },
      });
    },

    // "加入自选组"浮层：勾选分组（含新建分组）→ 保存
    show_add_selector: function (code, name) {
      var market = Utils.get_market();
      $.ajax({
        type: "GET",
        url: "/get_stock_zixuan/" + market + "/" + code.replace("/", "__"),
        dataType: "json",
        success: function (groups) {
          var rows = "";
          layui.each(groups, function (i, g) {
            rows +=
              '<div style="padding:4px 0;">' +
              '<input type="checkbox" class="zx-add-g" data-group="' +
              g.zx_name +
              '"' +
              (g.exists === 1 ? " checked" : "") +
              "> " +
              g.zx_name +
              "</div>";
          });
          var html =
            '<div style="padding:12px 16px;">' +
            '<div style="margin-bottom:10px;">将 <b style="color:#16baaa;">' +
            (name || "") +
            " " +
            code +
            "</b> 加入自选组：</div>" +
            '<div style="max-height:220px;overflow:auto;">' +
            rows +
            "</div>" +
            '<input type="text" id="zx_add_new_group" class="layui-input" placeholder="新建分组并加入（可选）" style="margin-top:10px;">' +
            '<div style="margin-top:12px;text-align:right;">' +
            '<button class="layui-btn layui-btn-sm" id="zx_add_save">保存</button>' +
            "</div></div>";
          layer.open({
            type: 1,
            title: "加入自选",
            content: html,
            shade: 0.2,
            area: ["340px", "auto"],
            success: function () {
              $("#zx_add_save").click(function () {
                var checked = [];
                $(".zx-add-g:checked").each(function () {
                  checked.push($(this).data("group"));
                });
                var newGroup = $("#zx_add_new_group").val().trim();
                var ops = [];
                // 记录本次新增到的分组名，保存后反馈给用户（避免只提示"已保存"不知道加了哪些组）
                var addedGroups = [];
                layui.each(groups, function (i, g) {
                  var inChecked = checked.indexOf(g.zx_name) >= 0;
                  if (g.exists === 1 && !inChecked)
                    ops.push({ opt: "DEL", group: g.zx_name });
                  if (g.exists === 0 && inChecked)
                    ops.push({ opt: "ADD", group: g.zx_name });
                });
                var doOps = function () {
                  var cnt = ops.length;
                  var done = 0;
                  var fail = 0;
                  var finish = function () {
                    layer.closeAll("page");
                    if (fail > 0) {
                      layer.msg("部分分组操作失败");
                    } else if (addedGroups.length > 0) {
                      layer.msg("已加入：" + addedGroups.join("、"));
                    } else if (ops.length > 0) {
                      layer.msg("已更新自选");
                    } else {
                      layer.msg("未做变更");
                    }
                    if (newGroup) ZiXuan.refresh_groups(false);
                    ZiXuan.render_zixuan_stocks();
                  };
                  if (cnt === 0) {
                    finish();
                    return;
                  }
                  layui.each(ops, function (i, op) {
                    $.ajax({
                      type: "POST",
                      url: "/set_stock_zixuan",
                      data: {
                        opt: op.opt,
                        market: market,
                        group_name: op.group,
                        code: code,
                        color: "",
                        direction: "",
                      },
                      dataType: "json",
                      success: function (res) {
                        if (!res["ok"]) {
                          fail++;
                        } else if (op.opt === "ADD") {
                          addedGroups.push(op.group);
                        }
                        done++;
                        if (done === cnt) finish();
                      },
                      error: function () {
                        fail++;
                        done++;
                        if (done === cnt) finish();
                      },
                    });
                  });
                };
                if (newGroup) {
                  $.ajax({
                    type: "POST",
                    url: "/opt_zixuan_group/" + market,
                    data: { opt: "ADD", zx_group: newGroup },
                    dataType: "json",
                    success: function (res) {
                      if (res["ok"]) {
                        ops.push({ opt: "ADD", group: newGroup });
                      } else {
                        layer.msg('新建分组 "' + newGroup + '" 失败（可能已存在）');
                      }
                      doOps();
                    },
                    error: function () {
                      doOps();
                    },
                  });
                } else {
                  doOps();
                }
              });
            },
          });
        },
      });
    },

    // 分组管理弹窗：新建 / 改名 / 清空 / 删除 + 导入导出（主页内完成，无需跳页）
    show_groups_manager: function () {
      var market = Utils.get_market();
      var layerIndex = null;
      var renderPanel = function () {
        $.ajax({
          type: "GET",
          url: "/get_zixuan_groups/" + market,
          dataType: "json",
          success: function (groups) {
            var rows = "";
            layui.each(groups, function (i, g) {
              // "全部"为虚拟聚合分组：不可改名/清空/删除（自动聚合所有分组，随其余分组变动）
              if (g.name === "全部") {
                rows +=
                  "<tr><td style='padding:5px 8px;white-space:nowrap;'>" +
                  g.name +
                  "</td><td style='padding:5px 8px;text-align:center;white-space:nowrap;'>" +
                  '<span class="layui-font-12 layui-font-gray">自动聚合所有分组</span>' +
                  "</td></tr>";
                return;
              }
              var isDefault = g.name === "我的关注";
              // 组名带颜色显示（未设色则默认色）
              var nameStyle = g.color ? " style='color:" + g.color + ";'" : "";
              var nameHtml =
                "<span" + nameStyle + ">" + g.name + "</span>";
              // 行可拖拽调整顺序（"全部"虚拟分组行固定首位、不可拖）
              rows +=
                "<tr draggable='true' data-group='" +
                g.name +
                "'><td style='padding:5px 8px;cursor:grab;white-space:nowrap;' title='按住拖动调整顺序'>" +
                '<i class="layui-icon layui-icon-app" style="margin-right:6px;color:#999;"></i>' +
                nameHtml +
                "</td><td style='padding:5px 8px;text-align:center;white-space:nowrap;'>" +
                "<button class='layui-btn layui-btn-xs layui-btn-primary' data-act='top' data-group='" +
                g.name +
                "'>置顶</button> " +
                "<button class='layui-btn layui-btn-xs layui-btn-primary' data-act='bottom' data-group='" +
                g.name +
                "'>置底</button> " +
                "<button class='layui-btn layui-btn-xs' data-act='color' data-group='" +
                g.name +
                "'>颜色</button> " +
                (isDefault
                  ? ""
                  : "<button class='layui-btn layui-btn-xs' data-act='rename' data-group='" +
                    g.name +
                    "'>改名</button> ") +
                "<button class='layui-btn layui-btn-xs layui-btn-warm' data-act='clear' data-group='" +
                g.name +
                "'>清空</button> " +
                (isDefault
                  ? ""
                  : "<button class='layui-btn layui-btn-xs layui-btn-danger' data-act='del' data-group='" +
                    g.name +
                    "'>删除</button>") +
                "</td></tr>";
            });
            var ioGroups = "";
            layui.each(groups, function (i, g) {
              if (g.name === "全部") return; // 虚拟分组不参与导入导出
              ioGroups += "<option value='" + g.name + "'>" + g.name + "</option>";
            });
            var html =
              '<div style="padding:12px 16px;min-width:520px;">' +
              '<div style="display:flex;margin-bottom:10px;">' +
              '<input id="zx_mgr_new" class="layui-input" placeholder="新分组名称" style="flex:1;margin-right:8px;">' +
              '<button class="layui-btn layui-btn-sm" id="zx_mgr_add">新建分组</button></div>' +
              '<div class="layui-font-12 layui-font-gray" style="margin-bottom:4px;">提示：按住分组行可上下拖动调整显示顺序</div>' +
              "<table class='layui-table' style='margin:0;'><thead><tr><th style='white-space:nowrap;'>分组</th><th style='text-align:center;white-space:nowrap;'>操作</th></tr></thead><tbody>" +
              rows +
              "</tbody></table>" +
              '<hr class="layui-border-black">' +
              '<div style="display:flex;align-items:center;gap:8px;margin-top:8px;font-size:12px;">' +
              "<span>导入/导出：</span>" +
              "<select id='zx_mgr_io_group' style='flex:1;'>" +
              ioGroups +
              "</select>" +
              '<button class="layui-btn layui-btn-sm" id="zx_mgr_import"><i class="layui-icon layui-icon-upload"></i> 导入</button>' +
              '<button class="layui-btn layui-btn-sm" id="zx_mgr_export">导出</button>' +
              "</div></div>";
            if (layerIndex === null) {
              layerIndex = layer.open({
                type: 1,
                title: "分组管理",
                content: html,
                shade: 0.2,
                area: ["560px", "auto"],
                success: function () {
                  setTimeout(bindEvents, 0);
                },
                end: function () {
                  layerIndex = null;
                },
              });
            } else {
              // 已打开则仅更新内容
              var $body = $("#layui-layer" + layerIndex).find(".layui-layer-content");
              $body.html(html);
              bindEvents();
            }
          },
        });
      };
      var afterOpt = function () {
        renderPanel();
        ZiXuan.refresh_groups(false);
        ZiXuan.render_zixuan_stocks();
        ZiXuan.render_zixuan_opts();
      };
      var bindEvents = function () {
        // 提交当前弹窗内的分组顺序（拖拽释放/置顶/置底后调用）
        var submitSort = function () {
          var order = [];
          $("#layui-layer" + layerIndex)
            .find("tbody tr[data-group]")
            .each(function () {
              order.push($(this).attr("data-group"));
            });
          if (order.length === 0) {
            return;
          }
          $.ajax({
            type: "POST",
            url: "/opt_zixuan_group/" + market,
            data: {
              opt: "SORT",
              zx_group: order[0],
              group_order: order.join(","),
            },
            dataType: "json",
            success: function (res) {
              if (!res["ok"]) {
                layer.msg("排序保存失败");
              }
              afterOpt();
            },
          });
        };
        // 拖拽排序：按住行上下拖，跨过目标行上/下半区决定插入位置，释放后提交
        var dragRow = null;
        $("#layui-layer" + layerIndex)
          .find("tbody")
          .off("dragstart dragover dragend", "tr[draggable]")
          .on("dragstart", "tr[draggable]", function () {
            dragRow = this;
            $(this).css("opacity", "0.4");
          })
          .on("dragover", "tr[data-group]", function (e) {
            e.preventDefault();
            if (!dragRow || this === dragRow) {
              return;
            }
            var rect = this.getBoundingClientRect();
            var after = e.originalEvent
              ? e.originalEvent.clientY > rect.top + rect.height / 2
              : true;
            if (after) {
              $(this).after(dragRow);
            } else {
              $(this).before(dragRow);
            }
          })
          .on("dragend", "tr[draggable]", function () {
            $(this).css("opacity", "");
            if (!dragRow) {
              return;
            }
            dragRow = null;
            submitSort();
          });
        $("#zx_mgr_add")
          .off("click")
          .click(function () {
            var gname = $("#zx_mgr_new").val().trim();
            if (!gname) {
              layer.msg("请输入分组名称");
              return;
            }
            $.ajax({
              type: "POST",
              url: "/opt_zixuan_group/" + market,
              data: { opt: "ADD", zx_group: gname },
              dataType: "json",
              success: function (res) {
                if (res["ok"]) {
                  layer.msg("分组已创建");
                  afterOpt();
                } else {
                  layer.msg("创建失败（分组可能已存在）");
                }
              },
            });
          });
        $("#layui-layer" + layerIndex)
          .off("click", "button[data-act]")
          .on("click", "button[data-act]", function () {
            var act = $(this).data("act");
            var gname = $(this).data("group");
            if (act === "top" || act === "bottom") {
              // 置顶/置底：把该行移到真实分组行的最前/最后，提交新顺序
              var $row = $(this).closest("tr");
              var $tbody = $(this).closest("tbody");
              var $first = $tbody.find("tr[data-group]").first();
              var $last = $tbody.find("tr[data-group]").last();
              if (act === "top") {
                $first.before($row);
              } else {
                $last.after($row);
              }
              submitSort();
            } else if (act === "color") {
              // 打开颜色选择浮层（预设色板 + 清除颜色）
              var swatches = "";
              layui.each(zx_group_colors, function (ci, c) {
                swatches +=
                  "<span class='zx-gc-swatch' data-color='" +
                  c +
                  "' style='display:inline-block;width:22px;height:22px;margin:3px;cursor:pointer;background:" +
                  c +
                  ";border-radius:3px;vertical-align:middle;'></span>";
              });
              var panel =
                "<div style='padding:6px;'>" +
                swatches +
                "<span class='zx-gc-swatch' data-color='' style='display:inline-block;width:44px;height:22px;margin:3px;cursor:pointer;border:1px dashed #999;border-radius:3px;color:#999;font-size:12px;text-align:center;line-height:22px;vertical-align:middle;'>清除</span></div>";
              var tipIndex = layer.tips(panel, this, {
                tips: [1, "#fff"],
                time: 0,
                skin: "zx-gc-tips",
              });
              $("#layui-layer" + tipIndex)
                .off("click", ".zx-gc-swatch")
                .on("click", ".zx-gc-swatch", function () {
                  var color = $(this).data("color") || "";
                  layer.close(tipIndex);
                  $.ajax({
                    type: "POST",
                    url: "/opt_zixuan_group/" + market,
                    data: {
                      opt: "COLOR",
                      zx_group: gname,
                      zx_color: color,
                    },
                    dataType: "json",
                    success: function (res) {
                      if (res["ok"]) {
                        afterOpt();
                      } else {
                        layer.msg("设置颜色失败");
                      }
                    },
                  });
                });
              // 点击浮层外部时关闭（setTimeout 避开"颜色"按钮自身冒泡到 document 立即关闭）
              setTimeout(function () {
                $(document).one("click", function () {
                  layer.close(tipIndex);
                });
              }, 0);
            } else if (act === "rename") {
              layer.prompt(
                { title: "将分组改名为：", value: gname },
                function (value, index) {
                  layer.close(index);
                  $.ajax({
                    type: "POST",
                    url: "/opt_zixuan_group/" + market,
                    data: {
                      opt: "RENAME",
                      zx_group: gname,
                      new_group: value.trim(),
                    },
                    dataType: "json",
                    success: function (res) {
                      if (res["ok"]) {
                        layer.msg("已改名（相关警报任务同步更新）");
                        if (ZiXuan.zx_group === gname) ZiXuan.zx_group = value.trim();
                        afterOpt();
                      } else {
                        layer.msg("改名失败（名称已存在或不允许）");
                      }
                    },
                  });
                }
              );
            } else if (act === "clear") {
              layer.confirm(
                '确认清空分组 "' + gname + '" 中的所有股票吗？其备注将一并删除。',
                { icon: 3, title: "警告" },
                function (index) {
                  layer.close(index);
                  $.ajax({
                    type: "POST",
                    url: "/opt_zixuan_group/" + market,
                    data: { opt: "CLEAR", zx_group: gname },
                    dataType: "json",
                    success: function (res) {
                      if (res["ok"]) {
                        layer.msg("已清空");
                        afterOpt();
                      } else {
                        layer.msg("清空失败");
                      }
                    },
                  });
                }
              );
            } else if (act === "del") {
              layer.confirm(
                '确认删除分组 "' + gname + '" 吗？组内股票及其备注将一并删除。',
                { icon: 3, title: "警告" },
                function (index) {
                  layer.close(index);
                  $.ajax({
                    type: "POST",
                    url: "/opt_zixuan_group/" + market,
                    data: { opt: "DEL", zx_group: gname },
                    dataType: "json",
                    success: function (res) {
                      if (res["ok"]) {
                        layer.msg("分组已删除");
                        if (ZiXuan.zx_group === gname) ZiXuan.zx_group = "我的关注";
                        afterOpt();
                      } else {
                        layer.msg("删除失败");
                      }
                    },
                  });
                }
              );
            }
          });
        $("#zx_mgr_export")
          .off("click")
          .click(function () {
            var gname = $("#zx_mgr_io_group").val();
            window.open(
              "/zixuan_opt_export?market=" + market + "&zx_group=" + gname
            );
          });
        // 导入（layui upload 每次重新渲染，避免重复绑定）
        layui.use(["upload"], function () {
          var upload = layui.upload;
          upload.render({
            elem: "#zx_mgr_import",
            url: "/zixuan_opt_import",
            field: "file",
            accept: "file",
            exts: "txt|csv",
            data: {
              market: market,
              zx_group: function () {
                return $("#zx_mgr_io_group").val();
              },
            },
            done: function (res) {
              if (res.ok) {
                layer.msg(res.msg);
                afterOpt();
              } else {
                layer.msg("导入失败");
              }
            },
          });
        });
      };
      renderPanel();
    },
  };
})();
