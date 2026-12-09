/* fnos TV 登录助手：由相册 TV 页发起，带账号口令跳到官方登录页后自动完成登录。
 *
 * 工作方式（全部在页面内，不经任何服务端）：
 *   1. 相册 TV 页收集账号口令后，把 web 视图导航到
 *      https://<nas>/login#tvu=<user>&tvp=<pass>&tvback=<相册页地址>
 *   2. 本脚本在 /login 页读到 hash 里的口令（hash 不会被发送到服务端）
 *   3. 填表 + 点击「登录」，成功后跳回 tvback（相册页）
 *
 * 之所以在页面里做：飞牛登录走 WebSocket 请求协议签发 ticket，
 * 服务端 curl 无法复现（/app/ticket 会返回 invalid ticket）。
 */
(function () {
  "use strict";

  function bcn(tag, data) {
    try {
      var s = typeof data === "string" ? data : JSON.stringify(data);
      if (s.length > 400) s = s.slice(0, 400);
      new Image().src = "http://127.0.0.1:8799/log?t=" + tag + "&d=" + encodeURIComponent(s);
    } catch (e) {}
  }

  var path = location.pathname || "";
  var hash = location.hash || "";

  if (path !== "/login" && path !== "/signin") return;
  if (hash.indexOf("tvu=") < 0) return;
  // 只在真的走 TV 登录流程时才上报，普通页面零请求（上报本身也是排查手段）。
  // 安全：绝不回传 hash 内容——hash 形如 #tvu=<user>&tvp=<pass>，
  // 前 40 个字符往往已经把明文口令带出去了。
  bcn("lh", "load " + path);

  var params = {};
  hash.replace(/^#/, "").split("&").forEach(function (kv) {
    var i = kv.indexOf("=");
    if (i > 0) {
      var k = kv.slice(0, i), raw = kv.slice(i + 1);
      try { params[k] = decodeURIComponent(raw); }
      catch (e) { params[k] = raw; }   // 非法 % 序列不再中断整个助手
    }
  });
  var user = params.tvu || "";
  var pass = params.tvp || "";
  var back = params.tvback || "";
  // tvback 来自 hash，可被构造：只放行常规页面地址，挡掉 javascript:/data:
  if (/^\s*(javascript|data|vbscript):/i.test(back)) back = "";
  if (!user || !pass) { bcn("lh", "missing creds"); return; }
  // 审计 2026-11-24：口令已经读进内存，立刻把 hash 从地址栏/历史里抹掉。
  // 不改的话，#tvu=...&tvp=... 会留在浏览器历史里，任何能读历史的途径都能拿到。
  try { history.replaceState(null, "", location.pathname + location.search); } catch (e) {}

  function setVal(el, v) {
    try {
      var proto = el.tagName === "TEXTAREA"
        ? window.HTMLTextAreaElement.prototype
        : window.HTMLInputElement.prototype;
      var desc = Object.getOwnPropertyDescriptor(proto, "value");
      desc.set.call(el, v);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } catch (e) {
      el.value = v;
    }
  }

  function visibleInputs() {
    var all = [].slice.call(document.querySelectorAll("input"));
    return all.filter(function (el) {
      if (el.type === "checkbox" || el.type === "hidden" || el.type === "radio") return false;
      if (el.disabled || el.readOnly) return false;
      return el.offsetParent !== null || el.getClientRects().length > 0;
    });
  }

  function clickLogin() {
    var cands = [].slice.call(document.querySelectorAll("button"));
    for (var i = 0; i < cands.length; i++) {
      var t = (cands[i].textContent || "").replace(/\s/g, "");
      if (t === "登录" || t === "登入" || t.toLowerCase() === "login") {
        if (!cands[i].disabled) { cands[i].click(); return true; }
      }
    }
    return false;
  }

  var waited = 0;
  var t1 = setInterval(function () {
    waited += 300;
    var ins = visibleInputs();
    if (ins.length >= 2) {
      clearInterval(t1);
      setVal(ins[0], user);
      setVal(ins[1], pass);
      // 勾上「保持登录」：浏览器会在本地存长期令牌，之后可自动续期，
      // 免得每次开机都要重新输入
      try {
        var boxes = document.querySelectorAll("input[type=checkbox]");
        for (var bi = 0; bi < boxes.length; bi++) {
          if (!boxes[bi].checked) { boxes[bi].click(); break; }
        }
      } catch (e) {}
      setTimeout(function () {
        var clicked = clickLogin();
        bcn("lh", "filled=" + ins.length + " clicked=" + clicked);
        var n = 0;
        var t2 = setInterval(function () {
          n++;
          if (location.pathname !== "/login") {
            clearInterval(t2);
            bcn("lh", "login-ok " + location.pathname);
            if (back) {
              location.href = back + (back.indexOf("?") >= 0 ? "&" : "?") + "justlogin=1";
            }
            return;
          }
          // 登录失败通常会保留页面并弹出错误提示，尽量把提示也带走
          if (n === 6) {
            var msg = "";
            var errs = [].slice.call(document.querySelectorAll("[class*=error],[class*=Error],[role=alert]"));
            for (var k = 0; k < errs.length; k++) {
              var s = (errs[k].textContent || "").trim();
              if (s && s.length < 60) { msg = s; break; }
            }
            if (msg) {
              bcn("lh", "login-err " + msg);
              // 口令失效：带 loginfail=1 回相册页，那边会清掉记住的口令并弹面板
              clearInterval(t2);
              if (back) location.href = back + (back.indexOf("?") >= 0 ? "&" : "?") + "loginfail=1";
            }
          }
          if (n > 80) {
            clearInterval(t2);
            bcn("lh", "login-timeout");
            if (back) location.href = back + (back.indexOf("?") >= 0 ? "&" : "?") + "loginfail=1";
          }
        }, 500);
      }, 400);
      return;
    }
    if (waited > 20000) { clearInterval(t1); bcn("lh", "no-inputs"); }
  }, 300);
})();