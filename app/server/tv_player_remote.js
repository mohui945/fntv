/* fnos TV 播放器遥控层 v2 —— 状态机模型（移植自 Jellyfin/Netflix 的 TV 播放器交互）
 *
 * 状态机：
 *   playing  → 无 UI；OK=暂停（带 OSD 反馈）；Up/Down=呼出控制条；Left/Right=快进退30s(OSD)
 *   controls → 控制条可见；焦点在按钮行（线性 prev/next）；OK=执行按钮；
 *              Up=跳到进度条（scrub 模式），Down=回按钮行；Back=隐藏控制条
 *   scrub    → 焦点在进度条；Left/Right=步进 seek（连续按累加，OSD 显示目标时间）；
 *              OK=确认跳转并回 controls；Back=取消回 controls；Down=回按钮行
 *   episodes → 选集网格；四向移动；OK=切集；Back=回 controls
 * 规则：所有焦点都是本层自绘高亮，绝不使用 document.activeElement。
 */
(function () {
  "use strict";
  var TYPO = (window.__FNTV_TYPO && window.__FNTV_TYPO.roles) ||
    { caption: 16, label: 18, body: 22, subtitle: 26, title: 30, heading: 40, display: 46 };
  function tpx(name, fallback) { return ((TYPO[name] || fallback) + "px"); }
  // 登录页不跑重型注入：tv_inject/tv_native/tv_player_remote 加起来 66KB，
  // 在 NAS 的 Vue 登录页上会拖慢首屏（实测表单要 30 多秒才渲染出来），
  // 登录页只需要 tv_login_helper.js。
  if (/^\/(login|signin)/.test(location.pathname)) return;

  var doc = window.document;

  var ST = {
    mode: "idle",            // idle | playing | controls | scrub | episodes
    btnIndex: 0,             // controls 模式下聚焦的按钮下标
    scrubSeconds: 0,         // scrub 模式下待确认的目标偏移
    buttons: [],             // [{id, label, icon, action}]
    video: null, bar: null, osd: null, epOverlay: null,
    epCells: [], epRow: 0, epCol: 0,
    hideTimer: null
  };

  function $(sel, root) { return (root || doc).querySelector(sel); }

  // 审计 v2 F-18：选集标题是从影视页 DOM 里扒出来的文本（片名/集名来自
  // 片源站，不可信），拼进 innerHTML 就等于允许对方在电视上执行脚本。
  function escHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;",
               "'": "&#39;" }[c];
    });
  }

  /* ---------- 视频获取 ---------- */
  function getVideo() {
    if (ST.video && ST.video.isConnected) return ST.video;
    var vs = doc.querySelectorAll("video");
    for (var i = 0; i < vs.length; i++) {
      var r = vs[i].getBoundingClientRect();
      if (r.width > innerWidth * 0.5) { ST.video = vs[i]; return ST.video; }
    }
    ST.video = vs[0] || null;
    return ST.video;
  }

  function isPlayingPage() {
    var v = getVideo();
    if (!v) return false;
    var r = v.getBoundingClientRect();
    return r.width >= innerWidth * 0.6 && r.height >= innerHeight * 0.5;
  }

  /* ---------- OSD ---------- */
  function osd(text) {
    if (!ST.osd) {
      ST.osd = doc.createElement("div");
      ST.osd.style.cssText = "position:fixed;top:50%;left:50%;transform:translate(-50%,-50%);" +
        "background:rgba(0,0,0,.75);color:#fff;font-size:" + tpx("title", 30) + ";padding:18px 42px;border-radius:14px;" +
        "z-index:2147483600;pointer-events:none;transition:opacity .3s;";
      (doc.body || doc.documentElement).appendChild(ST.osd);
    }
    ST.osd.textContent = text;
    ST.osd.style.opacity = "1";
    clearTimeout(ST.osd._t);
    ST.osd._t = setTimeout(function () { ST.osd.style.opacity = "0"; }, 1200);
  }

  function fmt(t) {
    if (!isFinite(t) || t < 0) return "--:--";
    var h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = Math.floor(t % 60);
    var mm = (m < 10 && h ? "0" : "") + m, ss = (s < 10 ? "0" : "") + s;
    return (h ? h + ":" + mm : m) + ":" + ss;
  }

  /* ---------- 控制条 UI（内联 SVG 图标 + 玻璃拟态） ---------- */
  var ICONS = {
    play:    '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.5v13l11-6.5z"/></svg>',
    pause:   '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6.5" y="5" width="4" height="14" rx="1"/><rect x="13.5" y="5" width="4" height="14" rx="1"/></svg>',
    back30:  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7"/><polyline points="3 4 3 9 8 9"/><text x="12" y="15.5" font-size="7.5" fill="currentColor" stroke="none" text-anchor="middle" font-family="sans-serif">30</text></svg>',
    fwd30:   '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-3-6.7"/><polyline points="21 4 21 9 16 9"/><text x="12" y="15.5" font-size="7.5" fill="currentColor" stroke="none" text-anchor="middle" font-family="sans-serif">30</text></svg>',
    prevEp:  '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M6 5h2.5v14H6z"/><path d="M20 5.5v13L9.5 12z"/></svg>',
    nextEp:  '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M15.5 5H18v14h-2.5z"/><path d="M4 5.5v13L14.5 12z"/></svg>',
    list:    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><line x1="4" y1="6.5" x2="20" y2="6.5"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="17.5" x2="14" y2="17.5"/></svg>',
    back:    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5"/><path d="M11 18l-6-6 6-6"/></svg>'
  };

  var BTN_DEFS = [
    { id: "playpause", icon: ICONS.pause,      label: "暂停" },
    { id: "seek-30",   icon: ICONS.back30,     label: "快退30s" },
    { id: "seek+30",   icon: ICONS.fwd30,      label: "快进30s" },
    { id: "prev-ep",   icon: ICONS.prevEp,     label: "上一集" },
    { id: "next-ep",   icon: ICONS.nextEp,     label: "下一集" },
    { id: "episodes",  icon: ICONS.list,       label: "选集" },
    { id: "back",      icon: ICONS.back,       label: "返回" }
  ];

  function buildBar() {
    if (ST.bar) return;
    var bar = doc.createElement("div");
    bar.id = "gtv-player-bar";
    var btns = "";
    BTN_DEFS.forEach(function (b) {
      btns += '<div class="gtv-pbtn" data-id="' + b.id + '">' +
              '<div class="gtv-pbtn-icon">' + b.icon + '</div>' +
              '<div class="gtv-pbtn-label">' + b.label + '</div></div>';
    });
    bar.innerHTML =
      '<div class="gtv-time"><span class="gtv-cur">00:00</span>' +
      '<span class="gtv-sep"> / </span><span class="gtv-dur">00:00</span></div>' +
      '<div class="gtv-progress"><div class="gtv-progress-fill"></div>' +
      '<div class="gtv-progress-knob"></div></div>' +
      '<div class="gtv-btnrow">' + btns + '</div>';
    bar.style.cssText = "position:fixed;left:0;right:0;bottom:0;z-index:2147483500;display:none;";
    var style = doc.createElement("style");
    style.textContent = [
      "#gtv-player-bar { background: linear-gradient(180deg, rgba(10,11,13,0) 0%, rgba(10,11,13,.82) 34%, rgba(10,11,13,.97) 100%);",
      "  padding: 44px 96px 46px; }",
      "#gtv-player-bar .gtv-time { font-size: " + tpx("body", 22) + "; color: #9aa0a6; margin-bottom: 14px;",
      "  font-variant-numeric: tabular-nums; letter-spacing: .5px; }",
      "#gtv-player-bar .gtv-time .gtv-cur { color: #fff; font-weight: 600; }",
      "#gtv-player-bar .gtv-progress { position: relative; height: 8px; background: rgba(255,255,255,.18);",
      "  border-radius: 4px; margin-bottom: 36px; cursor: default; }",
      "#gtv-player-bar .gtv-progress-fill { height: 100%; background: linear-gradient(90deg,#2b7de9,#4aa3ff);",
      "  border-radius: 4px; width: 0%; transition: width .15s linear; }",
      "#gtv-player-bar .gtv-progress-knob { position: absolute; top: 50%; left: 0%;",
      "  width: 22px; height: 22px; border-radius: 50%; background: #fff;",
      "  transform: translate(-50%,-50%); box-shadow: 0 2px 10px rgba(0,0,0,.5); }",
      "#gtv-player-bar.scrubbing .gtv-progress { height: 14px; }",
      "#gtv-player-bar.scrubbing .gtv-progress { outline: 3px solid #ffdd00; outline-offset: 8px; }",
      "#gtv-player-bar.scrubbing .gtv-progress-knob { width: 30px; height: 30px; }",
      "#gtv-player-bar .gtv-btnrow { display: flex; gap: 22px; justify-content: center; }",
      "#gtv-player-bar .gtv-pbtn { display: flex; flex-direction: column; align-items: center; gap: 10px;",
      "  min-width: 128px; padding: 16px 18px 14px; border-radius: 16px; color: #aeb4bb;",
      "  background: rgba(255,255,255,.045); border: 1px solid rgba(255,255,255,.06);",
      "  transition: transform .12s ease, background .15s ease, color .15s ease; }",
      "#gtv-player-bar .gtv-pbtn-icon { width: 34px; height: 34px; }",
      "#gtv-player-bar .gtv-pbtn-icon svg { width: 100%; height: 100%; display: block; }",
      "#gtv-player-bar .gtv-pbtn-label { font-size: " + tpx("label", 18) + "; }",
      "#gtv-player-bar .gtv-pbtn.gtv-pbtn-hl { transform: translateY(-8px) scale(1.08);",
      "  color: #fff; background: rgba(74,163,255,.16); border-color: rgba(74,163,255,.55);",
      "  box-shadow: 0 14px 40px rgba(0,0,0,.55); }",
      "#gtv-player-bar .gtv-pbtn.gtv-pbtn-hl .gtv-pbtn-icon { color: #4aa3ff; }",
      "#gtv-player-bar .gtv-episodes { display: none; position: fixed; inset: 0;",
      "  background: rgba(13,15,18,.96); z-index: 2147483550; padding: 72px 96px; overflow-y: auto; }",
      "#gtv-player-bar .gtv-episodes.open { display: block; }"
    ].join("\n");
    bar.appendChild(style);
    (doc.body || doc.documentElement).appendChild(bar);
    ST.bar = bar;
  }

  function btnEls() {
    return ST.bar ? Array.prototype.slice.call(ST.bar.querySelectorAll(".gtv-pbtn")) : [];
  }

  function renderProgress() {
    var v = getVideo();
    if (!v || !ST.bar) return;
    var pct = v.duration ? (v.currentTime / v.duration) * 100 : 0;
    ST.bar.querySelector(".gtv-progress-fill").style.width = pct.toFixed(2) + "%";
    ST.bar.querySelector(".gtv-progress-knob").style.left = pct.toFixed(2) + "%";
    ST.bar.querySelector(".gtv-cur").textContent = fmt(v.currentTime);
    ST.bar.querySelector(".gtv-dur").textContent = fmt(v.duration);
  }

  /* ---------- 状态切换 ---------- */
  function showControls() {
    buildBar();
    ST.mode = "controls";
    ST.btnIndex = 0;
    ST.bar.style.display = "block";
    ST.bar.classList.remove("scrubbing");
    renderProgress();
    applyBtnFocus();
    scheduleHide();
  }

  function hideControls() {
    if (ST.bar) ST.bar.style.display = "none";
    closeEpisodes();
    ST.mode = "playing";
    clearTimeout(ST.hideTimer);
  }

  function scheduleHide() {
    clearTimeout(ST.hideTimer);
    ST.hideTimer = setTimeout(function () {
      if (ST.mode === "controls" || ST.mode === "scrub") hideControls();
    }, 6000);
  }

  function applyBtnFocus() {
    btnEls().forEach(function (b, i) {
      b.classList.toggle("gtv-pbtn-hl", i === ST.btnIndex);
    });
    var v = getVideo();
    if (v) {
      var pp = ST.bar.querySelector('[data-id="playpause"]');
      if (pp) {
        pp.querySelector(".gtv-pbtn-icon").innerHTML = v.paused ? ICONS.play : ICONS.pause;
        pp.querySelector(".gtv-pbtn-label").textContent = v.paused ? "播放" : "暂停";
      }
    }
  }

  function enterScrub() {
    if (!ST.bar) return;
    ST.mode = "scrub";
    ST.bar.classList.add("scrubbing");
    var v = getVideo();
    ST.scrubSeconds = v ? Math.round(v.currentTime) : 0;
    osd("进度调节 " + fmt(ST.scrubSeconds));
    scheduleHide();
  }

  function scrubStep(delta) {
    var v = getVideo();
    if (!v) return;
    ST.scrubSeconds = Math.max(0, Math.min(v.duration || 0, ST.scrubSeconds + delta));
    osd((delta > 0 ? "⏩ " : "⏪ ") + fmt(ST.scrubSeconds) + " / " + fmt(v.duration));
    var pct = v.duration ? (ST.scrubSeconds / v.duration) * 100 : 0;
    ST.bar.querySelector(".gtv-progress-fill").style.width = pct.toFixed(2) + "%";
    ST.bar.querySelector(".gtv-progress-knob").style.left = pct.toFixed(2) + "%";
    scheduleHide();
  }

  function commitScrub() {
    var v = getVideo();
    if (v) { v.currentTime = ST.scrubSeconds; osd("已跳转 " + fmt(ST.scrubSeconds)); }
    ST.mode = "controls";
    ST.bar.classList.remove("scrubbing");
    applyBtnFocus();
    scheduleHide();
  }

  /* ---------- 选集 ---------- */
  function openEpisodes() {
    if (!ST.epOverlay) {
      ST.epOverlay = doc.createElement("div");
      ST.epOverlay.className = "gtv-episodes";
      ST.bar.appendChild(ST.epOverlay);
    }
    var eps = collectEpisodes();
    var html = '<div style="font-size:' + tpx("title", 30) + ';font-weight:600;margin-bottom:28px;">选集</div>';
    html += '<div style="display:grid;grid-template-columns:repeat(5,1fr);gap:24px;">';
    eps.forEach(function (ep, i) {
      html += '<div class="gtv-ep" data-i="' + i + '" style="border-radius:12px;padding:12px;' +
              'background:rgba(255,255,255,.06);">' +
              '<div style="font-size:' + tpx("body", 22) + ';color:#fff;overflow:hidden;white-space:nowrap;' +
              'text-overflow:ellipsis;">' + escHtml(ep.title || ("第 " + (i + 1) + " 集")) + '</div></div>';
    });
    html += '</div>';
    ST.epOverlay.innerHTML = html;
    ST.epOverlay.classList.add("open");
    ST.epCells = Array.prototype.slice.call(ST.epOverlay.querySelectorAll(".gtv-ep"));
    ST.epRow = 0; ST.epCol = 0;
    ST.epCols = 5;
    applyEpFocus();
    ST.mode = "episodes";
  }

  function collectEpisodes() {
    var out = [];
    /* 从详情/播放页 DOM 收集集数元素 */
    doc.querySelectorAll("[class*='episode'] a, [class*='episode'] [role=button], .gtv-ep-item").forEach(function (a) {
      var t = (a.textContent || "").replace(/\s+/g, " ").trim();
      if (t && t.length < 40) out.push({ el: a, title: t.slice(0, 24) });
    });
    if (out.length === 0) {
      doc.querySelectorAll("a[href*='/episode/'], a[href*='?ep=']").forEach(function (a) {
        var t = (a.textContent || "").replace(/\s+/g, " ").trim();
        if (t) out.push({ el: a, title: t.slice(0, 24) });
      });
    }
    return out;
  }

  function applyEpFocus() {
    ST.epCells.forEach(function (c) { c.style.outline = "none"; });
    var idx = ST.epRow * ST.epCols + ST.epCol;
    if (idx >= ST.epCells.length) idx = ST.epCells.length - 1;
    if (idx < 0) idx = 0;
    ST.epCells[idx].style.outline = "4px solid #4aa3ff";
    ST.epCells[idx].style.outlineOffset = "3px";
    try { ST.epCells[idx].scrollIntoView({ block: "nearest" }); } catch (e) {}
    ST.epIndex = idx;
  }

  function epMove(dr, dc) {
    var total = ST.epCells.length;
    if (!total) return;
    var idx = ST.epIndex || 0;
    var row = Math.floor(idx / ST.epCols), col = idx % ST.epCols;
    if (dr) row = Math.max(0, Math.min(Math.floor((total - 1) / ST.epCols), row + dr));
    if (dc) col = Math.max(0, Math.min(ST.epCols - 1, col + dc));
    var ni = Math.min(total - 1, row * ST.epCols + col);
    ST.epRow = Math.floor(ni / ST.epCols); ST.epCol = ni % ST.epCols;
    applyEpFocus();
  }

  function closeEpisodes() {
    if (ST.epOverlay) ST.epOverlay.classList.remove("open");
  }

  /* ---------- 按钮执行 ---------- */
  function activateButton(id) {
    var v = getVideo();
    switch (id) {
      case "playpause":
        if (v) { v.paused ? v.play() : v.pause(); }
        applyBtnFocus();
        break;
      case "seek-30": if (v) v.currentTime = Math.max(0, v.currentTime - 30); renderProgress(); break;
      case "seek+30": if (v) v.currentTime = Math.min(v.duration || 0, v.currentTime + 30); renderProgress(); break;
      case "prev-ep": clickEp(-1); break;
      case "next-ep": clickEp(1); break;
      case "episodes": openEpisodes(); break;
      case "back": window.history.back(); break;
    }
    scheduleHide();
  }

  function clickEp(delta) {
    /* 找当前集在列表中的位置并点击相邻集 */
    var eps = collectEpisodes();
    if (eps.length < 2) return;
    var cur = -1;
    eps.forEach(function (e, i) {
      var cls = e.el.className || "";
      if (cls.indexOf("active") >= 0 || cls.indexOf("current") >= 0) cur = i;
    });
    var next = Math.max(0, Math.min(eps.length - 1, (cur < 0 ? 0 : cur) + delta));
    if (next !== cur) eps[next].el.click();
  }

  /* ---------- 自有遥控逻辑的应用：把按键「翻译成真实键盘事件」还给它 ----------
   *
   * 直播(8765) / 相册(8766) / 光鸭云盘(8767) 自己就带一套完整的按键处理：
   * 光鸭的 preview.js 在 document 上挂着捕获阶段的 keydown，← → 快退快进 10 秒、
   * ↑ ↓ / Enter 呼出侧边菜单、Escape 关播放器。
   *
   * 现状（2026-11-20 真机 CDP 实测，probe12/13）：启动器在 `_handle_key` 里对
   * `_is_tv_live_page` / `_is_tv_album_page` 直接 `return False`，按键**原样**
   * 交给 Chromium，本模块的 onKey 压根不会被调用（探针记录到 `onKey 调用: []`），
   * 而页面每个键恰好收到 1 次原生 keydown。所以这三个应用的方向键/OK/空格
   * 本来就是通的，不需要这里插手。
   *
   * 那这段代码是干什么的：**兜底**。它是给「本地自制应用页」这条分支用的 ——
   * 一旦以后新增的应用加进了 TV_LOCAL_APP_PORTS 却没有对应的原生放行，
   * 或者从其它路径（BACK_PROBE_JS 等）问到本模块，就由这里把遥控键合成成
   * ArrowUp/ArrowDown/ArrowLeft/ArrowRight/Enter/Escape 派发到 body——挂在
   * document 上的捕获监听照样能收到，且只收一次。播放器没开则返回 false，
   * 让启动器的焦点导航照常工作（云盘文件列表还要用方向键选）。
   */
  // 自带按键处理的本机应用（直播/相册/光鸭）名单由启动器注入，
  // 这里不再写端口：/^(127\.0\.0\.1|localhost):(8765|8766|8767)$/
  var __FP = window.__FNTV_PORTS || { ownRemote: [] };
  var OWN_REMOTE_HOST = new RegExp(
    "^(127\\.0\\.0\\.1|localhost):(" + (__FP.ownRemote || []).join("|") + ")$");
  var OWN_REMOTE_KEY = {
    up: "ArrowUp", down: "ArrowDown",
    left: "ArrowLeft", right: "ArrowRight",
    ok: "Enter", back: "Escape"
  };

  /* 这个页面自己的播放器是否开着。目前只有光鸭（preview.js 的 .pv-overlay）。 */
  function ownPlayerOpen() {
    var ov = doc.querySelector(".pv-overlay");
    if (ov) return !ov.hidden;
    return false;
  }

  function redispatchToPage(keyName) {
    var host = doc.body || doc.documentElement;
    if (!host) return false;
    var ev;
    try {
      ev = new KeyboardEvent("keydown", {
        key: keyName, code: keyName, bubbles: true, cancelable: true
      });
    } catch (e) {
      return false;
    }
    host.dispatchEvent(ev);
    return true;
  }

  /* ---------- 遥控键入口（供启动器/注入层调用） ---------- */
  function onKey(key) {
    // 自有遥控逻辑的应用：只代发，不抢语义（详见上面 OWN_REMOTE_HOST 的注释）
    if (OWN_REMOTE_HOST.test(location.host)) {
      if (!ownPlayerOpen()) return false;
      var mapped = OWN_REMOTE_KEY[key];
      if (!mapped) return false;
      return redispatchToPage(mapped);
    }
    if (!isPlayingPage()) return false;
    var v = getVideo();
    if (ST.mode === "idle" || ST.mode === "playing") {
      switch (key) {
        case "ok":
          if (v) { v.paused ? v.play() : v.pause(); osd(v.paused ? "⏸ 暂停" : "▶ 播放"); }
          return true;
        case "up": case "down": showControls(); return true;
        case "left":
          if (v) { v.currentTime = Math.max(0, v.currentTime - 30); osd("⏪ " + fmt(v.currentTime)); }
          return true;
        case "right":
          if (v) { v.currentTime = Math.min(v.duration || 0, v.currentTime + 30); osd("⏩ " + fmt(v.currentTime)); }
          return true;
      }
      return false;
    }
    if (ST.mode === "episodes") {
      switch (key) {
        case "up": epMove(-1, 0); return true;
        case "down": epMove(1, 0); return true;
        case "left": epMove(0, -1); return true;
        case "right": epMove(0, 1); return true;
        case "ok": {
          var idx = ST.epIndex || 0;
          if (ST.epCells[idx]) ST.epCells[idx].click();
          closeEpisodes(); ST.mode = "playing";
          return true;
        }
        case "back": closeEpisodes(); ST.mode = "controls"; applyBtnFocus(); return true;
      }
      return false;
    }
    /* controls / scrub */
    var btns = BTN_DEFS;
    switch (key) {
      case "left":
        if (ST.mode === "scrub") { scrubStep(-30); return true; }
        ST.btnIndex = Math.max(0, ST.btnIndex - 1); applyBtnFocus(); scheduleHide(); return true;
      case "right":
        if (ST.mode === "scrub") { scrubStep(30); return true; }
        ST.btnIndex = Math.min(btns.length - 1, ST.btnIndex + 1); applyBtnFocus(); scheduleHide(); return true;
      case "up":
        if (ST.mode === "controls") { enterScrub(); return true; }
        return true;
      case "down":
        if (ST.mode === "scrub") {
          ST.mode = "controls"; ST.bar.classList.remove("scrubbing"); applyBtnFocus();
        }
        scheduleHide(); return true;
      case "ok":
        if (ST.mode === "scrub") { commitScrub(); return true; }
        activateButton(btns[ST.btnIndex].id); return true;
      case "back":
        if (ST.mode === "scrub") {
          ST.mode = "controls"; ST.bar.classList.remove("scrubbing"); applyBtnFocus();
        } else {
          hideControls();
        }
        return true;
    }
    return false;
  }

  /* 定时刷新进度（controls/scrub 可见时） */
  setInterval(function () {
    if (ST.bar && ST.bar.style.display !== "none") renderProgress();
  }, 1000);

  window.__fnosTvPlayerRemote = {
    onKey: onKey,
    state: function () { return { mode: ST.mode, btn: ST.btnIndex, playingPage: isPlayingPage() }; },
    showControls: showControls
  };
})();
