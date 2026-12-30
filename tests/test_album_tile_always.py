"""相册磁贴必须恒在（2.7.54）。

真机背景：干净虚拟机没装 NAS 的「相册」（trim.photos），电视桌面就只剩两块磁贴。
根因是 8766 被登记成「依赖 trim.photos 才能用」，而 8766 的后端其实随本包部署
（www/album -> /usr/local/bin/fnos-tv-album）。用户规格：NAS 没装相册，桌面上
也要有相册，点进去由相册页给提示。

顺带守住「首页布局卡读取中」的修复：接口异常必须回 JSON、前端必须把错误画出来。
"""
import ast
import os
import panel_source
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app", "server"))
LAUNCHER = os.path.join(ROOT, "app", "server", "fnos-tv-launcher.py")


def _load_panel():
    tmp = tempfile.mkdtemp(prefix="album-tile-panel-")
    os.environ["TRIM_PKGVAR"] = os.path.join(tmp, "var", "fnos-desktop")
    os.environ["TRIM_PKGETC"] = os.path.join(tmp, "etc", "fnos-desktop")
    os.makedirs(os.environ["TRIM_PKGVAR"], exist_ok=True)
    os.makedirs(os.environ["TRIM_PKGETC"], exist_ok=True)
    import panel
    return panel


panel = _load_panel()


def _launcher_dict(name):
    src = open(LAUNCHER, encoding="utf-8").read()
    m = re.search(r"^%s\s*=\s*(\{.*?\})\s*$" % name, src, re.M | re.S)
    assert m, "找不到 %s" % name
    return ast.literal_eval(m.group(1))


def test_launcher_album_not_dep_on_nas_package():
    # 依赖表只有一份（契约包）；启动器只允许引用，不许自己再写一份
    sys.path.insert(0, os.path.join(ROOT, "app", "lib"))
    from fntv_contracts import apps as C_APPS, ports as C_PORTS
    deps = C_APPS.LOCAL_PORT_PKGS
    assert C_PORTS.ALBUM not in deps, "相册不能依赖 NAS 装 trim.photos"
    assert deps.get(C_PORTS.GUANGYA) == "guangyapan-tv"
    src = open(LAUNCHER, encoding="utf-8").read()
    apps_mod = open(os.path.join(ROOT, "app", "server",
                                 "fnos_tv_launcher_apps.py"), encoding="utf-8").read()
    assert "LOCAL_PROXY_DEPS = dict(C_APPS.LOCAL_PORT_PKGS)" in apps_mod
    assert "from fnos_tv_launcher_apps import" in src


def test_panel_album_port_not_dep():
    assert 8766 not in panel.TV_LOCAL_PORT_PKGS
    assert panel.TV_LOCAL_PORT_PKGS.get(8767) == "guangyapan-tv"


def test_album_entry_always_available():
    ent = None
    for e in panel.default_tv_app_entries():
        if e.get("name") == "相册":
            ent = e
    assert ent, "默认入口里必须有相册"
    assert ent.get("type") == "native"
    assert ent.get("cmd")
    assert panel.tv_entry_available(ent) is True


def test_layout_endpoint_returns_json_on_error():
    """GET /api/tv-layout 必须包 try/except，否则异常时前端永远停在读取中。"""
    src = panel_source.read_all()
    block = src.split("def _get_tv_layout", 1)[1][:800]
    assert "try:" in block and "except Exception" in block
    assert '"ok": False' in block


def test_frontend_layout_error_visible():
    src = panel_source.read_all()
    # 整个函数切出来断言：从定义到第一处顶层调用 loadLayout(); 为止。
    # 以前按 1200 字符硬截，函数一长断言就假失败。
    tail = src.split("function loadLayout(){", 1)[1]
    js = tail.split("\nloadLayout();", 1)[0]
    assert "setTimeout" in js, "没有超时兜底"
    assert "布局读取失败" in js, "catch 不能静默吞错"
    assert "catch(function(){})" not in js
    # 2.7.55：ok:true 但 items 空也要退避重试（首装时面板先于清单就绪的时序）
    assert "tries<MAX" in js and "(st.items||[]).length" in js, "空数据没重试"


def test_layout_state_bootstraps_missing_conf(monkeypatch, tmp_path):
    """清单不存在时 /api/tv-layout 不能回空，必须按需补默认清单（2.7.55）。

    真机：干净机首装，面板早于第 16 步「生成 TV 应用清单」就被打开了，
    _layout_state() 读到空表先回 {ok:true, items:[]}，网格画成 20 个空格子，
    用户以为「首页布局卡住了」。
    """
    panel = _load_panel()
    # 非 root 测试机上 /var/apps 不可写：把权威副本与镜像都指到临时目录，
    # 测的是「补清单」这条逻辑，不是文件权限。
    conf = str(tmp_path / "tv_apps.json")
    monkeypatch.setattr(panel, "TV_APPS_CONF", conf)
    monkeypatch.setattr(panel, "TV_CONF_MIRROR", str(tmp_path / "mirror.json"))
    if os.path.exists(conf):
        os.remove(conf)
    st = panel._layout_state()
    assert st["ok"] is True
    names = [it["name"] for it in st["items"]]
    assert "影视TV" in names and "直播" in names and "相册" in names, names
    assert os.path.exists(conf), "默认清单应该落盘，不能只在内存里"


def test_panel_calls_load_plugins_on_startup():
    """页面首次加载必须拉一次插件列表（2.7.55）。

    #plList 里那句「读取中…」是静态占位。以前 loadPlugins() 只在
    「启用/停用/上传插件之后」被调用，从没在启动时跑过，于是那行字永远是
    最后一句——接口 3 毫秒就回了 plugins:[]，界面上却像卡住。
    """
    src = panel_source.read_all()
    after = src.split("loadLayout();", 1)[1][:400]
    assert "\nloadPlugins();" in after, "启动时没调 loadPlugins()"
