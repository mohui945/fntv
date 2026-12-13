# coding: utf-8
"""全项目唯一的端口表。

以前这些数字散在 7 个手写 HTTP 服务里各抄一遍（面板 23 处、cmd 6 处、
启动器 5 处、注入脚本还有一份正则），改一个端口要全文搜索。
现在只有这里能出现数字，别的代码一律 from fntv_contracts import ports。
"""

# 面板：TV 桌面唯一的管理进程（浏览器、局域网、飞牛网关都打到这里）
PANEL = 18620
# 桌面会话内的四个本地后端
LIVE = 8765          # 直播：拉 m3u 频道表（网页版已退役，原生窗口仍用它）
ALBUM = 8766         # 相册
GUANGYA = 8767       # 光鸭云盘反代
FILES = 8768         # 文件管理
# 语音能力声明接口（第三方应用安装时登记自己的语音指令）
VOICE = 18632
# 手机遥控：TCP 控制口 + UDP 发现
REMOTE = 18690
REMOTE_DISCOVERY = 18691

# 桌面用户读不到的端口不该出现的地方：注入脚本按这份名单跳过本机后端，
# 免得把自家 iframe/网页也注入一遍遥控逻辑。
NO_INJECT = (LIVE, ALBUM, GUANGYA, FILES, PANEL)
# 自带完整按键处理的本机应用（注入层与遥控兜底都要让路）
OWN_REMOTE = (LIVE, ALBUM, GUANGYA)

PANEL_URL = "http://127.0.0.1:%d" % PANEL
