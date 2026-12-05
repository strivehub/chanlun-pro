/* 缠论计算缓存管理页 */
layui.use(["element"], function () {
  var layer = layui.layer;

  function esc(s) {
    return $("<div>").text(s == null ? "" : String(s)).html();
  }

  function failMsg(d, def) {
    return (d && d.msg) || def || "操作失败";
  }

  /* ---------- 总览状态 + 预热开关 ---------- */
  var pollWarmupOn = false;
  function refreshStatus() {
    $.getJSON("/clcalc/status", function (d) {
      if (!d.ok) {
        $("#cc-status").text(failMsg(d));
        $("#cc-btn-poll-warmup").addClass("layui-btn-disabled");
        return;
      }
      pollWarmupOn = !!d.poll_warmup;
      $("#cc-status").html(
        "缓存条目 <b>" + d.cache_count + "</b>　增量模式 <b>" + d.incr_count +
        "</b>　已降级 <b style='color:#ff5722'>" + d.degraded_count + "</b>　" +
        "近期审计 FAIL <b style='color:#ffb800'>" + d.audit_fail_count + "</b>"
      );
      renderPollBtn();
    });
  }
  function renderPollBtn() {
    var btn = $("#cc-btn-poll-warmup");
    btn.text("盘中预热：" + (pollWarmupOn ? "已开启" : "未开启"));
    btn.toggleClass("layui-btn-warm", !pollWarmupOn);
    btn.toggleClass("layui-btn-normal", pollWarmupOn);
  }
  $("#cc-btn-poll-warmup").on("click", function () {
    if ($(this).hasClass("layui-btn-disabled")) return;
    var next = !pollWarmupOn;
    $.post("/clcalc/poll_warmup_switch", { enabled: next ? "1" : "0" }, function (d) {
      if (d.ok) {
        layer.msg(next ? "盘中预热已开启（交易日盘中每5分钟）" : "盘中预热已关闭");
        refreshStatus();
      } else {
        layer.msg(failMsg(d));
      }
    });
  });

  /* ---------- Tab1 监控列表 ---------- */
  function refreshWatchlist() {
    $.getJSON("/clcalc/watchlist", function (d) {
      if (d.code !== 0) {
        $("#cc-wl-tbody").html(
          "<tr><td colspan='6' class='cc-empty'>" + esc(failMsg(d)) + "</td></tr>"
        );
        return;
      }
      var rows = d.data || [];
      if (!rows.length) {
        $("#cc-wl-tbody").html(
          "<tr><td colspan='6' class='cc-empty'>暂无监控标的，请在上方添加</td></tr>"
        );
        return;
      }
      var html = "";
      $.each(rows, function (_i, w) {
        var on = w.enabled == 1;
        html +=
          "<tr data-market='" + esc(w.market) + "' data-code='" + esc(w.code) + "'>" +
          "<td>" + esc(w.market) + "</td>" +
          "<td>" + esc(w.code) + "</td>" +
          "<td>" + esc((w.frequencys || []).join(",")) + "</td>" +
          "<td>" + esc(w.memo || "") + "</td>" +
          "<td><span class='cc-tag " + (on ? "cc-tag-ok" : "cc-tag-gray") + "'>" +
          (on ? "启用" : "停用") + "</span></td>" +
          "<td>" +
          "<button class='layui-btn layui-btn-xs cc-wl-toggle'>" + (on ? "停用" : "启用") + "</button> " +
          "<button class='layui-btn layui-btn-xs layui-btn-danger cc-wl-del'>删除</button>" +
          "</td></tr>";
      });
      $("#cc-wl-tbody").html(html);
    });
  }
  $("#cc-btn-wl-add").on("click", function () {
    var market = $("#cc-wl-market").val().trim();
    var code = $("#cc-wl-code").val().trim();
    var freqs = $("#cc-wl-freqs").val().trim();
    var memo = $("#cc-wl-memo").val().trim();
    if (!market || !code || !freqs) {
      layer.msg("请填写市场、代码与周期");
      return;
    }
    $.post(
      "/clcalc/watchlist_add",
      { market: market, code: code, frequencys: freqs, memo: memo },
      function (d) {
        if (d.ok) {
          layer.msg("已添加");
          refreshWatchlist();
        } else {
          layer.msg(failMsg(d));
        }
      }
    );
  });
  $("#cc-wl-tbody").on("click", ".cc-wl-del", function () {
    var tr = $(this).closest("tr");
    $.post(
      "/clcalc/watchlist_del",
      { market: tr.data("market"), code: tr.data("code") },
      function (d) {
        if (d.ok) {
          layer.msg("已删除");
          refreshWatchlist();
        } else {
          layer.msg(failMsg(d));
        }
      }
    );
  });
  $("#cc-wl-tbody").on("click", ".cc-wl-toggle", function () {
    var tr = $(this).closest("tr");
    var next = $(this).text() === "启用" ? "1" : "0";
    $.post(
      "/clcalc/watchlist_enable",
      { market: tr.data("market"), code: tr.data("code"), enabled: next },
      function (d) {
        if (d.ok) refreshWatchlist();
        else layer.msg(failMsg(d));
      }
    );
  });

  /* ---------- Tab2 缓存状态 ---------- */
  function fmtSummary(s) {
    try {
      var o = JSON.parse(s);
      return "K" + o.klines + " 笔" + o.bis + " 段" + o.xds +
        " 中枢" + (o.bi_zss + o.xd_zss) + " 买卖点" + (o.bi_mmds + o.xd_mmds);
    } catch (e) {
      return s || "";
    }
  }
  function refreshCaches() {
    $.getJSON("/clcalc/caches", { code: $("#cc-cache-code").val().trim() }, function (d) {
      if (!d.ok) {
        $("#cc-cache-tbody").html(
          "<tr><td colspan='9' class='cc-empty'>" + esc(failMsg(d)) + "</td></tr>"
        );
        return;
      }
      var rows = d.caches || [];
      if (!rows.length) {
        $("#cc-cache-tbody").html(
          "<tr><td colspan='9' class='cc-empty'>暂无缓存（查询或 17:01 锚点后生成）</td></tr>"
        );
        return;
      }
      var html = "";
      $.each(rows, function (_i, c) {
        var modeTag = c.calc_mode === "incr"
          ? "<span class='cc-tag cc-tag-ok'>incr</span>"
          : "<span class='cc-tag cc-tag-gray'>full</span>";
        var degraded = c.degraded == 1
          ? "<span class='cc-tag cc-tag-danger'>已降级</span>"
          : "<span class='cc-tag cc-tag-ok'>正常</span>";
        html +=
          "<tr data-market='" + esc(c.market) + "' data-code='" + esc(c.code) +
          "' data-freq='" + esc(c.frequency) + "' data-ch='" + esc(c.config_hash) + "'>" +
          "<td>" + esc(c.market) + "</td>" +
          "<td>" + esc(c.code) + "</td>" +
          "<td>" + esc(c.frequency) + "</td>" +
          "<td>" + modeTag + "</td>" +
          "<td>" + esc(fmtSummary(c.struct_summary)) + "</td>" +
          "<td>" + c.consecutive_fail + "</td>" +
          "<td>" + degraded + "</td>" +
          "<td>" + esc(c.created_at || c.updated_at || "") + "</td>" +
          "<td>" +
          "<button class='layui-btn layui-btn-xs cc-cache-recalc'>全量重算</button> " +
          "<button class='layui-btn layui-btn-xs layui-btn-warm cc-cache-invalidate'>失效</button>" +
          "</td></tr>";
      });
      $("#cc-cache-tbody").html(html);
    });
  }
  $("#cc-btn-cache-query").on("click", refreshCaches);
  $("#cc-cache-tbody").on("click", ".cc-cache-recalc", function () {
    var tr = $(this).closest("tr");
    var btn = $(this);
    var loadingHandle = window.BullLoading
      ? window.BullLoading.show("计算中…")
      : null;
    btn.attr("disabled", true).text("计算中…");
    function closeLoading() {
      if (loadingHandle) window.BullLoading.hide(loadingHandle);
      btn.attr("disabled", false).text("全量重算");
    }
    $.post(
      "/clcalc/cache_full_recalc",
      {
        market: tr.data("market"),
        code: tr.data("code"),
        frequency: tr.data("freq"),
      },
      function (d) {
        closeLoading();
        layer.msg(d.ok ? "完成：" + d.msg : failMsg(d));
        refreshCaches();
        refreshStatus();
      }
    ).fail(function () {
      closeLoading();
      layer.msg("全量重算失败，请检查服务是否正常");
    });
  });
  $("#cc-cache-tbody").on("click", ".cc-cache-invalidate", function () {
    var tr = $(this).closest("tr");
    $.post(
      "/clcalc/cache_invalidate",
      {
        market: tr.data("market"),
        code: tr.data("code"),
        frequency: tr.data("freq"),
        config_hash: tr.data("ch"),
      },
      function (d) {
        layer.msg(d.ok ? "已失效，下次查询将全量重建" : failMsg(d));
        refreshCaches();
        refreshStatus();
      }
    );
  });

  /* ---------- Tab3 计算审计 ---------- */
  function refreshAudits() {
    $.getJSON(
      "/clcalc/audits",
      {
        code: $("#cc-audit-code").val().trim(),
        check_type: $("#cc-audit-type").val(),
      },
      function (d) {
        if (!d.ok) {
          $("#cc-audit-tbody").html(
            "<tr><td colspan='8' class='cc-empty'>" + esc(failMsg(d)) + "</td></tr>"
          );
          return;
        }
        var rows = d.audits || [];
        if (!rows.length) {
          $("#cc-audit-tbody").html(
            "<tr><td colspan='8' class='cc-empty'>暂无记录</td></tr>"
          );
          return;
        }
        var html = "";
        $.each(rows, function (_i, a) {
          var resTag = a.result === "PASS"
            ? "<span class='cc-tag cc-tag-ok'>PASS</span>"
            : "<span class='cc-tag cc-tag-danger'>FAIL</span>";
          html +=
            "<tr>" +
            "<td>" + a.id + "</td>" +
            "<td>" + esc(a.code) + "</td>" +
            "<td>" + esc(a.frequency) + "</td>" +
            "<td>" + esc(a.check_type) + "</td>" +
            "<td>" + resTag + "</td>" +
            "<td>" + esc(a.action || "") + "</td>" +
            "<td><span class='cc-detail' title='" + esc(a.detail || "") + "'>" +
            esc(a.detail || "") + "</span></td>" +
            "<td>" + esc(a.created_at || "") + "</td>" +
            "</tr>";
        });
        $("#cc-audit-tbody").html(html);
      }
    );
  }
  $("#cc-btn-audit-query").on("click", refreshAudits);

  /* ---------- 刷新 ---------- */
  function refreshAll() {
    refreshStatus();
    refreshWatchlist();
    refreshCaches();
    refreshAudits();
  }
  $("#cc-btn-refresh").on("click", refreshAll);
  refreshAll();
});
