/* fnos TV 原生焦点层 v1 —— 海报+标题是一个焦点单元，网格 (row,col) 精确移动。
 * 本文件被 fnos-tv-launcher.py 读取并拼进 TV_INJECT_JS。
 * 设计原则：网页 DOM 只作数据源；焦点由本层全权管理，不依赖 document.activeElement。
 */
(function () {
  "use strict";
  // 登录页不跑重型注入：tv_inject/tv_native/tv_player_remote 加起来 66KB，
  // 在 NAS 的 Vue 登录页上会拖慢首屏（实测表单要 30 多秒才渲染出来），
  // 登录页只需要 tv_login_helper.js。
  if (/^\/(login|signin)/.test(location.pathname)) return;

  var doc = window.document;
  var TYPO = (window.__FNTV_TYPO && window.__FNTV_TYPO.roles) ||
    { caption: 16, label: 18, body: 22, subtitle: 26, title: 30, heading: 40, display: 46 };
  function tpx(name, fallback) { return ((TYPO[name] || fallback) + "px"); }
  var TVG = { overlay: null, grid: [], row: 0, col: 0, visible: false, sideItems: [], sideRow: 0, sideActive: false };

  function tvScrape() {
    var all = doc.querySelectorAll(".continue-card-root, .library-card-root, .card-root");
    var cards = [];
    all.forEach(function (c) {
      var r = c.getBoundingClientRect();
      if (r.width < 50) return;
      var img = c.querySelector("img");
      var link = c.querySelector("a") || c.closest("a");
      var parent = c.parentElement;
      var text = parent ? (parent.textContent || "").replace(/\s+/g, " ").trim() : "";
      var kind = c.className.indexOf("continue") >= 0 ? "continue"
               : c.className.indexOf("library") >= 0 ? "library" : "poster";
      cards.push({
        imgSrc: img ? (img.currentSrc || img.src || "") : "",
        href: link ? (link.getAttribute("href") || "") : "",
        kind: kind,
        x: r.left, y: r.top,
        title: text.slice(0, 40)
      });
    });
    cards.sort(function (a, b) { return a.y - b.y || a.x - b.x; });
    var rows = [];
    var lastY = -1e9;
    cards.forEach(function (c) {
      if (c.y - lastY > 120) rows.push([]);
      rows[rows.length - 1].push(c);
      lastY = c.y;
    });
    return rows;
  }

  function tvBuildOverlay(rows) {
    if (TVG.overlay) TVG.overlay.remove();
    var ov = doc.createElement("div");
    ov.id = "gtv-native";
    var css = [
      "#gtv-native { position: fixed; inset: 0; z-index: 2147483000; background: #0d0f12;",
      "  display: flex; color: #f2f3f5; overflow: hidden; font-size: " + tpx("body", 22) + "; }",
      "#gtv-native .gtv-side { width: 280px; padding: 72px 0 72px 64px; flex-shrink: 0;",
      "  display: flex; flex-direction: column; gap: 10px; }",
      "#gtv-native .gtv-side-item { padding: 16px 24px; border-radius: 12px; font-size: " + tpx("subtitle", 26) + ";",
      "  color: #9aa0a6; }",
      "#gtv-native .gtv-side-item.gtv-side-hl { background: rgba(255,255,255,.12); color: #fff; }",
      "#gtv-native .gtv-side-item.gtv-side-active { color: #4aa3ff; }",
      "#gtv-native .gtv-main { flex: 1; padding: 64px 64px 64px 48px; overflow-y: auto;",
      "  display: flex; flex-direction: column; gap: 44px; }",
      "#gtv-native .gtv-row-title { font-size: " + tpx("title", 30) + "; font-weight: 600; margin-bottom: 10px; }",
      "#gtv-native .gtv-cells { display: flex; gap: 36px; }",
      "#gtv-native .gtv-cell { display: flex; flex-direction: column; align-items: center;",
      "  border-radius: 16px; transition: transform .12s ease, filter .2s ease;",
      "  will-change: transform; }",
      "#gtv-native .gtv-cell img { display: block; border-radius: 12px; object-fit: cover; }",
      "#gtv-native .gtv-cell-title { font-size: " + tpx("body", 22) + "; color: #f2f3f5; margin-top: 12px;",
      "  max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }",
      "#gtv-native .gtv-hl { transform: scale(1.06); outline: 4px solid #4aa3ff;",
      "  outline-offset: 8px; box-shadow: 0 24px 64px rgba(0,0,0,.65); }",
      "#gtv-native .gtv-cell:not(.gtv-hl) { filter: brightness(.5); }",
      "#gtv-backdrop2 { position: fixed; inset: -80px; width: calc(100% + 160px);",
      "  height: calc(100% + 160px); object-fit: cover; opacity: 0;",
      "  transition: opacity .6s ease; filter: blur(70px) brightness(.25) saturate(1.3); }",
      "#gtv-backdrop2.on { opacity: 1; }"
    ].join("\n");
    var st = doc.createElement("style");
    st.textContent = css;
    ov.appendChild(st);

    var bd = doc.createElement("img");
    bd.id = "gtv-backdrop2";
    ov.appendChild(bd);

    var side = doc.createElement("div");
    side.className = "gtv-side";
    ["首页", "收藏", "全部", "电影", "电视节目", "电视直播", "其他"].forEach(function (t, i) {
      var it = doc.createElement("div");
      it.className = "gtv-side-item" + (i === 0 ? " gtv-side-active" : "");
      it.textContent = t;
      side.appendChild(it);
    });
    TVG.sideItems = Array.prototype.slice.call(side.children);
    ov.appendChild(side);

    var main = doc.createElement("div");
    main.className = "gtv-main";
    var rowTitles = ["继续观看", "媒体库", "全部影视"];
    rows.forEach(function (row, ri) {
      if (!row.length) return;
      var rEl = doc.createElement("div");
      rEl.className = "gtv-row";
      var tEl = doc.createElement("div");
      tEl.className = "gtv-row-title";
      tEl.textContent = rowTitles[ri] || "影视";
      rEl.appendChild(tEl);
      var wrap = doc.createElement("div");
      wrap.className = "gtv-cells";
      row.forEach(function (card) {
        var cell = doc.createElement("div");
        cell.className = "gtv-cell";
        var img = doc.createElement("img");
        if (card.imgSrc) {
          img.src = card.imgSrc;
        } else {
          /* 无海报卡片（如媒体库入口）：品牌色渐变占位 */
          img.style.background = "linear-gradient(135deg,#1d4ed8,#0e7490)";
        }
        img.style.width = card.kind === "poster" ? "300px" : "440px";
        img.style.height = card.kind === "poster" ? "450px" : "248px";
        var cap = doc.createElement("div");
        cap.className = "gtv-cell-title";
        cap.textContent = card.title || "未命名";
        cap.style.width = card.kind === "poster" ? "300px" : "440px";
        cell.appendChild(img);
        cell.appendChild(cap);
        cell.__card = card;
        wrap.appendChild(cell);
      });
      rEl.appendChild(wrap);
      main.appendChild(rEl);
    });
    ov.appendChild(main);
    (doc.body || doc.documentElement).appendChild(ov);
    TVG.overlay = ov;
  }

  function tvCollectCells() {
    TVG.grid = [];
    TVG.overlay.querySelectorAll(".gtv-row").forEach(function (rEl) {
      TVG.grid.push(Array.prototype.slice.call(rEl.querySelectorAll(".gtv-cell")));
    });
  }

  function tvApplyFocus() {
    TVG.grid.forEach(function (row) {
      row.forEach(function (cell) { cell.classList.remove("gtv-hl"); });
    });
    var row = TVG.grid[TVG.row];
    if (!row) return;
    var cell = row[Math.min(TVG.col, row.length - 1)];
    if (!cell) return;
    cell.classList.add("gtv-hl");
    var bd = doc.getElementById("gtv-backdrop2");
    var img = cell.querySelector("img");
    if (bd && img && img.src) {
      if (bd.getAttribute("src") !== img.src) bd.setAttribute("src", img.src);
      bd.classList.add("on");
    }
    try { cell.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (e) {}
  }

  function tvShow() {
    var rows = tvScrape();
    tvBuildOverlay(rows);
    tvCollectCells();
    TVG.row = 0; TVG.col = 0;
    if (TVG.grid[0] && TVG.grid[0].length) {
      TVG.grid[0][0].classList.add("gtv-hl");
      var bd = doc.getElementById("gtv-backdrop2");
      var im = TVG.grid[0][0].querySelector("img");
      if (bd && im && im.src) { bd.setAttribute("src", im.src); bd.classList.add("on"); }
    }
    doc.documentElement.style.overflow = "hidden";
    TVG.visible = true;
  }

  function tvHide() {
    if (TVG.overlay) TVG.overlay.style.display = "none";
    TVG.visible = false;
    doc.documentElement.style.overflow = "";
  }

  function tvMove(dr, dc) {
    if (!TVG.grid.length) return;
    var nr = Math.max(0, Math.min(TVG.grid.length - 1, TVG.row + dr));
    if (nr !== TVG.row) TVG.col = 0;
    TVG.row = nr;
    var row = TVG.grid[TVG.row];
    if (row && row.length) {
      TVG.col = Math.max(0, Math.min(row.length - 1, TVG.col + dc));
    }
    tvApplyFocus();
  }

  function tvActivate() {
    var row = TVG.grid[TVG.row];
    var cell = row && row[TVG.col];
    if (cell && cell.__card && cell.__card.href) {
      tvHide();
      window.location.assign(cell.__card.href);
    }
  }

  function tvSidebarMove(d) {
    TVG.sideRow = Math.max(0, Math.min(TVG.sideItems.length - 1, TVG.sideRow + d));
    TVG.sideItems.forEach(function (it, i) {
      it.classList.toggle("gtv-side-hl", i === TVG.sideRow);
    });
  }

  window.__fnosTVNative = {
    show: tvShow, hide: tvHide, move: tvMove, activate: tvActivate,
    sideMove: tvSidebarMove,
    state: function () {
      return { visible: TVG.visible, row: TVG.row, col: TVG.col,
               rows: TVG.grid.length,
               rowLens: TVG.grid.map(function (r) { return r.length; }) };
    }
  };
})();
