"""仓库卫生：运行期要用的站点代码必须真的在版本控制里。

这条测试是被一次真实事故逼出来的：`app/www/` 整个目录曾经是 untracked
（`git status` 里一个 `?? app/www/`），而它装的是**直播（8765）和相册（8766）
两个后端的整站代码**。后果不会立刻显形，因为工作区里文件都在：

  - 别人克隆仓库后 `test_channels_api` / `test_back_contract` 直接找不到文件；
  - `tools/build_fpk.sh` 打出来的包缺 `www/album`，装到机器上相册页起不来；
  - 最要命的是**没有历史**：这两个后端改坏了没法 `git diff`、没法回滚。

所以这里不看文件在不在（那必然在），而是问 git 认不认识它。
"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

# 少一个都不行：直播页/相册页的入口、被单测直接读取的脚本、播放器依赖，
# 以及启动器运行期 import / 注入时必须找到的那几个模块（缺了就是启动即崩，
# 而工作区里文件都在，本地跑得好好的，只有克隆出来才炸）。
REQUIRED = [
    # 直播后端只留接口（2.7.85 删了网页版 UI，页面由原生窗口负责）
    "app/www/tv/server.py",
    "app/www/album/server.py",
    "app/www/album/static/index.html",
    # 启动器 import 的（缺一个 import 就失败）
    "app/server/native_player.py",
    "app/server/live_native.py",
    "app/server/tv_volume.py",
    # 公共契约包（所有进程都 import 它）
    "app/lib/fntv_contracts/__init__.py",
    "app/lib/fntv_contracts/ports.py",
    "app/lib/fntv_contracts/paths.py",
    "app/lib/fntv_contracts/api.py",
    "app/lib/fntv_contracts/apps.py",
    "app/server/tvuser.py",
    # 运行期按名字读出来注入页面的（check_static.sh 会校验这四份的拼接）
    "app/server/tv_inject.js",
    "app/server/tv_native.js",
    "app/server/tv_player_remote.js",
    "app/server/tv_login_helper.js",
    # 打包脚本要的东西
    "tools/build_fpk.sh",
    "manifest",
]


@pytest.fixture(scope="module")
def tracked():
    if not shutil.which("git"):
        pytest.skip("没有 git，跳过入库检查")
    # 用 ls-files 而不是 `git check-ignore`：前者回答「git 认不认识」，
    # 后者只回答「有没有被忽略」，漏掉「既没被忽略也从没 add」这种情况——
    # 而那次事故恰好就是后者。查全仓而不是某个子目录：要保护的正是
    # 「这些文件分散在 app/server、app/www、test/ 各处」这一事实。
    r = subprocess.run(["git", "ls-files"], cwd=str(ROOT),
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        pytest.skip("不是 git 工作区：%s" % r.stderr.strip()[:200])
    return set(r.stdout.split())


def test_web_backends_are_tracked(tracked):
    missing = [p for p in REQUIRED if p not in tracked]
    assert not missing, (
        "这些运行期文件没有入库（克隆/打包都会缺）：%s\n"
        "修法：git add <文件>（__pycache__ 由 .gitignore 排除）" % missing)


def test_no_compiled_bytecode_tracked(tracked):
    """`__pycache__` 不该进库：它随 Python 版本失效，还会让「改源码没生效」
    这类问题变得难以解释（打了包却跑 pyc）。"""
    bad = [p for p in tracked if "__pycache__" in p or p.endswith(".pyc")]
    assert not bad, "仓库里有编译产物：%s" % bad[:5]
