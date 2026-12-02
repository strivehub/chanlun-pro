// === 策略回测任务中心 ===
(function () {
  "use strict";

  var POLL_INTERVAL = 2000; // 运行中任务轮询间隔
  var pollTimer = null;
  var strategies = [];
  var currentResultTask = null; // 当前结果分析 Tab 展示的任务
  var posPage = { page: 1, size: 20, code: "" };
  var equityChart = null;

  // 市场支持的周期（与交易所 support_frequencys 对齐）
  var MARKET_FREQS = {
    a: ["w", "d", "60m", "30m", "15m", "5m", "1m"],
    hk: ["w", "d", "60m", "30m", "15m", "5m", "1m"],
    us: ["w", "d", "60m", "30m", "15m", "5m", "1m"],
    futures: ["w", "d", "120m", "60m", "30m", "15m", "10m", "5m", "3m", "1m"],
    currency: ["w", "d", "12h", "6h", "4h", "2h", "60m", "30m", "15m", "5m", "1m"],
  };

  var STATE_BADGE = {
    待运行: "bt-badge-waiting",
    运行中: "bt-badge-running",
    已完成: "bt-badge-success",
    失败: "bt-badge-fail",
    已取消: "bt-badge-cancel",
    已中断: "bt-badge-interrupt",
  };

  function toNum(v) {
    var n = Number(v);
    return isNaN(n) ? 0 : n;
  }
  function isNil(v) {
    return v === null || v === undefined || v === "";
  }
  function fmtPct(v, signed) {
    if (isNil(v)) return "--";
    var n = toNum(v);
    var s = n > 0 && signed ? "+" : "";
    return s + n.toFixed(2) + "%";
  }
  function fmtNum(v, digits) {
    if (isNil(v)) return "--";
    return toNum(v).toFixed(digits === undefined ? 2 : digits);
  }
  function clsByProfit(v) {
    var n = toNum(v);
    return n > 0 ? "bt-up" : n < 0 ? "bt-down" : "";
  }
  function escapeHtml(s) {
    if (s === null || s === undefined) return "";
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ---------------------------------------------------------------
  // Tab 索引切换
  // ---------------------------------------------------------------
  function switchTab(idx) {
    $(".bt-task-wrap .layui-tab-title li").removeClass("layui-this");
    $(".bt-task-wrap .layui-tab-title li").eq(idx).addClass("layui-this");
    $(".bt-task-wrap .layui-tab-content .layui-tab-item").removeClass(
      "layui-show"
    );
    $(".bt-task-wrap .layui-tab-content .layui-tab-item")
      .eq(idx)
      .addClass("layui-show");
  }
  function currentTabIndex() {
    return $(".bt-task-wrap .layui-tab-title li").index(
      $(".bt-task-wrap .layui-tab-title li.layui-this")
    );
  }

  // ---------------------------------------------------------------
  // Tab1 任务列表
  // ---------------------------------------------------------------
  function renderTasks(tasks) {
    var tbody = $("#bt-task-tbody");
    if (!tasks || tasks.length === 0) {
      tbody.html('<tr><td colspan="14" class="bt-empty">暂无任务，点右上角「新建任务」创建</td></tr>');
      return;
    }
    var html = "";
    for (var i = 0; i < tasks.length; i++) {
      var t = tasks[i];
      var state = t.state || "--";
      var badge =
        '<span class="bt-badge ' + (STATE_BADGE[state] || "bt-badge-waiting") + '">' +
        escapeHtml(state) +
        "</span>";
      // 运行中带进度条
      if (state === "运行中") {
        badge +=
          '<span class="bt-progress"><span class="bt-progress-bar" style="width:' +
          toNum(t.progress) +
          '%"></span></span><span class="bt-progress-num">' +
          fmtNum(t.progress, 1) +
          "%</span>";
      }
      var ops = "";
      if (state === "已完成") {
        ops +=
          '<span class="bt-op-btn bt-op-primary" data-op="result" data-id="' +
          t.id +
          '">查看结果</span>';
      }
      if (state === "待运行" || state === "运行中") {
        ops +=
          '<span class="bt-op-btn" data-op="cancel" data-id="' + t.id + '">取消</span>';
      }
      if (state === "已完成" || state === "失败" || state === "已取消" || state === "已中断") {
        ops +=
          '<span class="bt-op-btn" data-op="rerun" data-id="' + t.id + '">重跑</span>';
      }
      ops +=
        '<span class="bt-op-btn bt-op-danger" data-op="del" data-id="' +
        t.id +
        '">删除</span>';

      var errTip = "";
      if (state === "失败" && t.err_msg) {
        errTip =
          '<br/><span style="color:#e54d42;font-size:12px;white-space:normal;display:inline-block;max-width:260px;word-break:break-all" title="' +
          escapeHtml(t.err_msg) +
          '">' +
          escapeHtml(String(t.err_msg).substring(0, 80)) +
          "</span>";
      }

      html +=
        "<tr>" +
        "<td>" + escapeHtml(t.task_name) + "</td>" +
        "<td>" + escapeHtml(t.strategy_id) + "</td>" +
        "<td>" + escapeHtml(t.market) + "</td>" +
        "<td>" + escapeHtml((t.codes || []).join(", ")) + "</td>" +
        "<td>" + escapeHtml((t.frequencys || []).join(",")) + "</td>" +
        "<td>" + escapeHtml(String(t.start_datetime || "").slice(0, 10)) + "~" +
        escapeHtml(String(t.end_datetime || "").slice(0, 10)) + "</td>" +
        "<td>" + badge + errTip + "</td>" +
        '<td class="' + clsByProfit(t.total_return) + '">' + fmtPct(t.total_return, true) + "</td>" +
        '<td class="' + clsByProfit(t.max_ddpercent) + '">' + fmtPct(t.max_ddpercent) + "</td>" +
        "<td>" + fmtPct(t.win_rate) + "</td>" +
        "<td>" + (isNil(t.trade_num) ? "--" : t.trade_num) + "</td>" +
        "<td>" + (isNil(t.elapsed) ? "--" : fmtNum(t.elapsed, 0) + "s") + "</td>" +
        "<td>" + escapeHtml(t.create_dt) + "</td>" +
        "<td>" + ops + "</td>" +
        "</tr>";
    }
    tbody.html(html);
  }

  function loadTasks(highlightId, cb) {
    $.getJSON("/backtest_task/list", function (d) {
      if (!d || !d.ok) {
        $("#bt-list-hint").text(d && d.msg ? d.msg : "任务列表加载失败");
        return;
      }
      renderTasks(d.tasks);
      $("#bt-list-hint").text("共 " + d.tasks.length + " 条任务");
      if (highlightId) {
        $('span[data-op="result"][data-id="' + highlightId + '"]')
          .closest("tr")
          .addClass("bt-row-highlight");
      }
      if (cb) cb(d.tasks);
    });
  }

  function startPolling() {
    stopPolling();
    pollTimer = setInterval(function () {
      if (currentTabIndex() !== 0) return; // 只在列表页轮询
      $.getJSON("/backtest_task/list", function (d) {
        if (!d || !d.ok) return;
        renderTasks(d.tasks);
        var active = false;
        for (var i = 0; i < d.tasks.length; i++) {
          if (d.tasks[i].state === "待运行" || d.tasks[i].state === "运行中") {
            active = true;
            break;
          }
        }
        if (!active) stopPolling();
      });
    }, POLL_INTERVAL);
  }
  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  // 列表有进行中任务时启动轮询
  function ensurePolling() {
    $.getJSON("/backtest_task/list", function (d) {
      if (!d || !d.ok) return;
      for (var i = 0; i < d.tasks.length; i++) {
        if (d.tasks[i].state === "待运行" || d.tasks[i].state === "运行中") {
          startPolling();
          return;
        }
      }
    });
  }

  function opResult(id) {
    currentResultTask = id;
    loadResult(id);
    switchTab(2);
  }

  function opCancel(id) {
    $.post("/backtest_task/cancel/" + id, {}, function (d) {
      layer.msg(d && d.ok ? "已取消" : d && d.msg ? d.msg : "取消失败");
      loadTasks();
      ensurePolling();
    }, "json");
  }

  function opRerun(id) {
    $.post("/backtest_task/rerun/" + id, {}, function (d) {
      if (d && d.ok) {
        layer.msg("已创建重跑任务：" + d.task_id);
        loadTasks(d.task_id);
        ensurePolling();
      } else {
        layer.msg(d && d.msg ? d.msg : "重跑失败");
      }
    }, "json");
  }

  function opDel(id) {
    layer.confirm(
      "删除会同时移除任务记录与结果文件（pkl），不可恢复，确认删除？",
      { title: "删除任务", icon: 3 },
      function (index) {
        layer.close(index);
        $.post("/backtest_task/del/" + id, {}, function (d) {
          layer.msg(d && d.ok ? "已删除" : d && d.msg ? d.msg : "删除失败");
          loadTasks();
        }, "json");
      }
    );
  }

  // ---------------------------------------------------------------
  // Tab2 新建任务
  // ---------------------------------------------------------------
  function loadStrategys() {
    $.getJSON("/backtest_task/strategys", function (d) {
      if (!d || !d.ok) return;
      strategies = d.strategys || [];
      var opts = "";
      for (var i = 0; i < strategies.length; i++) {
        opts +=
          '<option value="' + escapeHtml(strategies[i].id) + '">' +
          escapeHtml(strategies[i].id + " - " + strategies[i].name) +
          "</option>";
      }
      $("#bt-f-strategy").html(opts);
      if (layui && layui.form) layui.form.render("select");
      onStrategyChange();
    });
  }

  function onStrategyChange() {
    var id = $("#bt-f-strategy").val();
    var info = null;
    for (var i = 0; i < strategies.length; i++) {
      if (strategies[i].id === id) {
        info = strategies[i];
        break;
      }
    }
    $("#bt-strategy-memo").text(
      info ? info.memo + "（适用市场：" + info.markets.join(" / ") + "）" : "--"
    );
  }

  function renderFreqOptions() {
    var market = $("#bt-f-market").val();
    var freqs = MARKET_FREQS[market] || ["d"];
    var html = "";
    for (var i = 0; i < freqs.length; i++) {
      html +=
        '<label class="bt-freq-item"><input type="checkbox" name="bt-freq" value="' +
        freqs[i] +
        '" lay-skin="primary" ' +
        (freqs[i] === "d" ? "checked" : "") +
        " title=\"\"" +
        "/> " +
        freqs[i] +
        "</label>";
    }
    $("#bt-freq-box").html(html);
    if (layui && layui.form) layui.form.render("checkbox");
  }

  function selectedFreqs() {
    var freqs = [];
    $('input[name="bt-freq"]:checked').each(function () {
      freqs.push($(this).val());
    });
    return freqs;
  }

  // ---------------------------------------------------------------
  // 标的代码简称联想（复用首页 /tv/search，拼音首字母同 supported）
  // ---------------------------------------------------------------
  var codeSuggestTimer = null;
  function bindCodesSuggest() {
    var $input = $("#bt-f-codes");
    var $box = $("#bt-codes-suggest");
    $input.on("input", function () {
      if (codeSuggestTimer) clearTimeout(codeSuggestTimer);
      var val = $input.val();
      // 取最后一个逗号后的片段作为检索词
      var idx = Math.max(val.lastIndexOf(","), val.lastIndexOf("，"));
      var last = (idx >= 0 ? val.slice(idx + 1) : val).trim();
      if (!last) {
        $box.hide().empty();
        return;
      }
      codeSuggestTimer = setTimeout(function () {
        $.getJSON(
          "/tv/search?limit=20&type=&query=" +
            encodeURIComponent(last) +
            "&exchange=" +
            $("#bt-f-market").val(),
          function (res) {
            if (!res || !res.length) {
              $box.hide().empty();
              return;
            }
            var html = "";
            for (var i = 0; i < res.length; i++) {
              var r = res[i];
              html +=
                '<div class="bt-codes-item" data-code="' + escapeHtml(r.symbol) +
                '"><span class="bt-codes-sym">' + escapeHtml(r.symbol) +
                '</span><span class="bt-codes-desc">' + escapeHtml(r.description || "") +
                "</span></div>";
            }
            $box.html(html).show();
          }
        );
      }, 250);
    });
    $box.on("mousedown", ".bt-codes-item", function () {
      var code = $(this).data("code");
      var val = $input.val();
      var idx = Math.max(val.lastIndexOf(","), val.lastIndexOf("，"));
      var head = idx >= 0 ? val.slice(0, idx + 1) : "";
      $input.val((head ? head + " " : "") + code);
      $box.hide().empty();
    });
    $(document).on("click", function (e) {
      if (!$(e.target).closest(".bt-codes-wrap").length) $box.hide();
    });
  }

  // ---------------------------------------------------------------
  // 起止日期快捷选项
  // ---------------------------------------------------------------
  function fmtDate(d) {
    var m = d.getMonth() + 1;
    var day = d.getDate();
    return (
      d.getFullYear() +
      "-" +
      (m < 10 ? "0" + m : m) +
      "-" +
      (day < 10 ? "0" + day : day)
    );
  }
  function bindQuickDates() {
    $("#bt-quick-dates").on("click", ".bt-quick-date", function () {
      var months = Number($(this).data("months"));
      var end = new Date();
      var start = new Date();
      start.setMonth(start.getMonth() - months);
      $("#bt-f-start").val(fmtDate(start));
      $("#bt-f-end").val(fmtDate(end));
    });
  }

  // 缠论配置预设：对应后端 CL 计算引擎的配置项（未列出的项由引擎默认值补全）
  var CL_PRESETS = {
    std_old: '{"bi_type": "bi_type_old"}',
    std_new: '{"bi_type": "bi_type_new"}',
  };

  function bindClPreset() {
    var $ta = $("#bt-f-cl-config");
    var apply = function () {
      var v = $("#bt-f-cl-preset").val();
      $ta.toggle(v === "custom");
    };
    return apply;
  }

  function clConfigValue() {
    var preset = $("#bt-f-cl-preset").val();
    if (preset === "common") return "";
    if (preset === "custom") return $("#bt-f-cl-config").val().trim();
    return CL_PRESETS[preset] || "";
  }

  function submitAdd() {
    var msg = $("#bt-add-msg").removeClass("bt-msg-ok bt-msg-err").text("");
    var codes = $("#bt-f-codes")
      .val()
      .replace(/，/g, ",")
      .split(",")
      .map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length > 0; });
    var freqs = selectedFreqs();
    var clConfigStr = clConfigValue();

    // 前端校验
    if (!$("#bt-f-strategy").val()) return showAddErr("请选择策略");
    if (codes.length === 0) return showAddErr("请输入至少一个标的代码");
    if (freqs.length === 0) return showAddErr("请至少勾选一个周期");
    if (!$("#bt-f-start").val()) return showAddErr("请选择开始日期");
    if (!$("#bt-f-end").val()) return showAddErr("请选择结束日期");
    if (clConfigStr) {
      try {
        JSON.parse(clConfigStr);
      } catch (e) {
        return showAddErr("缠论配置不是合法 JSON：" + e.message);
      }
    }

    var taskName = $("#bt-f-task-name").val().trim();
    if (!taskName) {
      taskName =
        $("#bt-f-strategy").val() + "_" + $("#bt-f-market").val() + "_" +
        $("#bt-f-start").val();
    }

    $.post(
      "/backtest_task/add",
      {
        task_name: taskName,
        strategy_id: $("#bt-f-strategy").val(),
        mode: $("#bt-f-mode").val(),
        market: $("#bt-f-market").val(),
        base_code: $("#bt-f-base-code").val().trim(),
        codes: JSON.stringify(codes),
        frequencys: JSON.stringify(freqs),
        start_datetime: $("#bt-f-start").val(),
        end_datetime: $("#bt-f-end").val(),
        init_balance: $("#bt-f-balance").val(),
        fee_rate: $("#bt-f-fee").val(),
        max_pos: $("#bt-f-maxpos").val(),
        buy_delay_mode: $("#bt-f-delay").val(),
        stop_loss_pct: $("#bt-f-stop-loss").val(),
        take_profit_pct: $("#bt-f-take-profit").val(),
        max_hold_days: $("#bt-f-max-hold-days").val(),
        cl_config: clConfigStr,
      },
      function (d) {
        if (d && d.ok) {
          msg.addClass("bt-msg-ok").text("创建成功：" + d.task_id);
          layer.msg("任务已创建，进入列表查看进度");
          switchTab(0);
          loadTasks(d.task_id);
          ensurePolling();
        } else {
          showAddErr(d && d.msg ? d.msg : "创建失败");
        }
      },
      "json"
    ).fail(function (xhr) {
      showAddErr("请求失败：" + xhr.status);
    });

    function showAddErr(text) {
      msg.addClass("bt-msg-err").text(text);
      return false;
    }
  }

  // ---------------------------------------------------------------
  // Tab3 结果分析
  // ---------------------------------------------------------------
  function loadResult(taskId) {
    $("#bt-result-placeholder").hide();
    $("#bt-result-body").show();
    $("#bt-result-title").text("任务：" + taskId + " 结果加载中…");
    $.getJSON("/backtest_task/result/" + taskId, function (d) {
      if (!d || !d.ok) {
        layer.msg(d && d.msg ? d.msg : "结果加载失败");
        $("#bt-result-title").text("任务：" + taskId + " 加载失败");
        return;
      }
      var t = d.task;
      $("#bt-result-title").text(
        t.task_name + "（" + t.strategy_id + " / " + t.market + " / " +
        (t.codes || []).join(",") + " / " + (t.frequencys || []).join(",") + "）"
      );
      renderCards(d.summary);
      renderMmdStats(d.mmd_stats);
      posPage = { page: 1, size: 20, code: "" };
      $("#bt-pos-code-filter").val("");
      loadPositions(taskId);
      loadOrders(taskId);
      loadEquityChart(taskId);
      initKlineSelector(t);
    });
  }

  // 指标卡 hover 说明（title 属性）
  var CARD_HELP = {
    "总收益率": "回测期间总收益（含手续费），= (期末资金 - 初始资金) / 初始资金",
    "年化收益": "将总收益按回测自然日折算成一年期收益，便于不同时长任务比较",
    "最大回撤": "资金曲线从峰值回落的最大幅度，衡量最糟糕的亏损深度",
    "夏普比率": "每承担一份波动获得的超额回报，越高越好，通常 > 1 算不错",
    "超额收益": "策略总收益 - 基准收益，> 0 表示跑赢基准指数",
    "盈亏比": "所有盈利单利润之和 / 所有亏损单亏损之和，> 1 表示赚钱单金额大于亏钱单",
    "平均持仓天数": "每笔已平仓持仓从开仓到平仓的自然日均值，衡量策略节奏",
    "基准收益": "基准代码（默认市场指数）同区间收益率",
    "总手续费": "回测期间全部订单产生的手续费合计",
    "初始资金": "回测起始资金",
    "期末资金": "回测结束时的资金余额",
  };

  function renderCards(s) {
    if (!s) s = {};
    var cards = [
      { label: "总收益率", value: fmtPct(s.total_return, true), cls: clsByProfit(s.total_return) },
      { label: "年化收益", value: fmtPct(s.annual_return, true), cls: clsByProfit(s.annual_return) },
      { label: "最大回撤", value: fmtPct(s.max_ddpercent), cls: clsByProfit(s.max_ddpercent) },
      { label: "夏普比率", value: fmtNum(s.sharpe_ratio), cls: clsByProfit(s.sharpe_ratio) },
      { label: "超额收益", value: fmtPct(s.excess_return, true), cls: clsByProfit(s.excess_return) },
      { label: "盈亏比", value: fmtNum(s.profit_factor), cls: clsByProfit(Number(s.profit_factor) - 1) },
      { label: "平均持仓天数", value: isNil(s.avg_hold_days) ? "--" : fmtNum(s.avg_hold_days, 1) + " 天", cls: "" },
      { label: "基准收益", value: fmtPct(s.base_return, true), cls: clsByProfit(s.base_return) },
      { label: "总手续费", value: fmtNum(s.total_fee), cls: "" },
      { label: "初始资金", value: fmtNum(s.init_balance, 0), cls: "" },
      { label: "期末资金", value: fmtNum(s.end_balance, 0), cls: "" },
    ];
    var html = "";
    for (var i = 0; i < cards.length; i++) {
      html +=
        '<div class="bt-stat-card" title="' + escapeHtml(CARD_HELP[cards[i].label] || "") +
        '"><div class="bt-stat-value ' +
        cards[i].cls +
        '">' + cards[i].value +
        '</div><div class="bt-stat-label">' + cards[i].label + "</div></div>";
    }
    $("#bt-result-cards").html(html);
  }

  function renderMmdStats(rows) {
    if (!rows || rows.length === 0) {
      $("#bt-mmd-tbody").html('<tr><td colspan="9" class="bt-empty">无买卖点统计</td></tr>');
      return;
    }
    var html = "";
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      html +=
        "<tr><td>" + escapeHtml(r.name) + "</td><td>" + r.trade_num + "</td><td>" +
        r.win_num + "</td><td>" + r.loss_num + "</td><td>" + fmtPct(r.win_rate) +
        '</td><td class="' + clsByProfit(r.win_balance) + '">' + fmtNum(r.win_balance) +
        '</td><td class="' + clsByProfit(r.loss_balance) + '">' + fmtNum(r.loss_balance) +
        '</td><td class="' + clsByProfit(r.net_profit) + '">' + fmtNum(r.net_profit) +
        "</td><td>" + (isNil(r.profit_ratio) ? "--" : r.profit_ratio) + "</td></tr>";
    }
    $("#bt-mmd-tbody").html(html);
  }

  function loadPositions(taskId) {
    var url =
      "/backtest_task/positions/" + taskId +
      "?page=" + posPage.page + "&size=" + posPage.size;
    if (posPage.code) url += "&code=" + encodeURIComponent(posPage.code);
    $.getJSON(url, function (d) {
      if (!d || !d.ok) {
        $("#bt-pos-tbody").html(
          '<tr><td colspan="15" class="bt-empty">' + escapeHtml(d && d.msg ? d.msg : "加载失败") + "</td></tr>"
        );
        return;
      }
      var rows = d.rows || [];
      if (rows.length === 0) {
        $("#bt-pos-tbody").html('<tr><td colspan="15" class="bt-empty">无持仓记录</td></tr>');
      } else {
        var html = "";
        for (var i = 0; i < rows.length; i++) {
          var r = rows[i];
          html +=
            "<tr><td>" + escapeHtml(r.code) + "</td><td>" + escapeHtml(r.mmd) + "</td><td>" +
            escapeHtml(r.type) + "</td><td>" + escapeHtml(r.open_datetime) + "</td><td>" +
            escapeHtml(String(r.open_msg || "--").substring(0, 40)) + "</td><td>" +
            fmtNum(r.price) + "</td><td>" + escapeHtml(r.close_datetime) + "</td><td>" +
            fmtNum(r.close_price) + "</td><td>" +
            escapeHtml(String(r.close_msg || "--").substring(0, 40)) + "</td><td>" +
            fmtNum(r.amount, 0) + '</td><td class="' + clsByProfit(r.profit) + '">' +
            fmtNum(r.profit) + '</td><td class="' + clsByProfit(r.profit_rate) + '">' +
            fmtPct(r.profit_rate, true) + '</td><td class="' + clsByProfit(r.max_profit_rate) + '">' +
            fmtPct(r.max_profit_rate, true) + '</td><td class="' + clsByProfit(r.max_loss_rate) + '">' +
            fmtPct(r.max_loss_rate, true) + "</td><td>" + fmtNum(r.fee) + "</td></tr>";
        }
        $("#bt-pos-tbody").html(html);
      }
      renderPosPager(d.total || 0);
    });
  }

  function renderPosPager(total) {
    var totalPages = Math.max(Math.ceil(total / posPage.size), 1);
    var html = "";
    html +=
      '<span class="bt-page-btn ' + (posPage.page <= 1 ? "bt-page-disabled" : "") +
      '" data-page="' + (posPage.page - 1) + '">‹</span>';
    // 最多展示 7 个页码
    var start = Math.max(1, posPage.page - 3);
    var end = Math.min(totalPages, start + 6);
    start = Math.max(1, end - 6);
    for (var p = start; p <= end; p++) {
      html +=
        '<span class="bt-page-btn ' + (p === posPage.page ? "bt-page-cur" : "") +
        '" data-page="' + p + '">' + p + "</span>";
    }
    html +=
      '<span class="bt-page-btn ' + (posPage.page >= totalPages ? "bt-page-disabled" : "") +
      '" data-page="' + (posPage.page + 1) + '">›</span>';
    html +=
      '<span class="bt-page-info">共 ' + total + " 条 / " + totalPages + " 页</span>";
    $("#bt-pos-pager").html(html);
  }

  function loadOrders(taskId) {
    $.getJSON("/backtest_task/orders/" + taskId, function (d) {
      if (!d || !d.ok) {
        $("#bt-orders-tbody").html(
          '<tr><td colspan="9" class="bt-empty">' + escapeHtml(d && d.msg ? d.msg : "加载失败") + "</td></tr>"
        );
        return;
      }
      var rows = d.rows || [];
      if (rows.length === 0) {
        $("#bt-orders-tbody").html('<tr><td colspan="9" class="bt-empty">无订单</td></tr>');
        return;
      }
      var html = "";
      for (var i = 0; i < rows.length; i++) {
        var r = rows[i];
        html +=
          "<tr><td>" + escapeHtml(r.code) + "</td><td>" + escapeHtml(r.uid) + "</td><td>" +
          escapeHtml(r.type) + "</td><td>" + escapeHtml(r.mmd || "--") + "</td><td>" +
          escapeHtml(r.datetime) + "</td><td>" + fmtNum(r.price) + "</td><td>" +
          fmtNum(r.amount, 0) + "</td><td>" + fmtNum(r.fee) + "</td><td>" +
          escapeHtml(String(r.info || "--").substring(0, 60)) + "</td></tr>";
      }
      $("#bt-orders-tbody").html(html);
    });
  }

  function loadEquityChart(taskId) {
    $.getJSON("/backtest_task/equity_chart/" + taskId, function (d) {
      if (!d || !d.ok) {
        $("#bt-equity-chart").html(
          '<div style="padding:40px;text-align:center;color:#999">' +
          escapeHtml(d && d.msg ? d.msg : "资金曲线加载失败") + "</div>"
        );
        return;
      }
      if (!equityChart) {
        equityChart = echarts.init(document.getElementById("bt-equity-chart"));
        window.addEventListener("resize", function () {
          if (equityChart) equityChart.resize();
        });
      }
      equityChart.clear();
      equityChart.setOption(d.options);
    });
  }

  function initKlineSelector(t) {
    var codes = t.codes || [];
    var freqs = t.frequencys || [];
    $("#bt-kline-code").html(
      codes
        .map(function (c) {
          return '<option value="' + escapeHtml(c) + '">' + escapeHtml(c) + "</option>";
        })
        .join("")
    );
    $("#bt-kline-freq").html(
      freqs
        .map(function (f) {
          return '<option value="' + escapeHtml(f) + '">' + escapeHtml(f) + "</option>";
        })
        .join("")
    );
    $("#bt-kline-frame").hide().attr("src", "");
  }

  function showKline() {
    if (!currentResultTask) return;
    var code = $("#bt-kline-code").val();
    var freq = $("#bt-kline-freq").val();
    if (!code || !freq) return;
    var frame = $("#bt-kline-frame");
    frame.attr("src", "/backtest_task/kline/" + currentResultTask + "/" + code + "/" + freq);
    frame.show();
    layer.msg("K线图加载中（首次约需数秒）", { time: 1500 });
  }

  // ---------------------------------------------------------------
  // 初始化
  // ---------------------------------------------------------------
  $(function () {
    // layui 组件渲染
    if (window.layui) {
      layui.use(["form", "element", "layer", "laydate"], function () {
        var form = layui.form;
        layui.element.render();
        form.render();
        var laydate = layui.laydate;
        laydate.render({ elem: "#bt-f-start", format: "yyyy-MM-dd" });
        laydate.render({ elem: "#bt-f-end", format: "yyyy-MM-dd" });

        form.on("select(btFStrategy)", function () { onStrategyChange(); });
        form.on("select(btFMarket)", function () { renderFreqOptions(); });
        var applyClPreset = bindClPreset();
        form.on("select(btFClPreset)", function () { applyClPreset(); });
        applyClPreset();

        // Tab 点击事件（用 element 的 tab 事件同步轮询状态）
        layui.element.on("tab(btTaskTab)", function () {
          if (this.index === 0) ensurePolling();
        });
      });
    }

    loadStrategys();
    renderFreqOptions();
    bindCodesSuggest();
    bindQuickDates();
    loadTasks();
    ensurePolling();

    $("#bt-btn-refresh").on("click", function () {
      loadTasks();
      ensurePolling();
    });
    $("#bt-btn-goto-add").on("click", function () { switchTab(1); });
    $("#bt-btn-submit-add").on("click", submitAdd);

    // 列表操作（事件委托）
    $("#bt-task-tbody").on("click", "span[data-op]", function () {
      var op = $(this).data("op");
      var id = $(this).data("id");
      if (op === "result") opResult(id);
      else if (op === "cancel") opCancel(id);
      else if (op === "rerun") opRerun(id);
      else if (op === "del") opDel(id);
    });

    // 结果分析
    $("#bt-result-back").on("click", function () { switchTab(0); });
    $("#bt-pos-filter-btn").on("click", function () {
      posPage.page = 1;
      posPage.code = $("#bt-pos-code-filter").val().trim();
      if (currentResultTask) loadPositions(currentResultTask);
    });
    $("#bt-pos-pager").on("click", "span[data-page]", function () {
      var p = Number($(this).data("page"));
      if (p < 1 || ($(this).hasClass("bt-page-disabled") && p >= 1 && $(this).text() === "‹")) return;
      if ($(this).hasClass("bt-page-disabled")) return;
      posPage.page = p;
      if (currentResultTask) loadPositions(currentResultTask);
    });
    $("#bt-orders-fold").on("click", function () {
      var body = $("#bt-orders-body");
      var open = body.is(":visible");
      body.toggle();
      $(this).toggleClass("bt-fold-open", !open);
    });
    $("#bt-kline-btn").on("click", showKline);
  });
})();
