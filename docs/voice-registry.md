# 语音能力注册（通用接口，桌面 2.5.0 起）

桌面只提供一条通用链路：**听 → 转文字 → 按清单里的声明路由 → 交给应用**。
桌面路由层不认识任何具体应用名；哪个应用能被语音点名、点开后做什么，全部写在磁贴的
`voice` 声明里。新应用装上来自己登记，桌面不用改一行代码。内置三应用（影视TV / 音乐TV / 直播）
的默认声明由 `panel.DEFAULT_VOICE_DECLS` 在安装/升级时补进清单（见第 8 节）。

## 1. 声明写在哪

清单文件 `/var/apps/fnos-desktop/etc/tv_apps.json`（镜像 `/usr/local/share/fnos-tv/tv_apps.json`）
的每个磁贴条目上，键名 `voice`：

```json
{
  "name": "红果短剧 TV",
  "type": "native",
  "cmd": "/vol1/@appcenter/hongguotv/bin/fn-hongguo-tv-run",
  "voice": {
    "v": 1,
    "kinds": [],
    "keywords": ["短剧", "红果"],
    "detect": ["fn-hongguo-tv-run"],
    "search": { "args": ["--search", "{q}"] }
  }
}
```

启动器只在启动时读一次，之后按镜像文件 mtime 热加载（改完约 3 秒生效）。

## 2. 字段

| 字段 | 作用 |
|------|------|
| `kinds` | 品类（`music` / `video` / `live`）。老意图说「播放歌曲」「放个电影」「切到央视」这类**没点名应用**的话，按品类落到声明了这个品类的应用 |
| `keywords` | 路由词。一句话里含这个词，就算点了这个应用的名（`红果搜赵传`） |
| `detect` | 判断「这个应用现在正开着」的命令行片段，用于把请求打进它的 socket，而不是重开一个进程 |
| `search` | 「找/搜内容」动作 |
| `roam` | 「随便放/随便听」这类无查询词的随机播放动作，带 `words` 词表 |
| `pages.<名字>` | 跳到应用内某个固定页面，带 `words` 词表（如 `favorites`、`daily`） |

每个动作（`search` / `roam` / `pages.*`）支持：

| 键 | 说明 |
|----|------|
| `run` | 覆盖启动命令（默认用磁贴的 `cmd`） |
| `args` | 参数模板，`{q}` 为查询词，`{uid}` 为电视用户 uid，`{app}` 为应用名 |
| `socket` | Unix socket 路径，推一行 JSON（支持 `{uid}`） |
| `http` | HTTP 地址，**只允许回环**（`127.0.0.1` / `localhost` / `[::1]`），外网地址会被拒绝 |
| `method` | `POST`（默认）/ `GET` |
| `payload` | 推给 socket/http 的 JSON，值里的 `{q}` 会被替换 |
| `timeout` | 等回包的秒数（默认 3） |
| `words` | `roam` / `pages` 的整句词表，命中越长越优先 |

## 3. 落地顺序

1. 声明里有 `socket` 且应用**正开着** → 推 socket（同一个窗口换内容，不退出重进）
2. 声明里有 `http` → 请求它
3. 有 `args` / `run` → 换进程带参启动（应用没开时走这条）
4. 声明里没有这个动作 → 只把应用打开（和「打开某某」一样，不猜）

动作执行失败且应用本来没开时，启动器会退回「带参启动」，指令不会掉地上。

## 4. 怎么登记

安装/升级脚本里调 CLI（推荐）：

```bash
/usr/local/bin/fnos-tv-voice-register register \
  --name "红果短剧 TV" --cmd "fn-hongguo-tv-run" \
  --json '{"keywords":["短剧","红果"],"search":{"args":["--search","{q}"]}}'

/usr/local/bin/fnos-tv-voice-register remove --cmd "fn-hongguo-tv-run"
/usr/local/bin/fnos-tv-voice-register list
```

- `--name` 或 `--cmd` 二选一：`--cmd` 按启动命令片段找磁贴，磁贴被用户改名也能找到。
- 优先走面板 `POST /api/tv-voice`（`{"action":"register|unregister|list", ...}`）；该接口在
  `ROUTES` 里是 `session_or_local`：要么带登录会话 Cookie，要么回环地址并带 `X-FNTV-Local`
  本机口令（口令在 `/var/lib/fnos-tv/local.token`，不是免密）。面板不可用时直接改清单文件（含 0644 镜像）。
- 只认**清单里已有的磁贴**：应用还没加进桌面就登记，会直接报错，避免「以为登记成功了」。
- 幂等：重复登记覆盖同一份声明；桌面没装/被卸时返回非 0，安装脚本要容忍（`|| true`），别让装包失败。
- 卸载脚本里 `remove` 一次，磁贴删了声明也跟着删。

## 5. 认句顺序

1. 整句**就是**应用名 → 直接打开
2. 声明匹配：所有应用的 `keywords` / `roam.words` / `pages.*.words` 里挑**命中词最长**的那个
3. 老内置意图（音量、暂停、回桌面、时间…）
4. 模糊应用名

匹配前会剥掉句首动词（播放 / 打开 / 来 / 听 / 放 / 搜 / 找 / 切到 / 我想…），
查询词只剥「搜 / 找 / 在 / 里」这类检索词，**不剥** 看 / 听 / 来 / 去，
否则「播放歌曲听见下雨的声音」会被切成别的片名。

## 6. 硬要求

- 磁贴的 `cmd` 必须是**可执行文件本身**，不能写成 `"/bin/bash /path/x.sh"`：
  启动器按「一个可执行 + 参数」拉起，带空格会报 not found。要参数就写个小 run 壳脚本。
- `keywords` 别用单字（「歌」这种已被音乐TV 占了），否则会把别人的整句抢走。
- socket 服务端只允许一个监听者：先 connect 探测，连得上说明别人在跑，自己跳过，**不要 unlink 抢**。
- 应用侧回包：一行 JSON `{"ok": true, "title": "..."}` 或 `{"ok": false, "reason": "..."}`。

## 7. 自检

不用麦克风，把一句话当识别结果灌进同一条链路：

```bash
python3 - <<'PY'
import socket, json
s = socket.socket(socket.AF_UNIX); s.connect("/tmp/fnos-tv-ctl-<uid>")
s.sendall((json.dumps({"t": "voice_text", "text": "红果搜赵传"}, ensure_ascii=False) + "\n").encode())
print(s.recv(4096).decode())
PY
```

启动器日志在 `~/.xsession-errors`：`[voice] 命中声明：{...}` 是路由结果，
`[tv] 启动原生应用: <cmd> --search '赵传'` 是最终命令行。

## 8. 内置三应用

随桌面安装自带（`panel.DEFAULT_VOICE_DECLS`，老清单升级时由 `ensure_voice_decls()` 补上）：

- 音乐TV：`kinds=music`，关键词 歌曲/歌/音乐/歌手/专辑/听歌/单曲；`roam`（随便放首歌）、
  `pages.favorites`（我的收藏）、`pages.daily`（每日推荐）
- 影视TV：`kinds=video`，关键词 影视/电影/电视剧/剧集/影片/片子；`search` 走
  `--search {q} --autoplay` + 影视 socket
- 直播：`kinds=live`，关键词 直播/频道/电视台/央视/卫视；`search` 走 `--channel {q}`
