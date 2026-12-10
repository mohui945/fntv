/* fnos TV 相册前端：时间线网格 + 遥控器导航 + 大图浏览 */
(function () {
  "use strict";

  // 相册整页没有原生输入框（登录面板自带屏幕键盘），OK 键一律是
  // 「打开/进入」，不需要启动器的虚拟键盘。真机 2026-11-29：打开相册
  // 出错时按 OK，下半屏浮出一个虚拟键盘，正是这里没人认领 OK。
  try { window.__fnosTvNoKbd = true; } catch (e) {}

  var el = {
    loading: document.getElementById("loading"),
    timeline: document.getElementById("timeline"),
    scroller: document.getElementById("scroller"),
    meta: document.getElementById("meta"),
    empty: document.getElementById("empty"),
    error: document.getElementById("error"),
    errorSub: document.getElementById("errorSub"),
    viewer: document.getElementById("viewer"),
    viewerImg: document.getElementById("viewerImg"),
    viewerInfo: document.getElementById("viewerInfo"),
    viewerNav: document.getElementById("viewerNav")
  };

  var TILE = 268, GAP = 20, PAD = 64, WATER = 120;
  var days = [];      // [{day, items:[...]}]
  var flat = [];      // 所有照片（按显示顺序）
  var rows = [];      // 行 -> [flatIndex...]
  var pos = [];       // flatIndex -> {row, col}
  var cur = 0;        // 当前聚焦的 flat 下标
  var cols = 6;
  var inViewer = false;
  var viewerIdx = 0;
  var infoVisible = false;

  function calcCols() {
    var w = window.innerWidth - PAD * 2;
    var target = 260;                    // 目标瓦片宽度（CSS px）
    cols = Math.max(2, Math.min(8, Math.floor((w + GAP) / (target + GAP))));
    document.documentElement.style.setProperty("--cols", String(cols));
  }

  function pad2(n) { return n < 10 ? "0" + n : "" + n; }

  // 审计 v2 F-18：照片名来自 NAS 上的文件名（可能是别人传上来的），
  // 拼进 innerHTML 会在电视上执行脚本。拼 HTML 的文本一律过 esc()。
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;",
               "'": "&#39;" }[c];
    });
  }

  function fmtDay(day) {
    var p = day.split("-");
    if (p.length !== 3) return day;
    var d = new Date(+p[0], +p[1] - 1, +p[2]);
    var wk = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];
    return { label: (+p[1]) + "月" + (+p[2]) + "日", week: wk[d.getDay()] };
  }

  function fmtTime(t) {
    if (!t || t.length < 16) return "";
    return t.slice(11, 16);
  }

  function buildRows() {
    flat = [];
    rows = [];
    pos = [];
    days.forEach(function (d) {
      var row = [];
      d.items.forEach(function (it) {
        var idx = flat.length;
        flat.push(it);
        pos.push({ row: rows.length, col: row.length });
        row.push(idx);
        if (row.length === cols) { rows.push(row); row = []; }
      });
      if (row.length) rows.push(row);
    });
  }

  function render() {
    calcCols();
    buildRows();
    el.timeline.innerHTML = "";
    var gi = 0;
    days.forEach(function (d) {
      var f = fmtDay(d.day);
      var sec = document.createElement("section");
      sec.className = "day";
      var head = document.createElement("div");
      head.className = "day-head";
      head.innerHTML = "<span>" + esc(f.label) + "</span>" +
        "<span class=\"weekday\">" + esc(f.week) + "</span>" +
        "<span class=\"count\">" + esc(d.items.length) + " 张</span>";
      sec.appendChild(head);
      var rowEl = document.createElement("div");
      rowEl.className = "row";
      d.items.forEach(function (it) {
        var t = document.createElement("div");
        t.className = "tile";
        t.setAttribute("data-i", String(gi));
        var img = document.createElement("img");
        img.loading = "lazy";
        img.decoding = "async";
        img.src = "/thumb?id=" + it.id + "&s=s";
        img.alt = "";
        img.addEventListener("error", function () {
          this.style.display = "none";
          if (this.parentNode) this.parentNode.classList.add("noimg");
        });
        t.appendChild(img);
        if (it.category === "video") {
          var b = document.createElement("div");
          b.className = "badge";
          b.textContent = "视频";
          t.appendChild(b);
        }
        rowEl.appendChild(t);
        gi++;
      });
      sec.appendChild(rowEl);
      el.timeline.appendChild(sec);
    });
    el.meta.textContent = flat.length ? flat.length + " 张照片" : "";
    if (flat.length) focus(0, true);
  }

  function tileEl(i) {
    return el.timeline.querySelector('.tile[data-i="' + i + '"]');
  }

  function focus(i, instant) {
    if (!flat.length) return;
    i = Math.max(0, Math.min(flat.length - 1, i));
    var olds = el.timeline.querySelectorAll(".tile.focused");
    for (var k = 0; k < olds.length; k++) olds[k].classList.remove("focused");
    cur = i;
    var t = tileEl(cur);
    if (t) {
      t.classList.add("focused");
      revealTile(t, instant);
    }
  }

  // 让目标格子完整露出来（顶栏是绝对定位盖在上面的，scrollIntoView 的
  // block:"nearest" 会把「半个身子藏在顶栏后面」当成已可见，不滚——表现就是
  // 按到最上一排只看到半行、最下一排也只看到半行。这里自己算可视区间。
  function revealTile(t, instant) {
    var sc = el.scroller;
    if (!sc) return;
    var scRect = sc.getBoundingClientRect();
    var tRect = t.getBoundingClientRect();
    // 顶栏 104px + 内容上留白 128px（#scroller padding-top），再留 8px 呼吸
    var viewTop = scRect.top + 104 + 32;
    // 底部留出焦点的发光/放大空间
    var viewBottom = scRect.bottom - 48;
    var delta = 0;
    if (tRect.top < viewTop) {
      delta = tRect.top - viewTop;
    } else if (tRect.bottom > viewBottom) {
      delta = tRect.bottom - viewBottom;
    }
    if (!delta) return;
    if (instant || typeof sc.scrollTo !== "function") {
      sc.scrollTop += delta;
    } else {
      sc.scrollBy({ top: delta, behavior: "smooth" });
    }
  }

  function move(dx, dy) {
    if (!flat.length) return;
    var p = pos[cur];
    if (!p) return;
    if (dy) {
      var r = p.row + dy;
      if (r < 0 || r >= rows.length) return;
      var targetRow = rows[r];
      var col = Math.min(p.col, targetRow.length - 1);
      focus(targetRow[col]);
      return;
    }
    var curRow = rows[p.row];
    var c = p.col + dx;
    if (c >= 0 && c < curRow.length) { focus(curRow[c]); return; }
    // 越过行首/行尾：跳到相邻行的对应端
    var nr = p.row + (dx > 0 ? 1 : -1);
    if (nr < 0 || nr >= rows.length) return;
    var row2 = rows[nr];
    focus(dx > 0 ? row2[0] : row2[row2.length - 1]);
  }

  /* ---------- 大图 ---------- */
  function openViewer() {
    if (!flat.length) return;
    inViewer = true;
    viewerIdx = cur;
    el.viewer.classList.remove("hidden");
    showViewer();
  }

  function showViewer() {
    var it = flat[viewerIdx];
    if (!it) return;
    el.viewerImg.src = "/orig?id=" + it.id;
    el.viewerNav.textContent = (viewerIdx + 1) + " / " + flat.length;
    var bits = [];
    bits.push("<span>" + esc(it.name || "") + "</span>");
    bits.push("<span class=\"dim\">" + esc((it.time || "").replace(/:/g, "-")) + "</span>");
    if (it.w && it.h) {
      bits.push("<span class=\"dim\">" + esc(it.w) + " × " + esc(it.h) + "</span>");
    }
    if (it.mp) bits.push("<span class=\"dim\">" + esc(it.mp) + "</span>");
    el.viewerInfo.innerHTML = bits.join("");
    el.viewerInfo.classList.toggle("hidden", !infoVisible);
  }

  function closeViewer() {
    inViewer = false;
    el.viewer.classList.add("hidden");
    el.viewerImg.src = "";
    focus(cur, true);
  }

  function viewerStep(d) {
    var n = viewerIdx + d;
    if (n < 0 || n >= flat.length) return;
    viewerIdx = n;
    cur = n;
    showViewer();
  }

  /* ---------- 数据 ---------- */
  var nasUrl = "";
  var needLogin = false;
  var hasCreds = false;
  var loadRetry = 0;
  // 刚从登录页跳回来：Chromium 落盘新 cookie 有延迟，多等一会儿再判定未登录
  var justLoggedIn = /[?&]justlogin=1/.test(location.search);
  var maxLoadRetry = justLoggedIn ? 90 : 6;   // Chromium 批量落盘 cookie 最慢约 60s
  var RETRY_MS = justLoggedIn ? 1000 : 1200;
  var loginFailed = /[?&]loginfail=1/.test(location.search);

  function fetchStatus() {
    return fetch("/api/status", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        nasUrl = (j && j.nasUrl) || nasUrl;
        hasCreds = !!(j && j.hasCreds);
        return j;
      })
      .catch(function () { return null; });
  }

  function autoLogin() {
    return fetch("/api/creds", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || !j.saved) return false;
        // 密码不再经 JS 中转：由服务端用已保存的凭据直接 302 到登录页，
        // 避免明文口令出现在任何 JSON 响应体里（本机进程曾可直接读取）。
        location.href = "/api/auto-login?back=" +
          encodeURIComponent(location.pathname);
        return true;
      })
      .catch(function () { return false; });
  }

  function clearCreds() {
    return fetch("/api/creds/clear", { method: "POST" }).catch(function () {});
  }

  function showLogin(force) {
    needLogin = true;
    el.loading.classList.add("hidden");
    el.empty.classList.add("hidden");
    el.error.classList.add("hidden");
    var err = "";
    if (loginFailed) {
      // 记住的账号口令登录失败：清掉，别再自动重试，改成手动输入
      loginFailed = false;
      hasCreds = false;
      clearCreds();
      err = "已保存的账号密码登录失败，请重新输入";
    }
    // 每个页面实例只自动登录一次：口令错/服务端一直 401 时不能无限跳转
    var triedAuto = false;
    try { triedAuto = sessionStorage.getItem("albumAutoLogin") === "1"; } catch (e) {}
    // 有记住的账号口令时，先尝试静默自动登录
    if (!force && hasCreds && !err && !triedAuto && !/[?&]login=1/.test(location.search)) {
      try { sessionStorage.setItem("albumAutoLogin", "1"); } catch (e) {}
      autoLogin().then(function (started) {
        if (!started && window.__albumShowLogin) {
          window.__albumShowLogin({ nasUrl: nasUrl });
        }
      });
      return;
    }
    if (window.__albumShowLogin) {
      window.__albumShowLogin({ nasUrl: nasUrl, error: err });
    }
  }

  function load() {
    el.loading.classList.remove("hidden");
    fetch("/api/photos", { cache: "no-store" })
      .then(function (r) { return r.json().then(function (j) { return { s: r.status, j: j }; }); })
      .then(function (res) {
        el.loading.classList.add("hidden");
        if (!res.j || !res.j.ok) {
          if (res.s === 401) {
            // 刚登录回来时后端可能还没读到新 cookie：先重试几次再判定未登录
            if (loadRetry < maxLoadRetry) {
              loadRetry += 1;
              el.loading.classList.remove("hidden");
              var lt = document.getElementById("loadingText");
              if (lt) lt.textContent = justLoggedIn ? "登录成功，正在恢复…" : "";
              setTimeout(load, RETRY_MS);
              return;
            }
            loadRetry = 0;
            showLogin(false);
            return;
          }
          el.error.classList.remove("hidden");
          el.errorSub.textContent = "服务未就绪，按 OK 重试";
          return;
        }
        loadRetry = 0;
        var lt0 = document.getElementById("loadingText");
        if (lt0) lt0.textContent = "";
        if (justLoggedIn) {
          // 成功进网格：把 justlogin 从地址栏去掉，避免后续刷新继续长等待
          justLoggedIn = false;
          maxLoadRetry = 6;
          try { history.replaceState(null, "", location.pathname); } catch (e) {}
        }
        days = res.j.days || [];
        if (!days.length) {
          el.empty.classList.remove("hidden");
          return;
        }
        render();
      })
      .catch(function () {
        el.loading.classList.add("hidden");
        el.error.classList.remove("hidden");
        el.errorSub.textContent = "无法连接相册服务";
      });
  }

  /* ---------- 遥控器 ---------- */
  function onKey(e) {
    var k = e.key;
    if (inViewer) {
      if (k === "ArrowLeft") { viewerStep(-1); e.preventDefault(); return; }
      if (k === "ArrowRight") { viewerStep(1); e.preventDefault(); return; }
      if (k === "Escape" || k === "Backspace" || k === "BrowserBack") {
        closeViewer(); e.preventDefault(); return;
      }
      if (k === "Enter" || k === " " || k === "Select") {
        infoVisible = !infoVisible;
        el.viewerInfo.classList.toggle("hidden", !infoVisible);
        e.preventDefault(); return;
      }
      return;
    }
    if (k === "ArrowLeft") { move(-1, 0); e.preventDefault(); return; }
    if (k === "ArrowRight") { move(1, 0); e.preventDefault(); return; }
    if (k === "ArrowUp") { move(0, -1); e.preventDefault(); return; }
    if (k === "ArrowDown") { move(0, 1); e.preventDefault(); return; }
    if (k === "Enter" || k === " " || k === "Select") {
      if (!el.error.classList.contains("hidden")) { location.reload(); e.preventDefault(); return; }
      openViewer();
      e.preventDefault();
      return;
    }
  }

  document.addEventListener("keydown", onKey, true);

  /* launcher 返回键探测入口：返回 true 表示已在页内处理（大图已关闭），
     false 表示交回 launcher 回主页。 */
  window.__albumBack = function () {
    if (window.__albumLoginBack && window.__albumLoginBack()) return true;
    if (inViewer) { closeViewer(); return true; }
    return false;
  };

  // 启动器的返回探针（BACK_PROBE_JS）只认 __fnosTvBack / __fnosTvRoot 这两个名字。
  // 之前这里只挂了 __albumBack，探针问不到人，返回键就落到 Chromium 的历史记录上
  // ——相册的登录流程会把 NAS 登录页走一遍再跳回来，历史里正好存着飞牛 web UI，
  // 于是「打开相册→返回」直接掉到 NAS 网页桌面（真机 2026-12-08 反馈）。
  window.__fnosTvBack = window.__albumBack;
  // 大图/登录面板都不在时就是相册首页：返回键＝（提示后）回电视桌面，不碰历史。
  window.__fnosTvRoot = true;

  window.addEventListener("resize", function () {
    var before = cols;
    calcCols();
    if (cols !== before && flat.length) {
      var keepDay = (flat[cur] || {}).day;
      render();
      for (var i = 0; i < flat.length; i++) {
        if (flat[i].day === keepDay) { focus(i, true); break; }
      }
    }
  });

  fetchStatus().then(function () {
    if (/[?&]login=1/.test(location.search)) { showLogin(true); return; }
    load();
  });
})();