/* fnos TV 文件管理前端：目录网格 + 遥控器导航 + 图片/音频/视频/fpk */
(function () {
  "use strict";

  var el = {
    grid: document.getElementById("grid"),
    crumb: document.getElementById("crumb"),
    parts: document.getElementById("parts"),
    meta: document.getElementById("meta"),
    empty: document.getElementById("empty"),
    error: document.getElementById("error"),
    errorSub: document.getElementById("errorSub"),
    loading: document.getElementById("loading"),
    loadingText: document.getElementById("loadingText"),
    viewer: document.getElementById("viewer"),
    viewerImg: document.getElementById("viewerImg"),
    viewerNav: document.getElementById("viewerNav"),
    viewerInfo: document.getElementById("viewerInfo"),
    audioPlayer: document.getElementById("audioPlayer"),
    audioEl: document.getElementById("audioEl"),
    apName: document.getElementById("apName"),
    apMeta: document.getElementById("apMeta"),
    confirm: document.getElementById("confirm"),
    confirmName: document.getElementById("confirmName"),
    confirmMeta: document.getElementById("confirmMeta"),
    confirmMsg: document.getElementById("confirmMsg"),
    btnCancel: document.getElementById("btnCancel"),
    btnInstall: document.getElementById("btnInstall"),
    btnAc: document.getElementById("btnAc"),
    installing: document.getElementById("installing"),
    installName: document.getElementById("installName"),
    installMsg: document.getElementById("installMsg"),
    btnInstallClose: document.getElementById("btnInstallClose")
  };

  var TILE = 260, GAP = 20, PAD = 64;
  var entries = [];
  var rows = [], pos = [], cur = 0, cols = 5;
  var currentPath = "", parentPath = "", rootLabel = "我的文件", rootPath = "";
  var mountRoot = "", mountName = "";
  var parts = [], curPart = "personal", partIdx = 0;
  var focusSection = "grid";       // grid | parts
  var partFocus = 0;

  var overlay = "none";           // none | viewer | audio | confirm | installing
  var viewerList = [], viewerIdx = 0;
  var audioList = [], audioIdx = 0, audioPlaying = false;
  var confirmEntry = null;
  var installTimer = null;
  var dlgBtn = 0;                 // 对话框焦点按钮下标
  var nasUrl = "";               // NAS 应用中心地址（失败时兜底跳转）

  /* 矢量 SVG 图标：不依赖系统 emoji 字体，真机 WebEngine 也能稳定渲染。 */
  var SVG_PATHS = {
    dir: '<path d="M3 6.5A2.5 2.5 0 0 1 5.5 4h3.6l2 2h7.4A2.5 2.5 0 0 1 21 8.5v8A2.5 2.5 0 0 1 18.5 19h-13A2.5 2.5 0 0 1 3 16.5z" fill="#f5b942"/>',
    remote: '<path d="M4 6.5A2.5 2.5 0 0 1 6.5 4h6.2A2.5 2.5 0 0 1 15.2 6.5V8h2.3A2.5 2.5 0 0 1 20 10.5v6A2.5 2.5 0 0 1 17.5 19H6.5A2.5 2.5 0 0 1 4 16.5z" fill="#4aa3ff"/><path d="M4 12.5h16" stroke="#eaf2f6" stroke-width="1.4" opacity=".8"/><circle cx="8" cy="15.6" r="1.2" fill="#eaf2f6"/><circle cx="12" cy="15.6" r="1.2" fill="#eaf2f6"/>',
    disk: '<rect x="4" y="8" width="16" height="9" rx="2.2" fill="#9d7bff"/><path d="M8 8V6a1.5 1.5 0 0 1 1.5-1.5h5A1.5 1.5 0 0 1 16 6v2" stroke="#9d7bff" stroke-width="1.8" fill="none"/><rect x="7" y="12" width="6" height="1.6" rx=".8" fill="#eaf2f6" opacity=".85"/>',
    image: '<rect x="3" y="4" width="18" height="16" rx="2.5" fill="#4aa3ff"/><circle cx="8.8" cy="10" r="1.7" fill="#eaf2f6"/><path d="M4.5 17l4.4-4.4 3 3 3.6-3.6 4.5 5z" fill="#eaf2f6"/>',
    audio: '<path d="M9 17.5A2.5 2.5 0 1 1 7 15.1V6.8l10-2.4v9.2a2.5 2.5 0 1 1-2 1.6V7.6L9 9.7z" fill="#9d7bff"/>',
    video: '<rect x="3" y="5" width="18" height="14" rx="2.5" fill="#37c9a8"/><path d="M10 9.2l5 2.8-5 2.8z" fill="#0f1a21"/>',
    fpk: '<path d="M12 3l7 3.8v6.4L12 17 5 13.2V6.8z" fill="#f0883e"/><path d="M12 3v14M5 6.8l7 3.8 7-3.8" stroke="#0f1a21" stroke-width="1.2" fill="none"/>',
    other: '<path d="M6 3h8l4 4v13a1.5 1.5 0 0 1-1.5 1.5h-10A1.5 1.5 0 0 1 5 20V4.5A1.5 1.5 0 0 1 6 3z" fill="#8fa8b8"/><path d="M14 3v4h4" fill="#0f1a21" opacity=".25"/><path d="M8.5 12h7M8.5 15h5" stroke="#0f1a21" stroke-width="1.3" opacity=".5"/>',
  };

  function svgIcon(kind) {
    var body = SVG_PATHS[kind] || SVG_PATHS.other;
    return '<svg viewBox="0 0 24 24" width="56" height="56" aria-hidden="true">' + body + '</svg>';
  }

  function calcCols() {
    var w = window.innerWidth - PAD * 2;
    cols = Math.max(2, Math.min(6, Math.floor((w + GAP) / (TILE + GAP))));
    document.documentElement.style.setProperty("--cols", String(cols));
  }

  // 审计 v2 F-18：文件名是外部输入（SMB/U 盘/下载目录都可能放恶意文件名），
  // 拼进 innerHTML 就等于让人在电视上执行任意脚本。所有拼 HTML 的文本
  // No.1 走这个转义函数。
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;",
               "'": "&#39;" }[c];
    });
  }

  function fmtSize(n) {
    if (!n && n !== 0) return "";
    if (n < 1024) return n + " B";
    var u = ["KB", "MB", "GB", "TB"];
    var v = n / 1024, i = 0;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return v.toFixed(v >= 100 ? 0 : 1) + " " + u[i];
  }

  function rawUrl(path) {
    return "/raw?path=" + encodeURIComponent(path);
  }

  function absRaw(path) {
    return location.origin + rawUrl(path);
  }

  function fmtTime(ts) {
    if (!ts) return "";
    var d = new Date(ts * 1000);
    function p(x) { return x < 10 ? "0" + x : "" + x; }
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) +
      " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  /* ---------- 网格渲染 ---------- */
  function buildRows() {
    rows = []; pos = [];
    var row = [];
    entries.forEach(function (e, i) {
      pos.push({ row: rows.length, col: row.length });
      row.push(i);
      if (row.length === cols) { rows.push(row); row = []; }
    });
    if (row.length) rows.push(row);
  }

  function crumbOf(p) {
    if (!p) return rootLabel;
    // 远程挂载/外接存储：进挂载点后第一级显示挂载名（DSH），不是卷号目录
    if (mountRoot && (p === mountRoot || p.indexOf(mountRoot + "/") === 0)) {
      var rel2 = p === mountRoot ? [] : p.slice(mountRoot.length + 1).split("/").filter(Boolean);
      var head = mountName || "远程挂载";
      return rootLabel + " > " + head + (rel2.length ? " > " + rel2.join(" > ") : "");
    }
    if (rootPath && p.indexOf(rootPath) === 0) {
      var rel = p.slice(rootPath.length).replace(/^\/+/, "");
      var segs = rel.split("/").filter(Boolean);
      return rootLabel + (segs.length ? " > " + segs.join(" > ") : "");
    }
    // 外接存储分区：多个挂载根聚合，面包屑只展示末级目录名。
    var base = p.split("/").filter(Boolean);
    return rootLabel + (base.length ? " > " + base[base.length - 1] : "");
  }

  function render() {
    calcCols();
    buildRows();
    el.grid.innerHTML = "";
    entries.forEach(function (e, i) {
      var t = document.createElement("div");
      t.className = "tile";
      t.setAttribute("data-i", String(i));
      var icon = document.createElement("div");
      icon.className = "icon";
      icon.innerHTML = svgIcon(e.kind);
      var label = document.createElement("div");
      label.className = "label";
      label.textContent = e.name;
      var sub = document.createElement("div");
      sub.className = "sub";
      sub.textContent = e.sub || (e.dir ? "文件夹" : (fmtSize(e.size) || ""));
      t.appendChild(icon); t.appendChild(label); t.appendChild(sub);
      el.grid.appendChild(t);
    });
    el.meta.textContent = entries.length ? entries.length + " 项" : "";
    el.crumb.textContent = crumbOf(currentPath);
    if (entries.length) focus(0, true);
  }

  function tileEl(i) {
    return el.grid.querySelector('.tile[data-i="' + i + '"]');
  }

  function focus(i, instant) {
    if (!entries.length) return;
    i = Math.max(0, Math.min(entries.length - 1, i));
    var olds = el.grid.querySelectorAll(".tile.focused");
    for (var k = 0; k < olds.length; k++) olds[k].classList.remove("focused");
    cur = i;
    var t = tileEl(cur);
    if (t) { t.classList.add("focused"); revealTile(t, instant); }
  }

  function revealTile(t, instant) {
    var sc = el.grid.parentElement;
    var sr = sc.getBoundingClientRect(), tr = t.getBoundingClientRect();
    var viewTop = sr.top + 104 + 32, viewBottom = sr.bottom - 48;
    var delta = 0;
    if (tr.top < viewTop) delta = tr.top - viewTop;
    else if (tr.bottom > viewBottom) delta = tr.bottom - viewBottom;
    if (!delta) return;
    if (instant || typeof sc.scrollTo !== "function") sc.scrollTop += delta;
    else sc.scrollBy({ top: delta, behavior: "smooth" });
  }

  function move(dx, dy) {
    if (!entries.length) return;
    var p = pos[cur];
    if (!p) return;
    if (dy) {
      var r = p.row + dy;
      if (r < 0 || r >= rows.length) return;
      var targetRow = rows[r];
      focus(targetRow[Math.min(p.col, targetRow.length - 1)]);
      return;
    }
    var curRow = rows[p.row];
    var c = p.col + dx;
    if (c >= 0 && c < curRow.length) { focus(curRow[c]); return; }
    var nr = p.row + (dx > 0 ? 1 : -1);
    if (nr < 0 || nr >= rows.length) return;
    var row2 = rows[nr];
    focus(dx > 0 ? row2[0] : row2[row2.length - 1]);
  }

  /* ---------- 数据 ---------- */
  function load(path, partKey) {
    el.loading.classList.remove("hidden");
    el.empty.classList.add("hidden");
    el.error.classList.add("hidden");
    if (partKey) curPart = partKey;
    var part = curPart;
    var q = "?part=" + encodeURIComponent(part);
    if (path) q += "&path=" + encodeURIComponent(path);
    fetch("/api/list" + q, { cache: "no-store" })
      .then(function (r) { return r.json().then(function (j) { return { s: r.status, j: j }; }); })
      .then(function (res) {
        el.loading.classList.add("hidden");
        if (!res.j || !res.j.ok) {
          el.error.classList.remove("hidden");
          el.errorSub.textContent = (res.j && res.j.error) || "无法连接文件服务";
          return;
        }
        currentPath = res.j.path || "";
        parentPath = res.j.parent || "";
        rootLabel = res.j.label || "我的文件";
        rootPath = res.j.root || "";
        mountRoot = res.j.mountRoot || "";
        mountName = res.j.mountName || "";
        curPart = res.j.part || part;
        entries = res.j.entries || [];
        if (!entries.length) {
          el.empty.classList.remove("hidden");
          var hint = "这个目录是空的";
          if (!currentPath && curPart === "external") hint = "没有检测到外接存储设备";
          else if (!currentPath && curPart === "remote") hint = "还没有远程挂载";
          el.empty.querySelector(".sub").textContent = hint;
        }
        renderParts();
        render();
      })
      .catch(function () {
        el.loading.classList.add("hidden");
        el.error.classList.remove("hidden");
        el.errorSub.textContent = "无法连接文件服务";
      });
  }

  function fetchPartitions() {
    fetch("/api/partitions", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (j && j.ok && Array.isArray(j.partitions) && j.partitions.length) {
          parts = j.partitions;
          if (!parts.some(function (p) { return p.key === curPart; })) {
            curPart = parts[0].key;
          }
          renderParts();
        }
      })
      .catch(function () {});
  }

  function renderParts() {
    if (!el.parts) return;
    el.parts.innerHTML = "";
    parts.forEach(function (p) {
      var b = document.createElement("button");
      b.className = "part" + (p.key === curPart ? " active" : "");
      b.textContent = p.label;
      b.setAttribute("data-key", p.key);
      el.parts.appendChild(b);
    });
    paintPartsFocus();
  }

  /* 同一时刻只有一个视觉焦点：分区条的蓝框只在焦点真正落在分区条时出现，
     当前所在分区只用底色/文字亮度区分，避免与网格卡片的高亮打架。 */
  /* 切换焦点区：同一时刻只允许一个区域显示焦点高亮。 */
  function setSection(sec) {
    focusSection = sec;
    if (sec === "parts") {
      var olds = el.grid.querySelectorAll(".tile.focused");
      for (var i = 0; i < olds.length; i++) olds[i].classList.remove("focused");
    } else if (entries.length) {
      focus(cur, true);
    }
    paintPartsFocus();
  }

  function paintPartsFocus() {
    if (!el.parts) return;
    var btns = el.parts.querySelectorAll(".part");
    for (var i = 0; i < btns.length; i++) {
      var on = focusSection === "parts" && i === partIdx;
      btns[i].classList.toggle("focused", on);
    }
  }

  function switchPart(key) {
    if (key === curPart) return;
    partIdx = Math.max(0, parts.findIndex(function (p) { return p.key === key; }));
    setSection("parts");
    load("", key);
  }

  /* ---------- 图片查看器 ---------- */
  function openViewer() {
    viewerList = entries.filter(function (e) { return e.kind === "image"; });
    if (!viewerList.length) return;
    var here = entries[cur];
    viewerIdx = Math.max(0, viewerList.indexOf(here));
    overlay = "viewer";
    el.viewer.classList.remove("hidden");
    showViewer();
  }

  function showViewer() {
    var it = viewerList[viewerIdx];
    if (!it) return;
    el.viewerImg.src = rawUrl(it.path);
    el.viewerNav.textContent = (viewerIdx + 1) + " / " + viewerList.length;
    el.viewerInfo.innerHTML = "<span>" + esc(it.name) + "</span>" +
      "<span class='dim'>" + esc(fmtSize(it.size)) + "</span>" +
      "<span class='dim'>" + esc(fmtTime(it.mtime)) + "</span>";
  }

  function closeViewer() {
    overlay = "none";
    el.viewer.classList.add("hidden");
    el.viewerImg.src = "";
  }

  function viewerStep(d) {
    var n = viewerIdx + d;
    if (n < 0 || n >= viewerList.length) return;
    viewerIdx = n; showViewer();
  }

  /* ---------- 音频 ---------- */
  function openAudio() {
    audioList = entries.filter(function (e) { return e.kind === "audio"; });
    if (!audioList.length) return;
    var here = entries[cur];
    audioIdx = Math.max(0, audioList.indexOf(here));
    overlay = "audio";
    el.audioPlayer.classList.remove("hidden");
    playAudioAt(audioIdx);
  }

  function playAudioAt(i) {
    audioIdx = i;
    var it = audioList[i];
    if (!it) return;
    el.audioEl.src = rawUrl(it.path);
    el.apName.textContent = it.name;
    el.apMeta.textContent = fmtSize(it.size) + " · " + fmtTime(it.mtime);
    el.audioEl.play().then(function () { audioPlaying = true; }).catch(function () {});
  }

  function toggleAudio() {
    if (el.audioEl.paused) { el.audioEl.play().catch(function () {}); audioPlaying = true; }
    else { el.audioEl.pause(); audioPlaying = false; }
  }

  function audioStep(d) {
    var n = audioIdx + d;
    if (n < 0) n = 0;
    if (n >= audioList.length) n = audioList.length - 1;
    playAudioAt(n);
  }

  function closeAudio() {
    el.audioEl.pause();
    el.audioEl.src = "";
    overlay = "none";
    el.audioPlayer.classList.add("hidden");
  }

  el.audioEl.addEventListener("ended", function () {
    if (audioIdx < audioList.length - 1) audioStep(1);
    else closeAudio();
  });

  /* ---------- 视频：交给启动器原生 mpv ---------- */
  function handoffVideo(entry) {
    var url = absRaw(entry.path);
    var b64 = btoa(unescape(encodeURIComponent(url)));
    var f = document.createElement("iframe");
    f.style.cssText = "display:none;width:0;height:0;border:0";
    f.src = "fnosnative://play?u=" + encodeURIComponent(b64) + "&t=0";
    document.body.appendChild(f);
    setTimeout(function () { try { f.remove(); } catch (e) {} }, 2000);
  }

  /* ---------- fpk 安装 ---------- */
  function openConfirm(entry) {
    confirmEntry = entry;
    overlay = "confirm";
    dlgBtn = 0;
    el.confirmName.textContent = entry.name;
    el.confirmMeta.textContent = fmtSize(entry.size) + " · " + fmtTime(entry.mtime);
    el.confirmMsg.textContent = "确认安装此应用包？需要向导或许可的包请在应用中心安装。";
    paintDlgButtons();
    el.confirm.classList.remove("hidden");
  }

  function closeConfirm() {
    overlay = "none";
    el.confirm.classList.add("hidden");
    confirmEntry = null;
  }

  function paintDlgButtons() {
    [el.btnCancel, el.btnInstall, el.btnAc].forEach(function (b, i) {
      b.classList.toggle("focused", i === dlgBtn);
    });
  }

  function submitInstall() {
    if (!confirmEntry) return;
    el.confirmMsg.textContent = "正在提交…";
    fetch("/api/install", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: confirmEntry.path })
    }).then(function (r) { return r.json().then(function (j) { return { s: r.status, j: j }; }); })
      .then(function (res) {
        if (!res.j || !res.j.ok) {
          var msg = (res.j && res.j.error) || "提交安装失败";
          el.confirmMsg.textContent = msg;
          return;
        }
        closeConfirm();
        overlay = "installing";
        el.installName.textContent = confirmEntry.name;
        el.installMsg.textContent = "安装中…";
        el.installing.classList.remove("hidden");
        pollInstall(res.j.taskId);
      })
      .catch(function () { el.confirmMsg.textContent = "网络错误，提交失败"; });
  }

  function pollInstall(taskId) {
    if (installTimer) clearInterval(installTimer);
    installTimer = setInterval(function () {
      fetch("/api/install/status?taskId=" + encodeURIComponent(taskId), { cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (j) {
          if (!j || !j.ok) {
            el.installMsg.textContent = (j && j.error) || "状态查询失败";
            return;
          }
          var state = (j.state || "").toLowerCase();
          if (state.indexOf("fail") >= 0 || state.indexOf("error") >= 0 ||
              state.indexOf("denied") >= 0) {
            finishInstall(false, j.message || "安装失败");
          } else if (state === "success" || state === "succ" || state === "done" ||
                     state === "installed" || state === "stop") {
            finishInstall(true, "安装完成");
          } else {
            el.installMsg.textContent = j.message || "安装中…";
          }
        })
        .catch(function () { el.installMsg.textContent = "状态查询失败"; });
    }, 2000);
  }

  function finishInstall(ok, msg) {
    if (installTimer) { clearInterval(installTimer); installTimer = null; }
    el.installMsg.textContent = msg;
    el.btnInstallClose.textContent = ok ? "完成" : "关闭";
  }

  function closeInstalling() {
    if (installTimer) { clearInterval(installTimer); installTimer = null; }
    overlay = "none";
    el.installing.classList.add("hidden");
    load(currentPath);
  }

  /* ---------- 打开条目 ---------- */
  function openEntry(e) {
    if (e.dir) { load(e.path); return; }
    if (e.kind === "image") openViewer();
    else if (e.kind === "audio") openAudio();
    else if (e.kind === "video") handoffVideo(e);
    else if (e.kind === "fpk") openConfirm(e);
  }

  /* ---------- 遥控器 ---------- */
  function onKey(e) {
    var k = e.key;

    if (overlay === "viewer") {
      if (k === "ArrowLeft") { viewerStep(-1); e.preventDefault(); return; }
      if (k === "ArrowRight") { viewerStep(1); e.preventDefault(); return; }
      if (k === "Escape" || k === "Backspace" || k === "BrowserBack") {
        closeViewer(); e.preventDefault(); return;
      }
      if (k === "Enter" || k === " " || k === "Select") {
        el.viewerInfo.classList.toggle("hidden"); e.preventDefault(); return;
      }
      return;
    }

    if (overlay === "audio") {
      if (k === "ArrowLeft") { audioStep(-1); e.preventDefault(); return; }
      if (k === "ArrowRight") { audioStep(1); e.preventDefault(); return; }
      if (k === "Enter" || k === " " || k === "Select") { toggleAudio(); e.preventDefault(); return; }
      if (k === "Escape" || k === "Backspace" || k === "BrowserBack") {
        closeAudio(); e.preventDefault(); return;
      }
      return;
    }

    if (overlay === "confirm") {
      if (k === "ArrowLeft" || k === "ArrowRight") {
        var n = dlgBtn + (k === "ArrowLeft" ? -1 : 1);
        dlgBtn = (n + 3) % 3;
        paintDlgButtons(); e.preventDefault(); return;
      }
      if (k === "Enter" || k === " " || k === "Select") {
        if (dlgBtn === 1) submitInstall();
        else if (dlgBtn === 2) openAppCenter();
        else closeConfirm();
        e.preventDefault(); return;
      }
      if (k === "Escape" || k === "Backspace" || k === "BrowserBack") {
        closeConfirm(); e.preventDefault(); return;
      }
      return;
    }

    if (overlay === "installing") {
      if (k === "Escape" || k === "Backspace" || k === "BrowserBack" ||
          k === "Enter" || k === " " || k === "Select") {
        closeInstalling(); e.preventDefault(); return;
      }
      return;
    }

    if (focusSection === "parts") {
      if (k === "ArrowLeft" || k === "ArrowRight") {
        var pd = k === "ArrowRight" ? 1 : -1;
        var pn = Math.max(0, Math.min(parts.length - 1, partIdx + pd));
        partIdx = pn;
        var pp = parts[pn];
        if (pp) switchPart(pp.key);
        paintPartsFocus();
        e.preventDefault(); return;
      }
      if (k === "ArrowDown" || k === "Enter" || k === " " || k === "Select") {
        setSection("grid"); e.preventDefault(); return;
      }
      return;
    }

    if (k === "ArrowLeft") { move(-1, 0); e.preventDefault(); return; }
    if (k === "ArrowRight") { move(1, 0); e.preventDefault(); return; }
    if (k === "ArrowUp") {
      var p0 = pos[cur];
      // 空目录 / 空分区（如没插盘的外接存储）里没有卡片可站，按上就直接
      // 回分区条，否则用户会被困在空列表里出不去（真机反馈）。
      if (!entries.length || !p0 || p0.row === 0) {
        partIdx = Math.max(0, parts.findIndex(function (p) { return p.key === curPart; }));
        setSection("parts");
      } else {
        move(0, -1);
      }
      e.preventDefault(); return;
    }
    if (k === "ArrowDown") { move(0, 1); e.preventDefault(); return; }
    if (k === "Enter" || k === " " || k === "Select") {
      if (entries[cur]) openEntry(entries[cur]);
      e.preventDefault(); return;
    }
    if (k === "Escape" || k === "Backspace" || k === "BrowserBack") {
      if (parentPath) { load(parentPath); e.preventDefault(); }
      // 根目录：返回 false 交回启动器退出到桌面
      return;
    }
  }

  /* 本页自带完整的按键处理，OK 永远不该唤出启动器的虚拟键盘（页面没有文本输入）。
     启动器的 OK 探测认这个标记，直接跳过弹键盘分支。 */
  window.__fnosTvNoKbd = true;

  document.addEventListener("keydown", onKey, true);

  /* 启动器返回键钩子：先关浮层，已在根目录则交回桌面。 */
  /* 启动器的返回探针认的是 __fnosTvBack（BACK_PROBE_JS），早期这里只挂了
     __tvBack，于是每次按返回都被当成「页面不管」→ 直接弹退出确认，无法逐级
     返回（真机反馈 2026-11-29）。两个名字都挂上，语义一致。 */
  function tvBack() {
    if (overlay === "viewer") { closeViewer(); return true; }
    if (overlay === "audio") { closeAudio(); return true; }
    if (overlay === "confirm") { closeConfirm(); return true; }
    if (overlay === "installing") { closeInstalling(); return true; }
    if (parentPath) { load(parentPath); return true; }
    // 挂载点根目录（DSH / 光鸭云盘…）：回到「远程挂载」的挂载点列表，
    // 而不是直接弹退出确认
    if (currentPath && (curPart === "remote" || curPart === "external")) {
      load(""); return true;
    }
    return false;
  }
  window.__tvBack = tvBack;
  window.__fnosTvBack = tvBack;

  function fetchConfig() {
    fetch("/api/config", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (j && j.ok && j.nasUrl) nasUrl = j.nasUrl;
      })
      .catch(function () {});
  }

  function openAppCenter() {
    if (!nasUrl) return;
    window.location.href = nasUrl + "/#/app-center";
  }

  fetchConfig();
  fetchPartitions();
  load("");
})();
