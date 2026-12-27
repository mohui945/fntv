"""AI 助手走外部 OpenAI 兼容接口，不再依赖本机的豆包 CLI。

锁住四件事：
1. 配置能存能读，密钥留空表示「不改」；
2. 状态接口沿用老契约（available / logged_in / account），面板和电视端不用改；
3. 接口地址三种写法都能拼对 /chat/completions；
4. 没配置时给的是人话，不是 Traceback。

注意：这里按文件路径加载 ai_bridge，不往 sys.path 里插 app/server。那个目录
和 tests/tv/unit 里的模块同名（voice_input、panel 都有两份），插进去会污染别的
用例的导入结果，症状是别处的用例偶发失败。
"""
import importlib.util
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(HERE, "app", "server", "ai_bridge.py")

_spec = importlib.util.spec_from_file_location("ai_bridge_under_test", SRC)
ai_bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ai_bridge)


def _cfg(tmp_path):
    ai_bridge.set_conf_dir(str(tmp_path))
    return tmp_path / ai_bridge.CONF_NAME


def test_save_and_load(tmp_path):
    path = _cfg(tmp_path)
    ai_bridge.save_config({"base": "https://api.example.com/v1",
                           "key": "sk-1234567890",
                           "model": "gpt-4o-mini"})
    assert path.exists()
    # 密钥文件只有属主可读：里面是明文的 API key
    assert (path.stat().st_mode & 0o777) == 0o600
    cfg = ai_bridge.load_config()
    assert cfg["base"] == "https://api.example.com/v1"
    assert cfg["key"] == "sk-1234567890"
    assert cfg["model"] == "gpt-4o-mini"


def test_blank_key_keeps_old_one(tmp_path):
    _cfg(tmp_path)
    ai_bridge.save_config({"base": "https://a/v1", "key": "sk-old", "model": "m"})
    # 前端回填的是掩码或者空串，绝不能把真密钥覆盖掉
    ai_bridge.save_config({"base": "https://b/v1", "key": "", "model": "m2"})
    cfg = ai_bridge.load_config()
    assert cfg["key"] == "sk-old"
    assert cfg["base"] == "https://b/v1"


def test_status_keeps_old_contract(tmp_path):
    _cfg(tmp_path)
    ai_bridge.save_config({"api_mode": "custom"})
    st = ai_bridge.status()
    assert st["available"] is False and st["configured"] is False
    assert "接口地址" in st["error"]

    ai_bridge.save_config({"base": "https://a/v1", "key": "sk-abcdefghij",
                           "model": "m"})
    st = ai_bridge.status()
    assert st["available"] is True and st["logged_in"] is True
    assert st["account"] == "m"
    # 面板只能看到掩码，不能把密钥整条吐给前端
    assert st["key"] != "sk-abcdefghij"
    assert "sk-abcdefghij" not in str(st)


def test_endpoint_normalisation():
    assert ai_bridge._endpoint("https://api.x.com/v1") == \
        "https://api.x.com/v1/chat/completions"
    assert ai_bridge._endpoint("https://api.x.com/v1/") == \
        "https://api.x.com/v1/chat/completions"
    assert ai_bridge._endpoint("https://api.x.com/v1/chat/completions") == \
        "https://api.x.com/v1/chat/completions"
    assert ai_bridge._endpoint("http://127.0.0.1:11434") == \
        "http://127.0.0.1:11434/v1/chat/completions"


def test_unconfigured_ask_is_human_readable(tmp_path):
    _cfg(tmp_path)
    ai_bridge.save_config({"api_mode": "custom"})
    ok, text, meta = ai_bridge.ask("你好")
    assert ok is False and meta == {}
    assert "接口地址" in text and "Traceback" not in text


def test_text_of_handles_blocks():
    assert ai_bridge._text_of("  hi ") == "hi"
    assert ai_bridge._text_of([{"type": "text", "text": "a"},
                               {"type": "text", "text": "b"}]) == "ab"


def test_no_cli_subprocess_left():
    """砍掉豆包 CLI：模块里不许再起子进程、不许再去看 /usr/local/bin/doubao。"""
    with open(SRC, encoding="utf-8") as fh:
        src = fh.read()
    assert "subprocess" not in src
    assert "doubao" not in src
