#!/usr/bin/env bash
# L0 静态检查：不启动任何 GUI，30 秒内跑完，用来挡住"改回去了"这类回归。
#
# 这里的每一条都对应一次真机事故。注释里写清楚"为什么"，否则下一个人
# 会觉得这些检查多余，然后顺手删掉。
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
LAUNCHER="$ROOT/app/server/fnos-tv-launcher.py"
LAUNCHER_INPUT="$ROOT/app/server/fnos_tv_launcher_input.py"
MANIFEST="$ROOT/manifest"
README="$ROOT/README.md"

FAIL=0
ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; }
bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL+1)); }
skip() { printf '  \033[33mSKIP\033[0m  %s\n' "$1"; }

# has <正则> <文件> <说明>：必须匹配到
has() {
  if grep -Eq "$1" "$2"; then ok "$3"; else bad "$3"; fi
}
# hasnt <正则> <文件> <说明>：必须匹配不到
hasnt() {
  if grep -Eq "$1" "$2"; then bad "$3"; else ok "$3"; fi
}

echo "== 1. 语法与编译"
if /usr/bin/python3 -m py_compile "$LAUNCHER" "$ROOT/app/server/panel.py"; then
  ok "python 编译通过（启动器 + 面板）"
else
  bad "python 编译失败"
fi

echo "== 2. 四套路由必须只剩一套（1.5.x 的根因）"
hasnt 'QShortcut\(' "$LAUNCHER" "没有窗口级 QShortcut（会抢在事件过滤器之前吃掉 Esc/F11）"
hasnt 'self\.sendEvent\(' "$LAUNCHER" "没有 self.sendEvent 自我重入（1.5.40 列表页递归崩溃）"
hasnt 'KeyboardEvent\(' "$LAUNCHER_INPUT" "按键路由模块不伪造 KeyboardEvent（无默认动作，滚不动页面）"
has   'def route_key\(page, kbd_visible, key' "$LAUNCHER_INPUT" "存在唯一纯函数路由表 route_key()"
has   'installEventFilter\(self\)' "$LAUNCHER" "应用级事件过滤器被安装"

echo "== 3. 应用页必须真的进 stack（1.5.38 按 OK 无反应）"
has 'self\.stack\.addWidget\(self\.web\)' "$LAUNCHER" "web 视图被加入 QStackedWidget"
has 'self\.web\.setPage\(self\.page\)' "$LAUNCHER" "web 视图使用自定义 page/profile（Cookie 才持久化）"

echo "== 4. 死代码与版本一致性"
hasnt 'def bridge_js' "$LAUNCHER" "已删除依赖未注册 webChannel 的死函数 bridge_js"
hasnt 'def handle_remote_key' "$LAUNCHER" "已删除无人调用且会 NameError 的 handle_remote_key"
hasnt '^VERSION = "' "$LAUNCHER" "版本号不再硬编码（唯一来源 = manifest）"
if [ -f "$MANIFEST" ]; then
  V="$(grep -m1 -E '^version[[:space:]]*=' "$MANIFEST" | sed -E 's/^[^=]*=[[:space:]]*//')"
  GOT="$(QT_QPA_PLATFORM=offscreen /usr/bin/python3 - "$LAUNCHER" <<'PY'
import importlib.util, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[1])))
spec = importlib.util.spec_from_file_location("tv", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print(mod.VERSION)
PY
)"
  if [ "$GOT" = "$V" ]; then
    ok "启动器读到的版本 = manifest 版本（$V）"
  else
    bad "版本不一致：manifest=$V，启动器=$GOT"
  fi
else
  skip "没有 manifest，跳过版本一致性"
fi

echo "== 5. 安全边界"
has '_url_allowed' "$LAUNCHER" "应用清单 URL 有 scheme 白名单（拒绝 file:// 等）"
hasnt 'setAttribute\(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True\)' \
  "$LAUNCHER" "没有放开本地文件访问"

echo "== 6. 文档与代码一致"
if [ -f "$README" ]; then
  if grep -q 'PageDown' "$README"; then
    has 'Key_PageDown' "$LAUNCHER" "README 写了 PageDown，代码里真的实现了"
  else
    skip "README 未提及 PageDown"
  fi
else
  skip "没有 README"
fi

echo "== 7. 测试可观测性"
has 'FNOS_TV_TEST' "$LAUNCHER" "测试状态口由 FNOS_TV_TEST 控制（默认关闭）"
has 'QHostAddress.SpecialAddress.LocalHost' "$LAUNCHER" "状态口只绑回环地址"

echo "== 8. 飞牛影视注入模块（只对 /v/ 页面注入，页面卸载自毁）"
INJECT="$ROOT/app/server/tv_inject.js"
if [ -f "$INJECT" ]; then
  ok "注入模块文件存在（app/server/tv_inject.js）"
else
  bad "注入模块文件缺失（app/server/tv_inject.js）"
fi
has   'TV_INJECT_JS' "$LAUNCHER" "launcher 中嵌入 TV_INJECT_JS 注入模块"
has   'def _is_film_page' "$LAUNCHER" "存在 _is_film_page 页面判定"
has   'url\.path\(\)\.startswith\("/v/"\)' "$LAUNCHER" "仅对 /v/ 飞牛影视路径注入"
hasnt 'window.open' "$INJECT" "注入模块不劫持 window.open（不改页面行为）"
has   '__fnosTVInjected' "$INJECT" "注入模块自检防重复标记"
has   'pathname\.indexOf\("/v/"\)' "$INJECT" "注入模块仅对 /v/ 路径生效（作用域隔离）"
has   'MutationObserver' "$INJECT" "注入模块 DOM 变动监听（懒加载新卡片）"
has   'pushState' "$INJECT" "注入模块路由监听（SPA 内部跳转）"
has   'beforeunload' "$INJECT" "注入模块页面卸载自毁"
has   'pagehide' "$INJECT" "注入模块页面隐藏自毁"
has   'destroy' "$INJECT" "注入模块提供 destroy 自毁入口"
has   'e.preventDefault' "$INJECT" "注入模块方向键屏蔽原生滚动"
# panel 必须把 tv_inject.js 一起部署，否则启动器读不到磁盘版、只能回退旧内嵌
has   'tv_inject\.js' "$ROOT/app/server/panel.py" "panel 部署 tv_inject.js（否则回退旧内嵌）"
# 两处一致性：源码内嵌副本 vs 磁盘；运行时最终注入内容 vs 4 文件拼接。
# 早期只拿「拼接后的 TV_INJECT_JS」和单个 tv_inject.js 比，恒定失败，
# 等于这项校验从未生效——内嵌副本漂移 64 行就是这样漏掉的。
MATCH="$(QT_QPA_PLATFORM=offscreen /usr/bin/python3 - "$LAUNCHER" "$INJECT" <<'PY'
import importlib.util, os, re, sys
src_path, inject_path = sys.argv[1], sys.argv[2]
src = open(src_path, encoding="utf8").read()
disk = open(inject_path, encoding="utf8").read()

# launcher 与 native_player.py 同目录部署，加载时靠 sys.path 找到
sys.path.insert(0, os.path.dirname(os.path.abspath(src_path)))

# 1) 不允许再内嵌整份注入脚本；只允许从磁盘四个文件读取后拼接
embedded_ok = ('TV_INJECT_JS = r"""' not in src
               and ('TV_INJECT_JS = r' + chr(39) * 3) not in src
               and '_read_tv_asset("tv_inject.js")' in src)

# 2) 模块最终注入内容 == 磁盘 4 个文件按 \n 拼接（运行时契约）
spec = importlib.util.spec_from_file_location("tv", src_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
base = os.path.dirname(os.path.abspath(src_path))
parts = [disk]
for name in ("tv_native.js", "tv_player_remote.js", "tv_login_helper.js"):
    path = os.path.join(base, name)
    parts.append(open(path, encoding="utf8").read() if os.path.exists(path) else "")
runtime_ok = mod.TV_INJECT_JS == chr(10).join(parts)
print("0" if (embedded_ok and runtime_ok) else "1")
PY
)"
if [ "$MATCH" = "0" ]; then
  ok "无内嵌副本，运行时注入内容 = 4 个磁盘文件拼接"
else
  bad "launcher 与 app/server/tv_inject.js 等 4 个注入文件不一致（或又内嵌了副本）"
fi

echo "== 9. 一方模块架构边界"
if /usr/bin/python3 "$ROOT/tools/check_architecture.py" --root "$ROOT"; then
  ok "新模块显式登记/注入，旧 _P、私有依赖和主文件行数只减不增"
else
  bad "架构门控失败（详见 architecture.json 与上方违规位置）"
fi

echo
if [ "$FAIL" -eq 0 ]; then
  printf '\033[32mL0 静态检查全部通过\033[0m\n'
  exit 0
fi
printf '\033[31mL0 有 %d 项失败\033[0m\n' "$FAIL"
exit 1
