---
name: fnos-webui-install
display_name: "飞牛应用网页安装"
description: "在飞牛 fnOS 上通过 Web UI 手动安装或升级 .fpk 应用：先把安装包传到 NAS，再在应用中心点「手动安装 → 从 NAS 添加」选包、同意风险提示、等进度跑完，最后用 fnos-cli 校验版本、服务状态与日志。适用于 fnOS 自建/第三方 fpk 的安装与覆盖升级，尤其是 `fnos-cli app install-fpk` 被依赖守卫拒绝（报 app-center install has dependency app changes that require App Center UI）、或用户明确要求「从网页装」的场景。不用于应用商店内一键安装、卸载、或修改应用配置。"
---

# 飞牛应用网页安装

## 什么时候用这条路

- `fnos-cli app install-fpk` 返回 `app-center install has dependency app changes that require App Center UI`——只要 manifest 里声明了 `install_dep_apps`（例如 `nodejs_v24`）就必然被拦。
- 用户要求「从 Web UI 装」，或明确说「你自己装，别让我点」。
- 不要浪费时间试这些死路：直连 `/app-center/v1/install/info`（404）、`/ogh/ac/h/...`（403）、`app start nodejs_v24`（10332）。

## 前置准备

1. **包先上 NAS**：`fnos-cli --profile <设备> file upload /vol1/1000/fpk <本地.fpk> --yes`
2. **复制一份到 `/vol1/1000` 根目录**：`fnos-cli --profile <设备> file cp /vol1/1000/fpk/<包名>.fpk /vol1/1000 --yes`
   文件选择器默认就停在 `/vol1/1000`，而它的虚拟列表里点「进入子目录」经常只改面包屑、列表不刷新。放根目录可以一次滚到底选中，最稳。
3. **浏览器已登录**：`computer_use_tool(plane="bu")`。先 `bu.page_info()` 看 URL，落在 `/login` 就 `bu.type("n<用户框>", 用户名)`、`bu.type("n<密码框>", 密码)`、`bu.click("n<登录按钮>")`。账号密码取用户 AGENTS.md 或用户口述，不要猜，也不要写进任何文件。
4. 装完把根目录那份副本删掉（`file rm`），别在用户文件管理里留垃圾。

## 安装流程

五步，全部用 JS 点击完成，不要靠元素坐标：

1. 点左侧栏或桌面磁贴「应用中心」
2. 点左下「手动安装」
3. 弹窗点「从 NAS 添加」
4. 文件列表滚到底 → 选中目标 `.fpk` → 点「选择」
5. 弹「未经验证应用的安全提示」→ 点「同意」

之后是进度弹窗（35% → 100%，正常 40–90 秒，结束自动关闭）。可复制的 JS 选择器、虚拟列表滚动写法、按钮被遮挡时的处理，见 `references/webui-flow.md`。

## 验收（必做，不能只看进度条）

```bash
scripts/verify_install.sh --profile <设备> --app <appname> --version <新版本> \
    --path "<关键路径>" [--path ...] [--cpu]
# 输出 PASS/FAIL，退出码 0 = 全部通过；找不到 fnos-cli 时用 FNOS_CLI=<绝对路径> 指定
```

等价的手工检查：

```bash
fnos-cli --profile <设备> app status <appname> | grep -E '"(status|version)"'   # 版本 = 新版本，status=running
fnos-cli --profile <设备> file ls "<关键路径>"                                  # 挂载/共享目录类应用要能读
fnos-cli --profile <设备> monitor cpu                                          # 负载是否正常
```

要看日志就地下载：`file download-url` 返回的 uri 会被 CLI 改写成 `[REDACTED]`，得用 `file.download` 走 `/ogh/ac/w` 直连取，片段见 `references/webui-flow.md`。

## 卡住了怎么办

- **进度停在固定百分比（如 55%）不动**：安装回调里出现了跨挂载点的递归操作（`chown -R`、`find`、`du` 扫到了 FUSE 云盘挂载点）。这是被装应用自己的 bug，不是网页的问题——记下来反馈给应用作者。
- **先试取消任务**：`fnos-cli --profile <设备> app install-cancel <appname>`。它只清任务记录，卡住的子进程不一定被杀。
- **取消后状态停在 `upgrading`**：`start` / `stop` / `uninstall` 会全部返回 `10500 status operation is not supported`。此时只能重启设备：`fnos-cli --profile <设备> power reboot --yes`，等 `system uptime` 恢复（J3455 这类机器约 2–4 分钟）。
- 重启后应用一般会回到 `running`（版本号还是旧的），再装一次新包即可。

## 边界

- 整条链路由 agent 自己走完，不要让用户来点安装。
- 只碰 `.fpk` 和安装相关目录，不动用户其它文件；临时副本用完即删。
- 遇到短信/邮箱验证码、二次密码，停下来请用户接管，不要绕。
