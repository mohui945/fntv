/*
 * fnos TV 导航注入模块 — 增强版（L3-B）
 *
 * 三层架构，彼此独立：
 *   TV_THEME_CSS   全局样式重排（字号、侧栏自动隐藏、卡片/剧集网格）
 *   TV_FOCUS_JS    焦点治理（元素过滤、空间导航、滚动跟随、高亮强化）
 *   TV_PLAYER_JS   播放器层（自定义控制条、播放页状态机）
 *
 * 设计原则：
 *   1. 不修改飞牛影视任何原始文件；全部增强运行在当前窗口内存中。
 *   2. 只作用于桌面主动注入的 /v/ 窗口；普通浏览器访问完全不受影响。
 *   3. 窗口关闭 / 离开页面时自毁，不残留任何改动。
 *   4. 各层独立初始化，单层失败不影响其余层。
 */
(function() {
  "use strict";
  // 登录页不跑重型注入：tv_inject/tv_native/tv_player_remote 加起来 66KB，
  // 在 NAS 的 Vue 登录页上会拖慢首屏（实测表单要 30 多秒才渲染出来），
  // 登录页只需要 tv_login_helper.js。
  if (/^\/(login|signin)/.test(location.pathname)) return;

  // 审计 #5：防重入守卫。注入可能被 loadFinished 触发多次（SPA 内部跳转、
  // 手动重注入），重复注入会装两套 keydown 监听与两条 seek 定时器。
  if (window.__fnosTVInjected) { return; }
  window.__fnosTVInjected = true;

    // ---------- 版本与调试 ----------
    var VERSION = "1.1.0-tv";
    var DEBUG = !!(window.__fnosTVCfg && window.__fnosTVCfg.debug);
    function dbg() { if (DEBUG) { try { console.log.apply(console, ["[fnos-tv]"].concat(Array.prototype.slice.call(arguments))); } catch (e) {} } }

    // ---------- 作用域隔离：支持飞牛影视/音乐/相册等应用页面 ----------
    var loc = window.location || {};
    var pathname = loc.pathname || "";
    var host = loc.host || "";
    // 端口名单由启动器注入（window.__FNTV_PORTS）；这里不再写端口字面量。
    // 未注入时（单测直接跑这个文件）按空名单处理＝旧行为：不做让路判断。
    var FNTV = window.__FNTV_PORTS || { noInject: [], live: 0 };
    // 字号角色来自公共契约（启动器注入 window.__FNTV_TYPO）；未注入时用同一组兜底值。
    var TYPO = (window.__FNTV_TYPO && window.__FNTV_TYPO.roles) ||
      { caption: 16, label: 18, body: 22, subtitle: 26, title: 30, heading: 40, display: 46 };
    function tpx(name, fallback) { return ((TYPO[name] || fallback) + "px"); }
    var NOINJECT_HOST = new RegExp(
      "^(127\\.0\\.0\\.1|localhost):(" + (FNTV.noInject || []).join("|") + ")$");
    function hostPort() { return (host.split(":")[1] || ""); }
    function isLiveHost() { return !!FNTV.live && hostPort() === String(FNTV.live); }
    // 支持飞牛影视 (/v/)、音乐 (/music/)、相册 (/p/)、直播 (/tv/ 或 /app/www/tv/)、本地 HTTP 服务器 (127.0.0.1:8765/ 任何页面)
    // 注意最后一条必须**连端口一起比**：早先只比 host 前缀，任何
    // 127.0.0.1:<任意端口>/index.html 都会被当成直播页注入。后果是它和页面
    // 自己的按键处理抢键盘（相册 8766、光鸭 8767 都自带网格导航），也害得
    // e2e 的普通测试页（127.0.0.1:<随机端口>/index.html）被误注入，方向键
    // 全被 preventDefault、页面既收不到 ArrowDown 也不原生滚动。
    // 站点表（fntv_contracts/nav.py）由启动器随 __FNTV_PORTS 一起注入：
    // 「这个地址要不要注入」只在表里判一次，JS 不再自己留一份路径名单。
    // 表缺失（老安装包 / 单测直接打开这个文件）时才退回下面这套旧判断。
    var NAVSITES = (FNTV.sites || null);
    function navSite() {
      if (!NAVSITES || !NAVSITES.length) { return null; }
      var hp = (host || "").toLowerCase();
      var h = hp.split(":")[0], p = hp.split(":")[1] || "";
      for (var i = 0; i < NAVSITES.length; i++) {
        var st = NAVSITES[i] || {};
        if (st.hosts && st.hosts.length && st.hosts.indexOf(h) < 0) { continue; }
        if (st.ports && st.ports.length) {
          if (!p || st.ports.indexOf(parseInt(p, 10)) < 0) { continue; }
        }
        if (st.paths && st.paths.length) {
          var hit = false;
          for (var j = 0; j < st.paths.length; j++) {
            if (pathname.indexOf(st.paths[j]) === 0) { hit = true; break; }
          }
          if (!hit) { continue; }
        }
        return st;
      }
      return null;
    }
    if (NAVSITES) {
      var site = navSite();
      if (!site || !site.inject) {
        window.__fnosTVInjected = false;
        return;
      }
    } else if (
      pathname.indexOf("/v/") !== 0
      && pathname.indexOf("/music/") !== 0
      && pathname.indexOf("/p/") !== 0
      && pathname.indexOf("/tv/") !== 0
      && !pathname.includes("/app/www/tv/")
      && !(isLiveHost() && (pathname === "/index.html" || pathname === "/player.html"))
    ) {
      window.__fnosTVInjected = false;
      return;
    }

    var doc = window.document;
    var STYLE_ID = "__fnos_tv_style";
    var HIGHLIGHT_CLASS = "gtv-focused";
    var ACTIVE_DATA = "__fnos_tv_active";
    var NAV_THROTTLE_MS = 140;

    var cfg = (window.__fnosTVCfg || {});
    cfg.highlightColor = cfg.highlightColor || "#4aa3ff";
    cfg.outlineWidth = cfg.outlineWidth || "5px";
    cfg.outlineOffset = cfg.outlineOffset || "3px";
    cfg.boxShadow = cfg.boxShadow || "0 0 14px rgba(74, 163, 255, 0.75)";
    cfg.navThrottleMs = cfg.navThrottleMs || NAV_THROTTLE_MS;
    cfg.minFocusSize = cfg.minFocusSize || 44;
    cfg.allowBoundaryScroll = cfg.allowBoundaryScroll || false;

    // ---------- 工具 ----------
    function rect(el) {
      if (!el) return null;
      var r = el.getBoundingClientRect();
      return { x: r.left, y: r.top, w: r.width, h: r.height,
               cx: r.left + r.width / 2, cy: r.top + r.height / 2,
               right: r.right, bottom: r.bottom, left: r.left, top: r.top };
    }
    function isVisible(el) {
      return el.offsetParent !== null && !el.disabled;
    }
    function textOf(el) {
      return (el.textContent || el.value || el.getAttribute("aria-label") || el.title || "").trim();
    }

    // ========================================================================
    // ========================================================================
    // TV_THEME_CSS：全局样式重排 v2（TV_SHELL + TV_CARDS）
    // 设计规格见 docs/tv-ui-redesign-proposal.md。所有 token 集中在 CFG。
    // ========================================================================
    var themeStyle = null;

    var CFG = {
      marginY: 72,            // 安全边距（上/下）
      marginX: 96,            // 安全边距（左右）
      cardW: 380,             // 竖版海报宽（2:3 -> 高 570）
      gapX: 40,               // 卡片横向间距
      gapRow: 64,             // 行间距
      rowTitleSize: tpx("title", 30),  // 行标题字号（公共契约）
      focusScale: 1.08,       // 焦点放大
      focusDim: 0.55,         // 非焦点亮度
      accent: "#2b7de9",
      focusColor: "#4aa3ff",
      bgTransition: "600ms",
      focusTransition: "120ms"
    };

    function ensureThemeStyle() {
      if (themeStyle) return;
      themeStyle = doc.createElement("style");
      themeStyle.id = "__fnos_tv_theme";
      themeStyle.textContent = [
        /* ---------- TV_SHELL：安全边距与内容区重排 ---------- */
        "body { font-size: " + tpx("body", 22) + " !important; background: #0d0f12 !important; }",
        /* 侧栏直接移除，flex 布局自然重排（旧方案 translateX 让内容挤在左侧） */
        "[class*='hidden h-full lg:!block'], [class*='w-\\[260px\\]'] { display: none !important; }",
        /* 内容区占满并加安全边距 */
        "[class*='trim-ui__cache-outlet--cache'], [class*='flex h-full flex-1 overflow-hid'] { width: 100% !important; max-width: 100% !important; padding: " + CFG.marginY + "px " + CFG.marginX + "px !important; box-sizing: border-box !important; }",

        /* ---------- 背景氛围：焦点海报模糊放大 ---------- */
        "#gtv-backdrop { position: fixed; inset: -60px; z-index: -1; width: calc(100% + 120px); height: calc(100% + 120px); object-fit: cover; opacity: 0; transition: opacity " + CFG.bgTransition + " ease; filter: blur(60px) brightness(0.3) saturate(1.2); pointer-events: none; }",
        "#gtv-backdrop.on { opacity: 1; }",
        "#gtv-backdrop-fade { position: fixed; inset: 0; z-index: -1; background: linear-gradient(180deg, rgba(13,15,18,0.2) 0%, rgba(13,15,18,0.55) 60%, rgba(13,15,18,0.85) 100%); pointer-events: none; }",

        /* ---------- 字号阶梯（3 米观看） ---------- */
        "[class*='text-[12px]'], [class*='text-\\[12px\\]'] { font-size: " + tpx("caption", 16) + " !important; }",
        "[class*='text-[14px]'], [class*='text-\\[14px\\]'] { font-size: " + tpx("label", 18) + " !important; }",
        "[class*='text-[15px]'], [class*='text-\\[15px\\]'] { font-size: " + tpx("body", 22) + " !important; }",
        "[class*='text-[16px]'], [class*='text-\\[16px\\]'] { font-size: " + tpx("body", 22) + " !important; }",
        "[class*='text-[20px]'], [class*='text-\\[20px\\]'] { font-size: " + tpx("title", 30) + " !important; }",

        /* ---------- TV_CARDS v2：站点自带语义类（真机 CDP 实测） ----------
           .continue-card-root/.continue-poster-box  16:9 继续观看
           .library-card-root/.library-poster-box    媒体库横卡
           .card-root/.poster-box                    2:3 竖版海报 */
        ".card-root, .library-card-root, .continue-card-root { transition: transform " + CFG.focusTransition + " ease, box-shadow " + CFG.focusTransition + " ease, filter .25s ease !important; will-change: transform; border-radius: 14px !important; }",
        /* 竖版海报：放大到 2 倍（183x274 -> 380x570 视觉规格） */
        ".card-root { width: 380px !important; margin: 0 " + (CFG.gapX / 2) + "px !important; }",
        ".card-root .poster-box, .poster-box { width: 380px !important; height: 570px !important; }",
        ".card-root .poster-box img, .poster-box img { width: 100% !important; height: 100% !important; object-fit: cover !important; border-radius: 12px !important; }",
        /* 继续观看横卡：1.7 倍（333x187 -> 560x315） */
        ".continue-card-root { width: 560px !important; margin: 0 " + (CFG.gapX / 2) + "px !important; }",
        ".continue-poster-box { width: 560px !important; height: 315px !important; }",
        ".continue-poster-box img { width: 100% !important; height: 100% !important; object-fit: cover !important; border-radius: 12px !important; }",
        /* 媒体库横卡：2 倍（274x154 -> 560x315） */
        ".library-card-root { width: 560px !important; margin: 0 " + (CFG.gapX / 2) + "px !important; }",
        ".library-poster-box { width: 560px !important; height: 315px !important; }",
        ".library-poster-box img { width: 100% !important; height: 100% !important; object-fit: cover !important; border-radius: 12px !important; }",
        /* 标题字号随卡片放大 */
        ".card-root [class*='text-'], .continue-card-root [class*='text-'], .library-card-root [class*='text-'] { font-size: " + tpx("body", 22) + " !important; }",

        /* ---------- 详情页剧集：限定选择器 5 列横卡网格（不全局匹配 .grid） ---------- */
        "[class*='episode-item'], [class*='episode-card'] { display: block !important; width: 100% !important; }",
        "[class*='season'] [class*='grid'], [class*='episode'] ~ [class*='grid'] { grid-template-columns: repeat(5, 1fr) !important; gap: 28px !important; }",
        /* 详情页顶部信息区加安全边距 */
        "[class*='detail'], [class*='detail-header'] { padding-left: 96px !important; padding-right: 96px !important; }",

        /* ---------- 滚动条隐藏 ---------- */
        "::-webkit-scrollbar { display: none !important; width: 0 !important; }",

        /* ---------- 焦点态：三件套（放大浮起 + 描边 + 投影） ---------- */
        "." + HIGHLIGHT_CLASS + " { outline: 4px solid " + CFG.focusColor + " !important;" +
        "outline-offset: 6px !important;" +
        "border-radius: 14px !important;" +
        "transform: scale(" + CFG.focusScale + ") translateY(-6px) !important;" +
        "box-shadow: 0 20px 60px rgba(0,0,0,.6) !important;" +
        "z-index: 10 !important;" +
        "transition: transform " + CFG.focusTransition + " ease, box-shadow " + CFG.focusTransition + " ease !important; }",
        /* 聚光灯：焦点存在时其余卡片压暗 */
        "body[data-gtv-focus-active] a.no-underline:not(." + HIGHLIGHT_CLASS + ") { filter: brightness(" + CFG.focusDim + ") !important; }",
        ".xgplayer-controls ." + HIGHLIGHT_CLASS + ", .xg-inner-controls ." + HIGHLIGHT_CLASS + " { transform: scale(1.45) !important; }",

        /* ---------- 顶栏淡入淡出（配合 TV_NAV trap） ---------- */
        "header { transition: opacity .2s ease !important; }"
      ].join("\n");
      (doc.head || doc.documentElement).appendChild(themeStyle);

      /* 背景层：img backdrop + 渐变遮罩（一次性创建） */
      if (!doc.getElementById("gtv-backdrop")) {
        var bd = doc.createElement("img");
        bd.id = "gtv-backdrop";
        (doc.body || doc.documentElement).appendChild(bd);
        var fade = doc.createElement("div");
        fade.id = "gtv-backdrop-fade";
        (doc.body || doc.documentElement).appendChild(fade);
      }
    }

    /* 焦点变化时更新背景（供 setHighlight 调用） */
    function updateBackdrop(el) {
      var bd = doc.getElementById("gtv-backdrop");
      if (!bd) return;
      var img = el && (el.tagName === "IMG" ? el : el.querySelector("img"));
      var src = img ? (img.currentSrc || img.src) : "";
      if (!src) { bd.classList.remove("on"); return; }
      if (bd.getAttribute("src") !== src) bd.setAttribute("src", src);
      bd.classList.add("on");
    }

    function removeThemeStyle() {
      var el = doc.getElementById("__fnos_tv_theme");
      if (el && el.parentNode) el.parentNode.removeChild(el);
      var bd = doc.getElementById("gtv-backdrop");
      if (bd && bd.parentNode) bd.parentNode.removeChild(bd);
      var fade = doc.getElementById("gtv-backdrop-fade");
      if (fade && fade.parentNode) fade.parentNode.removeChild(fade);
      themeStyle = null;
    }
    ensureThemeStyle();

    // ========================================================================
    // TV_FOCUS_JS：焦点治理（P2）
    // ========================================================================
    var styleEl = null;
    function ensureStyle() {
      if (styleEl) return;
      styleEl = doc.createElement("style");
      styleEl.id = STYLE_ID;
      styleEl.textContent = "." + HIGHLIGHT_CLASS + "{" +
        "outline:" + cfg.outlineWidth + " solid " + cfg.highlightColor + "!important;" +
        "outline-offset:" + cfg.outlineOffset + "!important;" +
        "box-shadow:" + cfg.boxShadow + "!important;" +
        "border-radius:8px!important;" +
        "}";
      (doc.head || doc.documentElement).appendChild(styleEl);
    }
    function removeStyle() {
      if (styleEl && styleEl.parentNode) styleEl.parentNode.removeChild(styleEl);
      styleEl = null;
    }

    var zones = [], layers = [], activeLayer = null, activeZone = null, activeEl = null, lastNavTime = 0;
    var observer = null, keyListener = null, keyUpListener = null;
    var _seekKey = null, _seekTimer = null;
    var elements = [];

    function canNav() { return Date.now() - lastNavTime >= cfg.navThrottleMs; }
    function markNav() { lastNavTime = Date.now(); }

    function collectFocusables(container) {
      var sel = "button, a, input, select, textarea, [tabindex], " +
                '[role="button"], [role="link"], [role="checkbox"], [role="menuitem"], [role="tab"], [onclick]';
      var list = [];
      try {
        var nodes = container.querySelectorAll(sel);
        for (var i = 0; i < nodes.length; i++) {
          var el = nodes[i];
          if (isVisible(el)) list.push(el);
        }
      } catch (e) {}
      return list;
    }

    // 元素过滤：视口排除、装饰性排除、父子去重
    // 有文本/图片的元素不受尺寸限制；无内容的小元素才按 44px 过滤
    function focusableFilter(el) {
      var r = rect(el);
      if (!r) return false;
      if (r.bottom <= 0 || r.top >= innerHeight || r.right <= 0 || r.left >= innerWidth) return false;
      var hasContent = textOf(el).length > 0 || el.getAttribute("aria-label") || el.title;
      var hasImg = el.querySelector("img") ||
        (el.style && el.style.backgroundImage && el.style.backgroundImage !== "none");
      if (!hasContent && !hasImg &&
          el.tagName !== "INPUT" && el.tagName !== "BUTTON" &&
          el.tagName !== "SELECT" && el.tagName !== "TEXTAREA") {
        if (r.w < cfg.minFocusSize || r.h < cfg.minFocusSize) return false;
      }
      return true;
    }

    function collect() {
      var list = [];
      try {
        var nodes = doc.querySelectorAll("button, a, input, select, textarea, [tabindex], [role='button'], [role='link'], [role='checkbox'], [role='menuitem'], [role='tab'], [onclick]");
        for (var i = 0; i < nodes.length; i++) {
          var el = nodes[i];
          if (isVisible(el) && focusableFilter(el)) list.push(el);
        }
      } catch (e) {}
      // 父子去重：只保留最外层可聚焦元素
      var filtered = [];
      for (var i = 0; i < list.length; i++) {
        var outer = list[i];
        var hasFocusableAncestor = false;
        for (var j = 0; j < list.length; j++) {
          if (i === j) continue;
          if (list[j].contains(outer)) { hasFocusableAncestor = true; break; }
        }
        if (!hasFocusableAncestor) filtered.push(outer);
      }
      elements = filtered;
      return filtered;
    }

    function sortByDirection(list, cur, dir) {
      var cc = rect(cur);
      var candidates = [];
      for (var i = 0; i < list.length; i++) {
        var el = list[i];
        if (el === cur) continue;
        var c = rect(el);
        if (!c) continue;
        var ok = false;
        if (dir === "ArrowDown") ok = c.cy > cc.cy + 4;
        if (dir === "ArrowUp") ok = c.cy < cc.cy - 4;
        if (dir === "ArrowRight") ok = c.cx > cc.cx + 4;
        if (dir === "ArrowLeft") ok = c.cx < cc.cx - 4;
        if (!ok) continue;
        // 网格导航：优先选同一行/列的最近元素，次选选距离最近的
        var score;
        if (dir === "ArrowDown" || dir === "ArrowUp") {
          // 垂直方向：先按 cy 差距，再按 cx 差距
          score = Math.abs(c.cy - cc.cy) * 100 + Math.abs(c.cx - cc.cx);
        } else {
          // 水平方向：先按 cx 差距，再按 cy 差距
          score = Math.abs(c.cx - cc.cx) * 100 + Math.abs(c.cy - cc.cy);
        }
        candidates.push({ el: el, score: score });
      }
      candidates.sort(function (a, b) { return a.score - b.score; });
      return candidates.length ? candidates[0].el : null;
    }

    /* ---- TV_NAV v2：行式导航 + header trap + 滚动补偿 ---- */
    /* header 里的元素（搜索框/头像/设置）只有当焦点已经在 header 内才可达；
       从内容区按上永远停在第一行，不会跳到搜索框。 */
    function inHeader(el) {
      /* 真机实测：飞牛影视顶栏不是 <header>，而是 div.relative.z-[2].h-[80px]；
         匹配特征类 + 原生 header 双保险。 */
      var n = el;
      while (n && n !== doc.body) {
        var tag = (n.tagName || "").toLowerCase();
        if (tag === "header") return true;
        var cls = n.className || "";
        if (typeof cls === "string" &&
            (cls.indexOf("top-bar") >= 0 ||
             (cls.indexOf("h-[80px]") >= 0 && cls.indexOf("z-[2]") >= 0))) return true;
        n = n.parentElement;
      }
      return false;
    }
    function rowTop(el) {
      var r = rect(el);
      return r ? r.cy : 0;
    }
    /* 把候选元素按「逻辑行」分组：cy 相差 < 120px 视为同一行 */
    function buildRows() {
      var rows = [];
      var sorted = elements.slice().sort(function (a, b) { return rowTop(a) - rowTop(b); });
      var lastCy = -1e9;
      sorted.forEach(function (el) {
        var cy = rowTop(el);
        if (cy - lastCy > 120) { rows.push([]); }
        rows[rows.length - 1].push(el);
        lastCy = cy;
      });
      return rows;
    }
    function navigate(dir) {
      if (!canNav()) return;
      markNav();
      ensureStyle();
      collect();
      if (elements.length === 0) return;
      var cur = doc.activeElement;
      if (!cur || cur === doc.body || elements.indexOf(cur) < 0) {
        /* 初始焦点：跳过 header，落在内容区第一个元素 */
        var skipHeader = elements.filter(function (e) { return !inHeader(e); });
        cur = (skipHeader[0] || elements[0]);
      }
      var curInHeader = inHeader(cur);
      var pool = elements;
      if (curInHeader) {
        /* 焦点在顶栏：任何方向键都直接回内容区 */
        pool = elements.filter(function (e) { return !inHeader(e); });
        cur = pool[0];
        setHighlight(cur);
        ensureVisible(cur);
        return;
      }
      if (dir === "ArrowUp" || dir === "ArrowDown") {
        /* 行式导航：上下只在内容元素间切行 */
        pool = elements.filter(function (e) { return !inHeader(e); });
      }
      var next = sortByDirection(pool, cur, dir);
      if (!next) {
        /* 边界回绕（行内左右循环；上下到顶不动） */
        if (dir === "ArrowLeft") next = pool[pool.length - 1];
        else if (dir === "ArrowRight") next = pool[0];
        else if (dir === "ArrowDown") next = pool[pool.length - 1];
        else next = pool[0];
        if (dir === "ArrowUp" && rowTop(next) > rowTop(cur)) next = null;  /* 第一行按上不动 */
      }
      if (next && next !== cur) setHighlight(next);
      ensureVisible(next || cur);
    }

    function ensureVisible(el) {
      if (!el) return;
      var r = rect(el);
      if (!r) return;
      if (r.top < 100 || r.bottom > innerHeight - 100 || r.left < 40 || r.right > innerWidth - 40) {
        /* 平滑滚动补偿：目标卡滚到「居中偏下 1/3」（tvOS 风格） */
        try {
          var scroller = el.scrollParent ? el.scrollParent() : null;
          el.scrollIntoView({ block: "center", inline: "nearest", behavior: "smooth" });
        } catch (e) {}
      }
    }

    function clearHighlight(el) {
      if (!el) return;
      el.classList.remove(HIGHLIGHT_CLASS);
      try { el.style.outline = ""; el.style.outlineOffset = ""; el.style.boxShadow = ""; } catch (e) {}
      try { el.removeAttribute(ACTIVE_DATA); } catch (e) {}
    }
    function setHighlight(el) {
      if (activeEl && activeEl !== el) clearHighlight(activeEl);
      activeEl = el;
      if (!el || el === doc.body) {
        try { doc.body.removeAttribute("data-gtv-focus-active"); } catch (e) {}
        return;
      }
      el.classList.add(HIGHLIGHT_CLASS);
      try { el.setAttribute(ACTIVE_DATA, "1"); } catch (e) {}
      try { doc.body.setAttribute("data-gtv-focus-active", "1"); } catch (e) {}
      try { updateBackdrop(el); } catch (e) {}
      try { el.focus({ preventScroll: true }); } catch (e) { try { el.focus(); } catch (e2) {} }
    }

    function onKeyDown(e) {
      // 直播应用（8765）整体让路：它有自己的电视式按键处理（上下=换台、
      // 左=频道列表、右=设置、OK=暂停）。注入层的点播按键模型在这里
      // 会 preventDefault 拦截方向键并抢占焦点，破坏直播的遥控体验。
      if (NOINJECT_HOST.test(location.host)) return;
      // 焦点在输入框/文本域时：电视式字段导航。
      // Down/Up = 下一/上一表单字段（登录页 用户名→密码，浏览器原生 Down 在
      // 单行 input 里不做字段切换，遥控器必须有这个语义）。
      // Left/Right/字符/Enter/Backspace 放行给浏览器原生行为。
      var ae0 = doc.activeElement;
      if (ae0 && (ae0.tagName === "INPUT" || ae0.tagName === "TEXTAREA" ||
                  ae0.isContentEditable)) {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          var fields = [].slice.call(document.querySelectorAll(
            "input,textarea,select")).filter(function(el){
              return el.offsetWidth > 0 && el.type !== "hidden" &&
                     el.type !== "checkbox" && el.type !== "radio" &&
                     !el.disabled && !el.readOnly;});
          if (fields.length > 1) {
            var ci = fields.indexOf(ae0);
            var ni = ci + (e.key === "ArrowDown" ? 1 : -1);
            if (ni < 0) ni = fields.length - 1;
            if (ni >= fields.length) ni = 0;
            try { fields[ni].focus({preventScroll: false}); } catch (err) {}
            try { fields[ni].scrollIntoView({block: "center"}); } catch (err) {}
            e.preventDefault();
          }
          // 单字段表单：不拦（放行原生）
        }
        return;  // 其余按键放行（光标移动、输入、Enter 提交等）
      }
      var key = e.key;
      if (key === "ArrowUp" || key === "ArrowDown" || key === "ArrowLeft" || key === "ArrowRight") {
        // 播放页：上下键 = 唤出/隐藏控制条
        var v = getVideo();
        if (v && (key === "ArrowUp" || key === "ArrowDown")) {
          togglePlayerControls();
          e.preventDefault();
          return;
        }
        // 播放页：左右键 = seek ±10秒（短按）；长按 >500ms 后每 200ms 连续 seek ±5秒
        if (v && (key === "ArrowLeft" || key === "ArrowRight")) {
          if (e.repeat) {
            // 键盘自动重复：如果已在长按重复模式，忽略（由定时器处理）
            e.preventDefault();
            return;
          }
          var v = getVideo();
          if (v) {
            var delta = key === "ArrowLeft" ? -10 : 10;
            v.currentTime = Math.max(0, Math.min(v.duration, v.currentTime + delta));
          }
          _seekKey = key;
          // 500ms 后进入长按连续 seek 模式
          _seekTimer = setTimeout(function () {
            _seekTimer = setInterval(function () {
              var vv = getVideo();
              if (vv) {
                var d = _seekKey === "ArrowLeft" ? -5 : 5;
                vv.currentTime = Math.max(0, Math.min(vv.duration, vv.currentTime + d));
                updatePlayerUI();
              }
            }, 200);
          }, 500);
          e.preventDefault();
          return;
        }
        navigate(key);
        e.preventDefault();
        return;
      }
      if (key === "Enter") {
        // 播放页：OK 键 = 暂停/继续 + 唤出/隐藏控制条
        var v = getVideo();
        if (v) {
          v.paused ? v.play() : v.pause();
          togglePlayerControls();
          e.preventDefault();
          return;
        }
        var act = doc.activeElement;
        if (act && act !== doc.body && typeof act.click === "function") { act.click(); }
        e.preventDefault();
        return;
      }
      if (key === "Backspace") { e.preventDefault(); return; }
    }
    function onKeyUp(e) {
      var key = e.key;
      if (key === "ArrowLeft" || key === "ArrowRight") {
        if (_seekKey === key) {
          _seekKey = null;
          if (_seekTimer) {
            clearTimeout(_seekTimer);
            clearInterval(_seekTimer);
            _seekTimer = null;
          }
        }
        e.preventDefault();
      }
    }
    function installKeyListener() { doc.addEventListener("keydown", onKeyDown, true); doc.addEventListener("keyup", onKeyUp, true); }
    function uninstallKeyListener() { doc.removeEventListener("keydown", onKeyDown, true); doc.removeEventListener("keyup", onKeyUp, true); }

    function installObserver() {
      observer = new MutationObserver(function (mutations) {
        var changed = false;
        for (var i = 0; i < mutations.length; i++) {
          var m = mutations[i];
          for (var j = 0; j < m.addedNodes.length; j++) {
            var n = m.addedNodes[j];
            if (n.nodeType !== 1) continue;
            try {
              if (n.matches && n.matches("button, a, input, [tabindex], [role='button'], [role='link'], [onclick]")) { changed = true; break; }
              if (n.querySelectorAll && n.querySelectorAll("button, a, input, [tabindex], [role='button'], [role='link'], [onclick]").length > 0) { changed = true; break; }
            } catch (e) {}
          }
          if (changed) break;
        }
        if (!changed) return;
        if (activeEl && !doc.body.contains(activeEl)) {
          activeEl = null;
          var first = collect()[0];
          if (first) setHighlight(first);
        } else {
          collect();
        }
      });
      observer.observe(doc.documentElement, { childList: true, subtree: true });
    }
    function uninstallObserver() { if (observer) { observer.disconnect(); observer = null; } }

    var _pushState_orig, _replaceState_orig;
    // 注意：onRouteChange 必须是模块级函数。早期把它写在 installRouteListener
    // 内部，uninstallRouteListener 在闭包外引用不到它，destroy() 时抛
    // ReferenceError，导致 style/主题层/控制条全部残留（清理链中断）。
    function onRouteChange() {
      clearHighlight(activeEl); activeEl = null; elements = [];
      setTimeout(function () { collect(); var first = elements[0]; if (first) setHighlight(first); }, 0);
    }
    function installRouteListener() {
      _pushState_orig = window.history.pushState;
      _replaceState_orig = window.history.replaceState;
      window.history.pushState = function () { _pushState_orig.apply(window.history, arguments); onRouteChange(); };
      window.history.replaceState = function () { _replaceState_orig.apply(window.history, arguments); onRouteChange(); };
      window.addEventListener("popstate", onRouteChange);
    }
    function uninstallRouteListener() {
      if (_pushState_orig) window.history.pushState = _pushState_orig;
      if (_replaceState_orig) window.history.replaceState = _replaceState_orig;
      window.removeEventListener("popstate", onRouteChange);
    }

    function bindZone(container, opts) {
      opts = opts || {};
      var z = {
        id: opts.id || "zone-" + zones.length,
        container: container,
        itemSelector: opts.item || 'button, a, input, [tabindex], [role="button"], [role="link"]',
        strategy: opts.strategy || "geometry",
        columns: opts.columns || 1,
        elements: null
      };
      zones.push(z);
      if (!activeZone) activeZone = z;
      return z;
    }
    function openLayer(id, opts) {
      opts = opts || {};
      var layer = { id: id, priority: opts.priority || 0, zones: [], saveLastFocused: opts.saveLastFocused !== false };
      layers.push(layer);
      layers.sort(function (a, b) { return b.priority - a.priority; });
      activeLayer = layer;
      return layer;
    }
    function closeLayer(id) {
      for (var i = 0; i < layers.length; i++) {
        if (layers[i].id === id) { layers.splice(i, 1); break; }
      }
      activeLayer = layers.length ? layers[0] : null;
    }

    // ========================================================================
    // TV_PLAYER_JS：播放器层（P4）—— 自定义控制条 + 播放页状态机
    // ========================================================================
    var playerCtrl = null;
    var playerState = "playing"; // playing | controls
    var playerHideTimer = null;
    var videoEl = null;

    function getVideo() {
      if (videoEl) return videoEl;
      videoEl = doc.querySelector("video");
      return videoEl;
    }

    function isPlayingPage() {
      var v = getVideo();
      if (!v) return false;
      var r = rect(v);
      return r && r.w >= innerWidth * 0.9 && r.h >= innerHeight * 0.9;
    }

    function createPlayerControls() {
      if (playerCtrl) return playerCtrl;
      playerCtrl = doc.createElement("div");
      playerCtrl.id = "__fnos_tv_player_ctrls";
      playerCtrl.innerHTML = [
        '<div class="top">',
        '  <button class="btn" data-act="back" aria-label="返回">←</button>',
        '  <span class="title"></span>',
        '</div>',
        '<div class="bottom">',
        '  <button class="btn" data-act="prev" aria-label="上一集">⏮</button>',
        '  <button class="btn" data-act="toggle" aria-label="暂停/继续">▶</button>',
        '  <button class="btn" data-act="next" aria-label="下一集">⏭</button>',
        '  <div class="progress">',
        '    <div class="bar"><div class="fill"></div></div>',
        '  </div>',
        '  <span class="time">00:00 / 00:00</span>',
        '  <button class="btn" data-act="speed" aria-label="倍速">1.0x</button>',
        '  <button class="btn" data-act="episodes" aria-label="选集">选集</button>',
        '  <button class="btn" data-act="volume" aria-label="音量">🔊</button>',
        '</div>'
      ].join("");
      playerCtrl.style.cssText = [
        "position: fixed; bottom: 0; left: 0; right: 0; height: 80px;",
        "background: rgba(0,0,0,0.85); color: #fff; z-index: 9999;",
        "display: flex; flex-direction: column; align-items: center; justify-content: center;",
        "font-size: " + tpx("label", 18) + "; pointer-events: auto; opacity: 1; transition: opacity .3s ease;"
      ].join(";");
      var btnStyle = "width:48px;height:48px;margin:0 8px;background:rgba(255,255,255,0.15);border:none;border-radius:8px;color:#fff;font-size:" + tpx("body", 22) + ";cursor:pointer;";
      playerCtrl.querySelectorAll("button.btn").forEach(function (b) { b.style.cssText = btnStyle; });
      playerCtrl.querySelector(".top").style.cssText = "width:100%;display:flex;align-items:center;justify-content:space-between;padding:0 20px;box-sizing:border-box;";
      playerCtrl.querySelector(".bottom").style.cssText = "width:100%;display:flex;align-items:center;justify-content:center;gap:8px;padding:8px 20px;box-sizing:border-box;flex-wrap:wrap;";
      playerCtrl.querySelector(".progress").style.cssText = "flex:1;height:12px;background:#333;border-radius:6px;margin:0 12px;position:relative;cursor:pointer;overflow:hidden;";
      playerCtrl.querySelector(".bar").style.cssText = "width:100%;height:8px;background:#666;border-radius:4px;position:absolute;top:2px;left:0;";
      playerCtrl.querySelector(".fill").style.cssText = "width:0%;height:100%;background:#4aa3ff;border-radius:4px;transition:width .2s;";
      playerCtrl.querySelector(".time").style.cssText = "margin:0 12px;min-width:110px;text-align:center;";
      doc.body.appendChild(playerCtrl);

      playerCtrl.querySelectorAll("button.btn").forEach(function (b) {
        b.addEventListener("click", function () {
          var act = b.getAttribute("data-act");
          var v = getVideo();
          switch (act) {
            case "back": window.history.back(); break;
            case "toggle": if (v) { v.paused ? v.play() : v.pause(); } break;
            case "prev": if (v) { v.currentTime = Math.max(0, v.currentTime - 10); } break;
            case "next": if (v) { v.currentTime = Math.min(v.duration, v.currentTime + 10); } break;
            case "speed": break;
            case "episodes": break;
            case "volume": if (v) { v.muted = !v.muted; } break;
          }
          updatePlayerUI();
          resetPlayerHideTimer();
        });
      });
      playerCtrl.querySelector(".progress").addEventListener("click", function (ev) {
        var v = getVideo();
        if (!v) return;
        var r = playerCtrl.querySelector(".bar").getBoundingClientRect();
        var pct = (ev.clientX - r.left) / r.width;
        v.currentTime = Math.max(0, Math.min(v.duration, v.duration * pct));
        updatePlayerUI();
      });

      return playerCtrl;
    }

    function showPlayerControls() {
      if (!getVideo()) return;
      createPlayerControls();
      playerCtrl.style.opacity = "1";
      playerState = "controls";
      updatePlayerUI();
      resetPlayerHideTimer();
    }
    function hidePlayerControls() {
      if (playerCtrl) { playerCtrl.style.opacity = "0"; }
      playerState = "playing";
      if (playerHideTimer) { clearTimeout(playerHideTimer); playerHideTimer = null; }
    }
    function togglePlayerControls() {
      if (playerState === "controls") hidePlayerControls();
      else showPlayerControls();
    }
    function resetPlayerHideTimer() {
      if (playerHideTimer) clearTimeout(playerHideTimer);
      playerHideTimer = setTimeout(hidePlayerControls, 5000);
    }
    function updatePlayerUI() {
      var v = getVideo();
      if (!v || !playerCtrl) return;
      var tEl = playerCtrl.querySelector(".time");
      var fill = playerCtrl.querySelector(".fill");
      var toggle = playerCtrl.querySelector('[data-act="toggle"]');
      function fmt(t) {
        t = Math.max(0, t);
        var m = Math.floor(t / 60), s = Math.floor(t % 60);
        return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
      }
      if (tEl) tEl.textContent = fmt(v.currentTime) + " / " + fmt(v.duration || 0);
      if (fill && v.duration) fill.style.width = (v.currentTime / v.duration * 100) + "%";
      if (toggle) toggle.textContent = v.paused ? "▶" : "⏸";
    }

    function initPlayerLayer() {
      if (!isPlayingPage()) return;
      var native = doc.querySelector(".xgplayer-controls, .xg-top-bar");
      if (native) { native.style.opacity = "0"; native.style.pointerEvents = "none"; }
      dbg("player layer initialized");
    }

    function destroyPlayer() {
      if (playerCtrl && playerCtrl.parentNode) playerCtrl.parentNode.removeChild(playerCtrl);
      playerCtrl = null; videoEl = null;
      if (playerHideTimer) { clearTimeout(playerHideTimer); playerHideTimer = null; }
    }

    // ========================================================================
    // 自毁
    // ========================================================================
    function destroy() {
      clearHighlight(activeEl); activeEl = null; elements = [];
      zones = []; layers = []; activeLayer = null; activeZone = null;
      uninstallKeyListener(); uninstallObserver(); uninstallRouteListener();
      removeStyle(); removeThemeStyle(); destroyPlayer();
      try { delete window.__fnosTVInjected; } catch (e) { window.__fnosTVInjected = undefined; }
      try { delete window.__fnosTV; } catch (e) { window.__fnosTV = undefined; }
    }

    // ========================================================================
    // 公开 API
    // ========================================================================
    window.__fnosTV = {
      version: VERSION,
      focus: setHighlight,
      refresh: collect,
      navigate: navigate,
      bindZone: bindZone,
      openLayer: openLayer,
      closeLayer: closeLayer,
      destroy: destroy,
      togglePlayer: togglePlayerControls,
      enabled: true
    };

    // ========================================================================
    // 初始化
    // ========================================================================
    function init() {
      // 直播应用（8765）：只应用主题样式，跳过整套网页焦点系统（collect/
      // keyListener/observer/播放器层）——直播页 player.js 自己管理焦点和按键，
      // 注入层的点播焦点模型在这里会抢焦点、拦方向键、常驻 OSD。
      if (isLiveHost()) {
        try { ensureThemeStyle(); } catch (e) {}
        return;
      }
      try { ensureThemeStyle(); } catch (e) { dbg("theme style failed", e); }
      /* TV_NAV：注入瞬间就把站点塞进顶栏的焦点赶出来（不等 600ms） */
      try {
        if (document.activeElement && inHeader(document.activeElement)) {
          document.activeElement.blur();
        }
      } catch (e) {}
      try { collect(); } catch (e) { dbg("collect failed", e); }
      try { installKeyListener(); } catch (e) { dbg("key listener failed", e); }
      try { installObserver(); } catch (e) { dbg("observer failed", e); }
      try { installRouteListener(); } catch (e) { dbg("route listener failed", e); }
      try { initPlayerLayer(); } catch (e) { dbg("player layer failed", e); }

      setTimeout(function () {
        collect();
        var el = doc.activeElement;
        if (el && el !== doc.body && elements.indexOf(el) >= 0 && !inHeader(el)) {
          setHighlight(el);
        } else {
          /* TV_NAV：初始焦点若被站点放进顶栏，先 blur，再落到内容区第一个卡片 */
          if (el && inHeader(el)) { try { el.blur(); } catch (e) {} }
          var content = elements.filter(function (e) { return !inHeader(e); });
          var first = content[0] || elements[0];
          if (first) setHighlight(first);
        }
      }, 600);
    }


    /* TV_NAV：焦点守卫——站点自己的代码（搜索自动聚焦等）会把焦点抢进 header；
       只要用户当前高亮在内容卡片上，就把焦点拉回来。
       直播应用（8765）不启用：它有自己的焦点管理（侧栏频道/设置行聚焦），
       这里的"拉回高亮卡片"会把侧栏焦点抢走，导致遥控器上下移动几步就断。 */
    if (NOINJECT_HOST.test(location.host)) return;
    setInterval(function () {
      if (!activeEl || activeEl === doc.body) return;
      var activeInHdr = document.activeElement && inHeader(document.activeElement);
      var highlightInHdr = inHeader(activeEl);
      if (activeInHdr && !highlightInHdr) {
        /* 焦点被站点抢进顶栏：拉回高亮卡片 */
        try { document.activeElement.blur(); } catch (e) {}
        try { activeEl.focus({ preventScroll: true }); } catch (e) {}
      } else if (!activeInHdr && !highlightInHdr &&
                 document.activeElement !== activeEl &&
                 typeof activeEl.focus === "function") {
        try { activeEl.focus({ preventScroll: true }); } catch (e) {}
      }
    }, 1200);
    // 页面卸载 / 隐藏时自毁
    window.addEventListener("beforeunload", destroy);
    window.addEventListener("pagehide", destroy);

    if (doc.readyState === "loading") {
      doc.addEventListener("DOMContentLoaded", function(){
        setTimeout(init, 50);
      });
    } else {
      setTimeout(init, 50);
    }
})();
