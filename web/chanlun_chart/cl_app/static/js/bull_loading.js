(function () {
  var script = document.currentScript;
  var scriptSrc = script && script.src ? script.src : "";
  var version = scriptSrc.indexOf("?") >= 0 ? scriptSrc.slice(scriptSrc.indexOf("?")) : "";
  var videoUrl = (scriptSrc
    ? scriptSrc.replace(/\/js\/bull_loading\.js(?:\?.*)?$/, "/imgs/bull_loading.webm")
    : "/static/imgs/bull_loading.webm") + version;
  var cssUrl = (scriptSrc
    ? scriptSrc.replace(/\/js\/bull_loading\.js(?:\?.*)?$/, "/css/bull_loading.css")
    : "/static/css/bull_loading.css") + version;
  var styleId = "cl-bull-loading-style";

  // 页面加载即主动 fetch webm（1.79MB）并转为 blob URL：
  // 1) fetch 优先级高于 prefetch（prefetch 是空闲时段执行），且不受 <video>
  //    媒体加载策略（后台标签挂起 / Range 请求）影响；
  // 2) blob URL 供 <video> 直接解码，与文字同帧出现，不再依赖
  //    网络请求在 loading 展示期间完成（后端计算占满线程时也不会卡住）。
  var blobUrl = "";
  fetch(videoUrl)
    .then(function (res) {
      return res.ok ? res.blob() : null;
    })
    .then(function (blobData) {
      if (!blobData) return;
      blobUrl = URL.createObjectURL(blobData);
      // 已在展示中的直连 video 若尚未就绪，立即切到 blob 秒开
      var pending = document.querySelectorAll(
        "video.cl-bull-loading__video"
      );
      for (var i = 0; i < pending.length; i++) {
        var v = pending[i];
        if (v.readyState < 2) {
          v.src = blobUrl;
          v.load();
          var playing = v.play();
          if (playing && typeof playing.catch === "function")
            playing.catch(function () {});
        }
      }
    })
    .catch(function () {
      // fetch 失败时 video 仍用直连 URL 兜底
    });

  function ensureStyle() {
    if (document.getElementById(styleId)) return;
    var link = document.createElement("link");
    link.id = styleId;
    link.rel = "stylesheet";
    link.href = cssUrl;
    document.head.appendChild(link);
  }

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function normalizeText(value) {
    var text = String(value == null ? "" : value).replace(/[.…]+$/g, "").trim();
    return text || "加载中";
  }

  function body(text) {
    var lines = "";
    for (var i = 0; i < 8; i++) lines += '<div class="cl-bull-loading__line"></div>';
    return (
      '<div class="cl-bull-loading__stage">' +
      '<div class="cl-bull-loading__wind"></div>' +
      '<div class="cl-bull-loading__trail"></div>' +
      '<div class="cl-bull-loading__lines">' +
      '<div class="cl-bull-loading__line-soft"></div>' +
      lines +
      "</div>" +
      '<div class="cl-bull-loading__shadow"></div>' +
      '<div class="cl-bull-loading__dust"><span></span><span></span><span></span><span></span><span></span></div>' +
      '<video class="cl-bull-loading__video" src="' +
      esc(blobUrl || videoUrl) +
      '" muted autoplay loop playsinline preload="metadata" aria-hidden="true"></video>' +
      "</div>" +
      '<div class="cl-bull-loading__text">' +
      '<span class="cl-bull-loading__label">' +
      esc(normalizeText(text)) +
      "</span>" +
      '<span class="cl-bull-loading__spinner" aria-hidden="true"></span>' +
      "</div>" +
      '<button type="button" class="cl-bull-loading__sound" aria-label="开启声音" title="开启声音">开启声音</button>'
    );
  }

  function markReady(root) {
    if (root) root.classList.add("is-ready");
  }

  function handleVideoReady(event) {
    var video = event.target;
    if (!video || !video.classList || !video.classList.contains("cl-bull-loading__video")) return;
    var root = video.closest ? video.closest(".cl-bull-loading") : null;
    markReady(root);
  }

  function handleSoundClick(event) {
    var button = event.target && event.target.closest
      ? event.target.closest(".cl-bull-loading__sound")
      : null;
    if (!button) return;
    event.preventDefault();
    event.stopPropagation();
    var root = button.closest(".cl-bull-loading");
    var video = root && root.querySelector("video");
    if (!video) return;
    var muted = !video.muted;
    video.muted = muted;
    if (!muted) {
      video.volume = 0.6;
      var playing = video.play();
      if (playing && typeof playing.catch === "function") playing.catch(function () {});
    }
    button.textContent = muted ? "开启声音" : "关闭声音";
    button.setAttribute("aria-label", muted ? "开启声音" : "关闭声音");
    button.classList.toggle("is-on", !muted);
  }

  ["loadeddata", "canplay", "playing"].forEach(function (name) {
    document.addEventListener(name, handleVideoReady, true);
  });
  document.addEventListener("click", handleSoundClick, true);

  function html(text, opts) {
    ensureStyle();
    opts = opts || {};
    var cls = "cl-bull-loading cl-bull-loading--inline";
    if (opts.compact) cls += " cl-bull-loading--compact";
    return '<div class="' + cls + '">' + body(text) + "</div>";
  }

  function create(text, opts) {
    ensureStyle();
    opts = opts || {};
    var el = document.createElement("div");
    el.className = "cl-bull-loading";
    if (opts.container) el.className += " cl-bull-loading--container";
    if (opts.compact) el.className += " cl-bull-loading--compact";
    el.innerHTML = body(text);
    var video = el.querySelector("video");
    var handle = {
      el: el,
      video: video,
      play: function () {
        if (!video) return;
        var result = video.play();
        if (result && typeof result.catch === "function") result.catch(function () {});
      },
      setText: function (next) {
        var label = el.querySelector(".cl-bull-loading__label");
        if (label) label.textContent = normalizeText(next);
      },
      hide: function () {
        if (video) {
          video.pause();
          video.removeAttribute("src");
          video.load();
        }
        if (el.parentNode) el.parentNode.removeChild(el);
      },
    };
    handle.close = handle.hide;
    return handle;
  }

  function show(text, opts) {
    opts = opts || {};
    var handle = create(text, opts);
    var parent = opts.container || document.body;
    if (opts.container && getComputedStyle(parent).position === "static") {
      parent.style.position = "relative";
    }
    parent.appendChild(handle.el);
    handle.play();
    return handle;
  }

  function hide(handle) {
    if (!handle) return;
    if (typeof handle.hide === "function") handle.hide();
    else if (handle.parentNode) handle.parentNode.removeChild(handle);
  }

  window.BullLoading = {
    show: show,
    hide: hide,
    html: html,
    create: create,
    videoUrl: videoUrl,
  };
})();
