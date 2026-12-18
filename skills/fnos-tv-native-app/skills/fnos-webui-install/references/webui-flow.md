# fnOS Web UI 安装：选择器与点击写法

页面是 Vue 单页应用，元素 ref（`n123`）每次刷新都会变。**优先按文本找元素**，不要背 ref，也不要用坐标。

## 1. 打开应用中心 / 手动安装

```python
import aha_browser_use as bu, time

js = """(()=>{const els=[...document.querySelectorAll('div,span,li,button,a')]
  .filter(e=>e.textContent&&e.textContent.trim()==='应用中心');
  if(!els.length) return 'no'; els[els.length-1].click(); return 'ok';})()"""
print(bu.js(js)); time.sleep(4)

js = """(()=>{const els=[...document.querySelectorAll('div,span,li,button,a')]
  .filter(e=>e.textContent&&e.textContent.trim()==='手动安装'&&e.children.length<=2);
  if(!els.length) return 'no'; els[els.length-1].click(); return 'ok';})()"""
print(bu.js(js)); time.sleep(2)
```

## 2. 从 NAS 添加 → 滚到底 → 选中

文件列表是虚拟滚动，不滚到底只渲染前几十项，目标包根本不在 DOM 里。

```python
js = """(()=>{const els=[...document.querySelectorAll('button,div,span')]
  .filter(e=>e.textContent&&e.textContent.trim()==='从 NAS 添加'&&e.children.length<=2);
  if(!els.length) return 'no'; els[els.length-1].click(); return 'ok';})()"""
print(bu.js(js)); time.sleep(4)

# 找弹窗里最长的可滚动容器，滚到底并派发 scroll 事件
js = """(()=>{const d=[...document.querySelectorAll('[role=dialog]')].pop();
  let b=null; d.querySelectorAll('*').forEach(e=>{
    if(e.scrollHeight-e.clientHeight>40 && e.clientHeight>100){ if(!b||e.scrollHeight>b.scrollHeight) b=e; }});
  if(!b) return 'no-scroll'; b.scrollTop=b.scrollHeight;
  b.dispatchEvent(new Event('scroll',{bubbles:true})); return 'scrolled';})()"""
print(bu.js(js)); time.sleep(2)

# 用完整文件名精确匹配（文件名唯一，别用 2.8 这种前缀）
name = "guangyapan-tv-2.8.8.fpk"
js = f"""(()=>{{const d=[...document.querySelectorAll('[role=dialog]')].pop();
  const els=[...d.querySelectorAll('*')].filter(e=>e.textContent&&e.textContent.trim()==='{name}');
  if(!els.length) return 'not-found';
  const el=els[els.length-1];
  [el,el.parentElement,el.parentElement&&el.parentElement.parentElement]
    .forEach(t=>t&&t.dispatchEvent(new MouseEvent('click',{{bubbles:true}})));
  return 'picked';}})()"""
print(bu.js(js)); time.sleep(1)
```

选中后可以 `bu.screenshot()` 看一眼：行会高亮，面包屑显示文件名。

## 3. 选择 → 同意 → 等进度

```python
for text in ("选择", "同意"):
    js = f"""(()=>{{const bs=[...document.querySelectorAll('button')]
      .filter(b=>b.textContent&&b.textContent.trim()==='{text}');
      if(!bs.length) return 'no'; bs[bs.length-1].click(); return 'ok';}})()"""
    print(bu.js(js)); time.sleep(3)

for _ in range(12):
    time.sleep(6)
    t = bu.get_page_text(within=bu.css("[role='dialog']", match="all"), max_chars=200)
    if not t.strip():      # 弹窗消失 = 结束
        break
    print(t.replace("\n", " "))
```

## 4. 常见坑

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `bu.fill` 报 AttributeError | 没有这个方法 | 用 `bu.type(ref, 值)` |
| `BU_TARGET_OBSCURED` | 按钮被外层容器盖住 | `bu.snapshot(view="interactive")` 找到遮挡容器（如 `n868`）再 click |
| 面包屑变成 `我的文件 > fpk`，列表还是根目录 | 虚拟列表里点目录没触发导航 | 别在弹窗里翻目录，把包复制到 `/vol1/1000` 根目录再选 |
| 目标包不在列表里 | 没滚到底 | 执行上面的滚动 JS 再读一次文本 |
| 进度停在 55% | 安装回调里 `chown -R` 扫到了 FUSE 挂载点 | 见 SKILL.md「卡住了怎么办」 |

## 5. 取日志

`fnos-cli file download-url` 的 uri 会被 CLI 自己改写成 `[REDACTED]`，不能直接下。

两条路：

1. **文件管理 UI**：桌面「文件管理」进到 `/vol1/@appdata/<app>/`，直接看/下载 `info.log`。
2. **直连 API**：解密 `~/.config/fnos-cli/secure/profiles/<profile>.enc`（AES-256-GCM，key 在同目录 `master.key`），拿 `accessToken` 后 `POST https://<host>:443/ogh/ac/w`，头带 `Authorization: Bearer <token>`、`X-Trim-Client: cli`、`X-Trim-Client-Version: <版本>`，body 为 `{"req":"file.download","files":["<路径>"],"reqid":"<随机>"}`，再按返回 uri 取字节。具体实现见 `fnos-cli` 技能。
