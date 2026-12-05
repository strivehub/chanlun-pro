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

      // 实时进度信息（数据同步/回测进行中的当前动作；完成后显示结果/警告标注）
      var msgTip = "";
      if (t.progress_msg) {
        msgTip =
          '<span class="bt-progress-msg" title="' +
          escapeHtml(t.progress_msg) +
          '">' +
          escapeHtml(t.progress_msg) +
          "</span>";
      }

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
        "<td>" + badge + msgTip + errTip + "</td>" +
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
    applyStrategyFreqs(info);
    renderStrategyDoc(info);
  }

  // 按策略周期需求自动勾选周期：
  // - freqs_required（如 a_d_mmd 的 w+d）：清空其它勾选，只勾必需周期；
  //   记住改动前的用户选择，切到其它策略时恢复，避免 w+d 残留到下一策略
  // - freqs_min：保证勾选数量达到下限（补勾较小的周期项）
  var _freqsAutoApplied = false;
  var _freqsBeforeAuto = null;
  function applyStrategyFreqs(info) {
    if (!info) return;
    var required = info.freqs_required;
    var min = info.freqs_min || 1;
    if (required && required.length) {
      var marketOk = true;
      for (var i = 0; i < required.length; i++) {
        if (MARKET_FREQS[$("#bt-f-market").val()].indexOf(required[i]) < 0) {
          marketOk = false;
          break;
        }
      }
      if (marketOk) {
        if (!_freqsAutoApplied) {
          _freqsBeforeAuto = selectedFreqs();
          _freqsAutoApplied = true;
        }
        $('input[name="bt-freq"]').each(function () {
          this.checked = required.indexOf($(this).val()) >= 0;
        });
      }
    } else {
      if (_freqsAutoApplied) {
        // 恢复自动勾选前的用户选择（周期项可能因切换市场已不存在，需过滤）
        var restore = _freqsBeforeAuto || [];
        $('input[name="bt-freq"]').each(function () {
          this.checked = restore.indexOf($(this).val()) >= 0;
        });
        _freqsAutoApplied = false;
        _freqsBeforeAuto = null;
      }
      if (selectedFreqs().length < min) {
        // 补勾周期项直至满足下限（MARKET_FREQS 顺序由大到小，逐个补勾）
        $('input[name="bt-freq"]').each(function () {
          if (selectedFreqs().length >= min) return;
          this.checked = true;
        });
      }
    }
    if (layui && layui.form) layui.form.render("checkbox");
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
    var loadingHandle = window.BullLoading
      ? window.BullLoading.show("K线图加载中…")
      : null;
    if (!loadingHandle) {
      layer.msg("K线图加载中（首次约需数秒）", { time: 1500 });
    }
    function closeLoading() {
      if (loadingHandle) {
        window.BullLoading.hide(loadingHandle);
        loadingHandle = null;
      }
    }
    frame.off("load.bullLoading").one("load.bullLoading", closeLoading);
    setTimeout(closeLoading, 15000);
    frame.attr("src", "/backtest_task/kline/" + currentResultTask + "/" + code + "/" + freq);
    frame.show();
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

  // ---------------------------------------------------------------
  // 策略说明文档（内容依据 src/chanlun/strategy/*.py 源码逐一梳理）
  // ---------------------------------------------------------------
  var GLOSSARY_HTML =
    '<div class="bt-sd-toggle"><details><summary>通用术语说明（点击展开）</summary>' +
    "<ul class='bt-sd-list'>" +
    "<li><b>笔(bi)</b>：相邻的顶底分型连线，最小级别的走势单元，至少5根缠论K线</li>" +
    "<li><b>线段(xd)</b>：至少3笔构成、方向一致的走势段落</li>" +
    "<li><b>中枢(zs)</b>：至少3段次级别走势重叠的价格区间，zg为上沿、zd为下沿</li>" +
    "<li><b>一类买卖点(1buy/1sell)</b>：趋势背驰产生。例：股价两段下跌各含一个中枢，第二段跌幅未创新低且MACD绿柱明显缩短（下跌动能衰竭），即一买</li>" +
    "<li><b>二类买卖点(2buy/2sell)</b>：一买后次级别回调不创新低的确认点。例：一买反弹后回踩，低点高于前低——更安全的进场点</li>" +
    "<li><b>三类买卖点(3buy/3sell)</b>：中枢突破后回踩不回中枢。例：向上离开中枢后回调，低点不跌回中枢内——最强趋势确认点</li>" +
    "<li><b>背驰(bc)</b>：同向走势力度衰减（比较MACD面积/黄白线高度），分盘整背驰(pz)与趋势背驰(qs)</li>" +
    "<li><b>笔停顿</b>：笔结束分型后出现反向确认K线，确认笔大概率结束</li>" +
    "</ul></details></div>";

  var STRATEGY_DOCS = {
    a_single_all_mmd: {
      head: "所有笔买卖点信号全部触发的基础测试策略",
      freq: "单周期（推荐 d）",
      open: [
        "需要 笔+笔中枢+线段+线段中枢 结构齐全",
        "触发全部笔买卖点（1/2/3类+类3），各买点附加位置条件（如1买须在走势中枢下方、3买须在中枢中轴上方、类3买须中枢振幅大于30%）",
        "线段背驰震荡也可开仓（线段背驰+末笔与线段方向相反时搏中枢回归）",
        "对应中枢需MACD黄白线回抽零轴，且笔有停顿"
      ],
      close: [
        "止损：开仓笔的极值点",
        "中枢上方出现1/2类卖点；3买后出现笔背驰",
        "线段三卖且次笔不创新高；线段背驰且次笔不创新高",
        "小转大：笔角度45度以上内部MACD背驰、或验证分型出现"
      ],
      usage: "适合先无差别统计各买卖点的基础胜率与盈亏比，再针对性优化某类买点"
    },
    a_3mmd: {
      head: "只做三类买卖点的双级别策略（参考知乎专栏文章）",
      freq: "双周期：高级别+低级别（推荐 d + 30m）",
      open: [
        "中枢条件一：必须是本级别第一/唯一中枢（段内仅一个中枢，或标准中枢不连续同向）",
        "中枢条件二：对称中枢，振幅35%以上",
        "中枢条件三：中枢内笔数不超过7笔，且MACD黄白线回抽零轴",
        "买点：本级别笔出现3类买卖点，且 笔停顿/强停顿/验证分型/低级别盘整或趋势背驰 之一确认",
        "中枢未定型时：突破中枢后出现力度2以上的强势反向分型，做类3买(l3buy/l3sell)",
        "前置过滤：之前的反向笔/段不能有背驰"
      ],
      close: [
        "笔角度大于50度且价格跌破MA5（走势加速结束）",
        "次级别盘整/趋势背驰 + 高级别笔停顿",
        "高级别验证分型；高级别笔背驰",
        "低级别出现1/2类反向买卖点"
      ],
      eg: "3买举例：股价在10~12元横盘2个月形成中枢，某天放量突破12.5元，随后回调至12.2元不再回到中枢内——12.2附近即三买"
    },
    a_d_mmd: {
      head: "周线看结构、日线找买点的A股波段策略",
      freq: "必须 w + d 双周期（周线取环境信息，日线找买卖点）",
      open: [
        "日线当前为已完成的向下笔，且该笔出现买点（1/2/3类等）",
        "当日收阳（收盘高于昨收）且放量（成交量大于昨日）——买点被市场确认",
        "当日非涨停（涨停不追）",
        "同时记录周线环境（周笔方向、MA、MACD）与上证指数环境数据",
        "止损：买点K线的最低价"
      ],
      close: [
        "跳空低开直接止损平仓；跌停后若跌破跌停价平仓",
        "移动止损：收盘跌破昨日最低价",
        "阴线跌破MA5 / MA10 / MA20（曾站上过该均线才触发）",
        "利润分档止盈：从开仓后最高价回调5%/10%/15%/20%/30%/50%分档离场",
        "向上笔出现卖点或盘整/趋势背驰+笔停顿，卖出"
      ]
    },
    a_xd_trade_model: {
      head: "日线线段转折的多周期线段交易模型",
      freq: "必须 d + 30m + 5m 三周期",
      open: [
        "先筛选：日线最后线段向下、有线段买点(1/2/3买)或盘整背驰的标的进入候选池",
        "日线向下笔完成，且价格突破该笔结束分型高点（转折确认）",
        "该笔距离所属线段不超过4笔（太远可能随时结束）",
        "日线笔内结构饱满：30m至少1段 或 5m至少5段",
        "30m线段3段以上后，等5m出现第一次三买或第一次一买才入场"
      ],
      close: ["线段终结/买点失效离场（见策略源码 close 逻辑）"],
      eg: "举例：日线从20元跌到14元形成向下线段并出现盘整背驰；日线笔14.2~15.9完成，价格站上16.1（笔结束分型高点），此时5分钟图第一次出现三买——按模型在5m三买处入场，搏日线线段向上转折"
    },
    xd_mmd: {
      head: "线段级别买卖点策略",
      freq: "单周期（推荐 w 或 d）",
      open: [
        "最后线段出现买点（1/2/3类）",
        "线段+末笔出现转折迹象：线段向上时末笔高点低于前笔高点（线段向下反之）",
        "末笔有停顿",
        "止损10%（与线段极值取近者）"
      ],
      close: [
        "止损价触发",
        "建仓后反向笔出现1/2类买卖点",
        "反向线段可能终结（后笔不破前笔高低）",
        "反向线段完成且出现买卖点或背驰，清仓"
      ]
    },
    bc: {
      head: "笔和线段双级别背驰共振策略（单周期）",
      freq: "单周期；注意：日线级别至少需要3年以上的窗口才能长出线段中枢，窗口太短会全程无信号",
      open: [
        "结构齐全：笔+笔中枢+线段+线段中枢",
        "共振条件：最后线段与末笔同方向、同终点",
        "线段有背驰（盘整pz或趋势qs）且笔也有背驰，同时笔有停顿",
        "按线段方向生成信号：down_pz_bc_buy / down_qs_bc_buy / up_pz_bc_sell / up_qs_bc_sell",
        "止损10%（与笔极值取近者）"
      ],
      close: [
        "止损价触发即离场",
        "持仓方向的反向线段出现：线段与笔背驰共振+笔停顿，清仓"
      ],
      eg: "背驰举例：股价从18元跌到12元（第一段，MACD绿柱总面积大），反弹到14元构筑中枢后再跌到11.5元——虽然价格新低，但这一段MACD绿柱面积明显小于第一段、DIF不再新低，即下跌力度衰竭=背驰"
    },
    zs_tupo: {
      head: "中枢突破策略（仿B站视频，适合日线及以上大周期）",
      freq: "双周期：推荐 d + 30m（低级别看线段中枢，高级别数天数）",
      open: [
        "低级别最后线段属于最后线段中枢",
        "中枢震荡时间在 14~80 个交易日",
        "进入中枢前的趋势涨跌幅在 30%~100%（有趋势可突破）",
        "EMA(10/20/50) 多头（做多）或空头（做空）排列",
        "突破中枢方向开仓，止损5%"
      ],
      close: ["止损触发或到达目标位（见策略源码）"]
    },
    last_zs_3mmd: {
      head: "基于最后一个笔中枢的三类买卖点策略",
      freq: "单周期",
      open: [
        "需要6笔以上、2个以上笔中枢、线段存在",
        "最后一个笔中枢已完成且振幅大于30%",
        "l3buy：3买后出现力度5以上的强底分型，且价格站上分型高点、分型值高于中枢zd",
        "l3sell：3卖后出现力度5以上的强顶分型，价格跌破分型低点",
        "三买/三卖主信号：最后完成笔的低点高于中枢zg（三买）或高点低于中枢zd（三卖），并用线段方向过滤",
        "止损：笔结束点"
      ],
      close: ["止损触发、反向买卖点出现（见策略源码）"]
    },
    multiple_zs_mmds: {
      head: "多类型中枢计算的策略：要求所配置的多种中枢同时给出买卖点",
      freq: "单周期",
      open: [
        "末笔在所有配置的中枢类型上同时出现买卖点（买卖点交集）",
        "笔停顿；对应中枢MACD回抽零轴",
        "止损：笔结束分型顶底"
      ],
      close: ["任一计算中枢出现买卖点或背驰即退出"]
    },
    son_level_1mmd: {
      head: "高级别信号 + 次级别一/二类买卖点共振",
      freq: "多周期：第一个为高级别，其余为低级别（推荐 d + 30m）",
      open: [
        "高级别末笔出现买卖点或背驰，且当前K线距笔结束分型不超过3根缠论K线",
        "高级别笔停顿",
        "低级别在高级别笔结束分型时间段内出现1/2类买卖点",
        "止损10%"
      ],
      close: ["高级别反向信号+低级别1/2类买卖点共振离场；止损触发"]
    },
    zsd_xd_bi_1mmd: {
      head: "走势段、线段、笔三层结构共振的一类买卖点策略",
      freq: "单周期",
      open: [
        "走势段(zsd)3个以上，最后走势段出现背驰或买卖点",
        "走势段、线段、笔三者方向一致",
        "线段或笔出现1/2类买卖点",
        "末笔停顿",
        "止损：笔极值"
      ],
      close: ["反向结构共振（同开仓逻辑反向）离场；止损触发"],
      eg: "举例：周线级别走势段向下尾端出现趋势背驰，其中日线线段向下且有一买迹象，30分钟笔向下出现一买——三层同时向下衰竭时入场做多"
    },
    custom_level_mla: {
      head: "低级别K线合成高级别的多级别分析策略（默认5分钟合成）",
      freq: "单周期（内部用 KlinesGenerator 把低周期合成为高级别）",
      open: [
        "合成的高级别笔出现买卖点或盘整/趋势背驰",
        "对应中枢MACD回抽零轴",
        "多级别分析：低级别出现盘整或趋势背驰",
        "低级别笔停顿",
        "止损：合成级别笔结束分型顶底"
      ],
      close: ["反向笔低级别盘整/趋势背驰离场；止损触发"]
    },
    futures_xd_mmd: {
      head: "期货线段买卖点（高级别买卖点 + 低级别形态背驰确认）",
      freq: "双周期：高级别 + 低级别",
      open: [
        "高级别最后线段出现买卖点",
        "低级别末笔停顿",
        "低级别在高级别线段内包含的线段3段以上",
        "低级别按 11/9/7/5/3 笔数重组形态（三笔形态/类趋势/盘整/趋势）判断出背驰",
        "止损3%"
      ],
      close: ["止损触发、反向形态背驰离场（见策略源码）"]
    },
    futures_xd_zs: {
      head: "期货中枢操作法（在形成中的线段中枢上下沿做震荡）",
      freq: "单周期",
      open: [
        "最后线段中枢未完成（仍在构筑中）",
        "做多：价格在中枢下方、向下线段完成、末笔不创新低且笔停顿",
        "做空：价格在中枢上方、向上线段完成、末笔不创新高且笔停顿",
        "止损3%"
      ],
      close: ["见好就收：反向买卖点/背驰离场（见策略源码）"]
    },
    demo: {
      head: "策略编写示例模板（可基于此编写自定义策略）",
      freq: "单周期",
      open: [
        "末笔出现买卖点且笔停顿",
        "买点需价格确认：买入时价格须高于笔结束前倒数第二根缠论K线高点",
        "止损：笔结束分型内前一根缠论K线的极值"
      ],
      close: [
        "止损价触发",
        "建仓后的反向笔出现买卖点或背驰，清仓"
      ]
    }
  };

  function renderStrategyDoc(info) {
    var $box = $("#bt-strategy-doc");
    if (!info || !STRATEGY_DOCS[info.id]) {
      $box.html('<div class="bt-sd-title">策略说明</div><div>暂无说明</div>');
      return;
    }
    var d = STRATEGY_DOCS[info.id];
    var html =
      '<div class="bt-sd-title">' + escapeHtml(info.id + " | " + info.name) + "</div>";
    html += '<div class="bt-sd-pos">' + escapeHtml(d.head) + "</div>";
    html += '<div class="bt-sd-sec">周要求</div><div>' + escapeHtml(d.freq) + "</div>";
    html += '<div class="bt-sd-sec">开仓条件</div><ul class="bt-sd-list">';
    for (var i = 0; i < d.open.length; i++) html += "<li>" + escapeHtml(d.open[i]) + "</li>";
    html += "</ul>";
    html += '<div class="bt-sd-sec">平仓条件</div><ul class="bt-sd-list">';
    for (var j = 0; j < d.close.length; j++) html += "<li>" + escapeHtml(d.close[j]) + "</li>";
    html += "</ul>";
    if (d.eg) {
      html += '<div class="bt-sd-sec">举例说明</div><div class="bt-sd-eg">' + escapeHtml(d.eg) + "</div>";
    }
    if (d.usage) {
      html += '<div class="bt-sd-sec">适用建议</div><div>' + escapeHtml(d.usage) + "</div>";
    }
    html += GLOSSARY_HTML;
    $box.html(html);
  }

})();
