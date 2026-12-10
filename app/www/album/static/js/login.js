/* fnos TV 相册 · 登录面板
 *
 * 遥控器输入：两行输入框 + 屏幕键盘。提交后把 web 视图导航到飞牛登录页，
 * 由注入的 tv_login_helper.js 在页面内完成真正的登录，再跳回相册。
 */
(function () {
  "use strict";

  var ROOT = null;
  var nasUrl = "";
  var user = "";
  var pass = "";
  var errText = "";
  var busy = false;
  var shift = false;
  var targetField = "user";

  var ROWS = [];
  var cur = { r: 0, c: 0 };

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function keyRows() {
    function mapLetters(s) {
      return s.split("").map(function (c) {
        var ch = shift ? c.toUpperCase() : c;
        return { k: "char", ch: ch, label: ch };
      });
    }
    return [
      mapLetters("1234567890"),
      mapLetters("qwertyuiop"),
      mapLetters("asdfghjkl@"),
      mapLetters("zxcvbnm._-"),
      [
        { k: "shift", label: shift ? "abc" : "ABC" },
        { k: "space", label: "空格" },
        { k: "back", label: "删除" },
        { k: "clear", label: "清空" }
      ]
    ];
  }

  function buildRows() {
    ROWS = [
      [{ k: "field", which: "user", label: "用户名" }],
      [{ k: "field", which: "pass", label: "密码" }]
    ].concat(keyRows());
    ROWS.push([
      { k: "cancel", label: "取消" },
      { k: "submit", label: "登录" }
    ]);
  }

  function render() {
    if (!ROOT) return;
    buildRows();
    var box = ROOT.querySelector(".lg-box");
    box.innerHTML = "";

    box.appendChild(el("div", "lg-title", "登录飞牛账号"));
    box.appendChild(el("div", "lg-sub", "登录一次，桌面上的应用共用这个登录态"));

    ROWS.forEach(function (row, ri) {
      var rEl = el("div", "lg-row" + (ri < 2 ? " lg-row-field" : ""));
      row.forEach(function (cell, ci) {
        var c;
        if (cell.k === "field") {
          c = el("div", "lg-field");
          c.appendChild(el("span", "lg-field-label", cell.label));
          var val = el("span", "lg-field-value");
          if (cell.which === "user") {
            val.textContent = user || "点 OK 输入";
            if (!user) val.className += " lg-placeholder";
          } else {
            val.textContent = pass ? new Array(pass.length + 1).join("●") : "点 OK 输入";
            if (!pass) val.className += " lg-placeholder";
          }
          c.appendChild(val);
        } else {
          c = el("div", "lg-key", cell.label);
          if (cell.k === "submit") c.className += " lg-key-primary";
          if (cell.k !== "char") c.className += " lg-key-fn";
        }
        c.setAttribute("data-r", String(ri));
        c.setAttribute("data-c", String(ci));
        if (cell.k === "field") {
          c.addEventListener("mouseenter", function () { targetField = cell.which; });
        }
        rEl.appendChild(c);
      });
      box.appendChild(rEl);
    });

    var msg = el("div", "lg-msg", busy ? "正在登录…" : errText);
    if (!busy && !errText) msg.className += " lg-hidden";
    box.appendChild(msg);

    paint();
  }

  function paint() {
    if (!ROOT) return;
    var all = ROOT.querySelectorAll(".lg-cell-focus");
    for (var i = 0; i < all.length; i++) all[i].classList.remove("lg-cell-focus");
    var cells = ROOT.querySelectorAll(".lg-box [data-r]");
    for (var j = 0; j < cells.length; j++) {
      if (+cells[j].getAttribute("data-r") === cur.r && +cells[j].getAttribute("data-c") === cur.c) {
        cells[j].classList.add("lg-cell-focus");
        if (+cells[j].getAttribute("data-r") === 0) targetField = "user";
        if (+cells[j].getAttribute("data-r") === 1) targetField = "pass";
      }
    }
  }

  function move(dx, dy) {
    if (dy) {
      var nr = cur.r + dy;
      if (nr < 0 || nr >= ROWS.length) return;
      cur.r = nr;
      cur.c = Math.min(cur.c, ROWS[nr].length - 1);
      paint();
      return;
    }
    // 键盘区左右不跨行（跨行会误把焦点带进输入框，输入目标字段就乱了）
    var nc = cur.c + dx;
    if (nc < 0) nc = 0;
    if (nc >= ROWS[cur.r].length) nc = ROWS[cur.r].length - 1;
    if (nc === cur.c) return;
    cur.c = nc;
    paint();
  }

  function typeChar(ch) {
    errText = "";
    if (targetField === "user") user += ch; else pass += ch;
    render();
  }

  function activate() {
    if (busy) return;
    var cell = ROWS[cur.r][cur.c];
    var k = cell.k;
    if (k === "field") {
      cur.r = 2;
      cur.c = Math.min(cur.c, ROWS[2].length - 1);
      paint();
      return;
    }
    if (k === "char") { typeChar(cell.ch); return; }
    if (k === "space") { typeChar(" "); return; }
    if (k === "back") {
      if (targetField === "user") user = user.slice(0, -1); else pass = pass.slice(0, -1);
      render();
      return;
    }
    if (k === "clear") {
      if (targetField === "user") user = ""; else pass = "";
      render();
      return;
    }
    if (k === "shift") { shift = !shift; render(); return; }
    if (k === "cancel") { hide(); return; }
    if (k === "submit") submit();
  }

  function submit() {
    if (!user || !pass) { errText = "请先填写用户名和密码"; render(); return; }
    if (!nasUrl) { errText = "未检测到飞牛网关地址"; render(); return; }
    busy = true;
    errText = "";
    render();
    // 审计 v2 F-09：口令只走 POST 落盘到相册后端，由后端**服务端**登录并把
    // 会话写回浏览器；绝不再拼 /login#tvu=<pass> 这种把明文放进 URL 的跳转
    // （URL 会进浏览器历史、地址栏和崩溃快照）。后端登录失败会 302 回本页
    // 并带 loginfail=1，那边会弹出「账号或密码不正确」。
    var dest = "/api/auto-login?back=" + encodeURIComponent(location.pathname);
    var done = false;
    function go() {
      if (done) return;
      done = true;
      location.href = dest;
    }
    try {
      fetch("/api/creds", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: user, password: pass })
      }).then(go, go);
    } catch (e) {
      go();
    }
    setTimeout(go, 800);
  }

  function onKey(e) {
    if (!ROOT) return;
    var k = e.key;
    var used = true;
    if (k === "ArrowLeft") move(-1, 0);
    else if (k === "ArrowRight") move(1, 0);
    else if (k === "ArrowUp") move(0, -1);
    else if (k === "ArrowDown") move(0, 1);
    else if (k === "Enter" || k === " " || k === "Select") activate();
    else used = false;
    if (used) { e.preventDefault(); e.stopPropagation(); }
  }

  function show() {
    if (ROOT) return;
    ROOT = el("div", "lg-overlay");
    ROOT.appendChild(el("div", "lg-box"));
    document.getElementById("app").appendChild(ROOT);
    cur = { r: 0, c: 0 };
    targetField = "user";
    render();
    document.addEventListener("keydown", onKey, true);
  }

  function hide() {
    if (!ROOT) return;
    document.removeEventListener("keydown", onKey, true);
    var node = ROOT;
    ROOT = null;
    if (node.parentNode) node.parentNode.removeChild(node);
  }

  window.__albumShowLogin = function (opts) {
    nasUrl = (opts && opts.nasUrl) || nasUrl;
    errText = (opts && opts.error) || "";
    busy = false;
    show();
  };

  window.__albumLoginBack = function () {
    if (ROOT) { hide(); return true; }
    return false;
  };

  window.__albumLoginOpen = function () { return !!ROOT; };
})();
