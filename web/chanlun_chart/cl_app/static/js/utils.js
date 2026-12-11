var Utils = (function () {
  var THS_BAR_VISIBLE_KEY = "ths_bar_visible";
  var FIXBAR_POS_KEY = "zx_fixbar_pos";
  var DRAWER_BREAKPOINT = 1024; // ≤1023px 右侧栏转覆盖式抽屉

  // 抽屉模式：窄屏（手机横屏/平板竖屏）下侧栏不再占用横向布局
  function is_drawer_mode() {
    return window.matchMedia("(max-width: " + (DRAWER_BREAKPOINT - 1) + "px)").matches;
  }

  function drawer_open() {
    return $("body").hasClass("zx-drawer-open");
  }

  // 打开/关闭抽屉（含遮罩），并触发自选表格布局重算
  function toggle_drawer(open) {
    var $body = $("body");
    var willOpen = typeof open === "boolean" ? open : !drawer_open();
    $body.toggleClass("zx-drawer-open", willOpen);
    if (willOpen) {
      if (!$("#zx-drawer-shade").length) {
        $body.append('<div id="zx-drawer-shade" class="zx-drawer-shade"></div>');
      }
      $("#zx-drawer-shade").off("click").on("click", function () {
        toggle_drawer(false);
      });
      setTimeout(function () {
        if (window.ZiXuan && ZiXuan.refresh_zx_layout) {
          ZiXuan.refresh_zx_layout();
        }
      }, 300);
    }
  }

  // 初始进入/跨断点时的形态迁移（抽屉 ↔ 固定侧栏）
  function apply_layout_mode() {
    var $body = $("body");
    if (is_drawer_mode()) {
      // 抽屉模式：CSS 断点已使 #chart_menu transform 移出屏外 + 图表全宽，
      // 这里只做标记（不做 hide/show，菜单须保持可见供 transform 控制）
      if (!$body.hasClass("zx-drawer-mode")) {
        $body.addClass("zx-drawer-mode");
        $body.removeClass("zx-menu-hidden");
        toggle_drawer(false);
      }
    } else {
      if ($body.hasClass("zx-drawer-mode")) {
        // 从抽屉切回固定侧栏：清抽屉痕迹，恢复展开
        toggle_drawer(false);
        $body.removeClass("zx-drawer-mode zx-drawer-open");
        $("#zx-drawer-shade").remove();
        setTimeout(function () {
          if (window.ZiXuan && ZiXuan.refresh_zx_layout) {
            ZiXuan.refresh_zx_layout();
          }
        }, 50);
      }
    }
  }

  // 弹窗自适应：桌面原值原样返回，窄屏收缩为视口内（layer.open area 用）
  function fit_area(area) {
    if (!is_drawer_mode()) return area;
    return ["calc(100vw - 24px)", area[1] || "80vh"];
  }

  var drawerResizeTimer;
  $(window).on("resize", function () {
    clearTimeout(drawerResizeTimer);
    drawerResizeTimer = setTimeout(apply_layout_mode, 200);
  });

  // 同花顺底部条默认显示
  function ths_bar_visible() {
    var value = Utils.get_local_data(THS_BAR_VISIBLE_KEY);
    return value === undefined ? true : !!value;
  }

  function apply_ths_bar_visible() {
    $("#ths-floating-bar").toggle(ths_bar_visible());
  }

  function sync_ths_bar_button() {
    var $btn = $('.layui-fixbar li[lay-type="ths_bar"]');
    if (!$btn.length) {
      return;
    }
    var visible = ths_bar_visible();
    $btn
      .toggleClass("layui-icon-eye", visible)
      .toggleClass("layui-icon-eye-invisible", !visible)
      .attr("title", visible ? "隐藏同花顺底部条" : "显示同花顺底部条");
  }

  function toggle_ths_bar() {
    Utils.set_local_data(THS_BAR_VISIBLE_KEY, !ths_bar_visible());
    apply_ths_bar_visible();
    sync_ths_bar_button();
  }

  function get_saved_fixbar_pos() {
    try {
      var raw = localStorage.getItem(FIXBAR_POS_KEY);
      if (!raw) return null;
      var pos = JSON.parse(raw);
      if (typeof pos.left === "number" && typeof pos.top === "number") {
        return pos;
      }
    } catch (e) {}
    return null;
  }

  function set_fixbar_pos(left, top) {
    var bar = document.querySelector(".layui-fixbar");
    if (!bar) return;
    var maxLeft = Math.max(0, window.innerWidth - bar.offsetWidth);
    var maxTop = Math.max(0, window.innerHeight - bar.offsetHeight);
    left = Math.max(0, Math.min(left, maxLeft));
    top = Math.max(0, Math.min(top, maxTop));
    bar.style.left = left + "px";
    bar.style.top = top + "px";
    bar.style.right = "auto";
    bar.style.bottom = "auto";
  }

  function init_fixbar_drag() {
    var bar = document.querySelector(".layui-fixbar");
    if (!bar) {
      setTimeout(init_fixbar_drag, 50);
      return;
    }
    if (bar.getAttribute("data-zx-drag-bound")) return;
    bar.setAttribute("data-zx-drag-bound", "1");

    var saved = get_saved_fixbar_pos();
    if (saved) set_fixbar_pos(saved.left, saved.top);

    var drag = null;
    var suppressClick = false;

    bar.addEventListener("pointerdown", function (e) {
      if (e.button !== undefined && e.button !== 0) return;
      var rect = bar.getBoundingClientRect();
      drag = {
        startX: e.clientX,
        startY: e.clientY,
        left: rect.left,
        top: rect.top,
        moved: false,
        pointerId: e.pointerId,
      };
    });

    bar.addEventListener("pointermove", function (e) {
      if (!drag) return;
      var dx = e.clientX - drag.startX;
      var dy = e.clientY - drag.startY;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
      if (!drag.moved) {
        drag.moved = true;
        bar.classList.add("zx-dragging");
        try {
          bar.setPointerCapture(e.pointerId);
        } catch (err) {}
      }
      e.preventDefault();
      set_fixbar_pos(drag.left + dx, drag.top + dy);
    });

    function end_drag(e) {
      if (!drag) return;
      bar.classList.remove("zx-dragging");
      if (drag.moved) {
        var rect = bar.getBoundingClientRect();
        try {
          localStorage.setItem(
            FIXBAR_POS_KEY,
            JSON.stringify({ left: rect.left, top: rect.top })
          );
        } catch (err) {}
        suppressClick = true;
        setTimeout(function () {
          suppressClick = false;
        }, 0);
      }
      try {
        bar.releasePointerCapture(drag.pointerId);
      } catch (err) {}
      drag = null;
    }

    bar.addEventListener("pointerup", end_drag);
    bar.addEventListener("pointercancel", end_drag);
    bar.addEventListener(
      "click",
      function (e) {
        if (!suppressClick) return;
        e.preventDefault();
        e.stopPropagation();
      },
      true
    );

    window.addEventListener("resize", function () {
      var pos = get_saved_fixbar_pos();
      if (pos) set_fixbar_pos(pos.left, pos.top);
    });
  }

  return {
    apply_ths_bar_visible: apply_ths_bar_visible,
    // 移动端/窄屏（≤1023px）抽屉模式：右侧栏覆盖式抽屉
    is_drawer_mode: function () {
      return is_drawer_mode();
    },
    toggle_drawer: toggle_drawer,
    apply_layout_mode: function () {
      apply_layout_mode();
    },
    // layer.open area 自适应：窄屏宽度收缩为 calc(100vw - 24px)，桌面原值
    fit_area: fit_area,
    // AI 任务轮询：后端 /ai/* 已任务化，提交返回 task_id 后由此轮询取结果
    pollAiTask: function (taskId, onDone, onLost, intervalMs) {
      intervalMs = intervalMs || 2000;
      var maxPolls = 400; // 2s × 400 ≈ 13分钟上限，防止无限轮询
      var polls = 0;
      function poll() {
        if (polls++ > maxPolls) {
          if (onLost) onLost();
          layer.msg("AI任务轮询超时");
          return;
        }
        $.get({
          url: "/ai/task/" + taskId,
          cache: false,
          dataType: "json",
          success: function (res) {
            if (res.state === "done") {
              onDone(res);
              return;
            }
            if (res.state === "not_found") {
              if (onLost) onLost();
              layer.msg("AI任务不存在或已过期");
              return;
            }
            setTimeout(poll, intervalMs);
          },
          error: function () {
            setTimeout(poll, intervalMs * 2);
          },
        });
      }
      poll();
    },
    get_local_data: function (key) {
      if (layui.data("tv_chart")) {
        let val = layui.data("tv_chart")[key];
        if (val === undefined) {
          return default_vals[key];
        }
        return val;
      }
      return default_vals[key];
    },
    set_local_data: function (key, val) {
      layui.data("tv_chart", {
        key: key,
        value: val,
      });
    },
    add_to_cache: function (data) {
      // 获取之前的列表
      let selectedItems =
        JSON.parse(
          localStorage.getItem(Utils.get_market() + "_selectedItems")
        ) || [];

      // 将当前选择的项目添加到列表的最前面
      selectedItems.unshift({
        name: data.arr[0].name,
        value: data.arr[0].value,
      });

      // 只保留最近的30个
      selectedItems = selectedItems.slice(0, 30);

      // 在最后放到缓存之前去重，保留最近的项
      const uniqueItems = [];
      const seenValues = new Set();

      for (const item of selectedItems) {
        if (!seenValues.has(item.value)) {
          seenValues.add(item.value);
          uniqueItems.push(item);
        }
      }

      // 更新 localStorage
      localStorage.setItem(
        Utils.get_market() + "_selectedItems",
        JSON.stringify(uniqueItems)
      );
    },
    get_market: function () {
      return Utils.get_local_data("market");
    },
    get_code: function () {
      return Utils.get_local_data(Utils.get_market() + "_code");
    },
    render_fixbar: function () {
      // 渲染底部工具栏
      // 固定条，显示与隐藏菜单栏
      layui.use(function () {
        var util = layui.util;
        var bars = [
          {
            // 定义可显示的 bar 列表信息 -- v2.8.0 新增
            type: "hide_menu",
            icon: "layui-icon-spread-left", // layui-icon-shrink-right
          },
        ];
        // 同花顺底部条仅在 A 股显示
        if (Utils.get_market() === "a") {
          bars.push({ type: "ths_bar", icon: "layui-icon-eye" });
        }
        util.fixbar({
          bars: bars,
          default: false,
          on: {
            // 任意事件 --  v2.8.0 新增
          },
          // 点击事件
          click: function (type) {
            if (type === "hide_menu") {
              // 窄屏抽屉模式：点击即开/合抽屉，不切换 layui 栅格类
              if (is_drawer_mode()) {
                toggle_drawer(!drawer_open());
                return;
              }
              var fixed_li = $('.layui-fixbar li[lay-type="hide_menu"]');
              if (fixed_li.attr("class").includes("layui-icon-spread-left")) {
                fixed_li
                  .removeClass("layui-icon-spread-left")
                  .addClass("layui-icon-shrink-right");
                $("body").addClass("zx-menu-hidden");
                $("#chart_menu").hide();
                $("#chart_container")
                  .removeClass("layui-col-xs10 layui-col-sm10 layui-col-md10")
                  .addClass("layui-col-xs12 layui-col-sm12 layui-col-md12");
              } else {
                fixed_li
                  .removeClass("layui-icon-shrink-right")
                  .addClass("layui-icon-spread-left");
                $("body").removeClass("zx-menu-hidden");
                $("#chart_menu").show();
                $("#chart_container")
                  .removeClass("layui-col-xs12 layui-col-sm12 layui-col-md12")
                  .addClass("layui-col-xs10 layui-col-sm10 layui-col-md10");
                // 展开后重调自选表格布局：收起期间若发生过重渲染，
                // 高度/列宽样式可能残留 0 值，此处重算恢复
                setTimeout(function () {
                  if (window.ZiXuan && ZiXuan.refresh_zx_layout) {
                    ZiXuan.refresh_zx_layout();
                  }
                }, 50);
              }
            } else if (type === "ths_bar") {
              toggle_ths_bar();
            }
          },
        });
        sync_ths_bar_button();
        init_fixbar_drag();
      });
    },
  };
})();
