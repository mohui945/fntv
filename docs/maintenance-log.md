# 维护日志

本项目的唯一维护记录入口。只记影响后续维护的事实：问题/需求、关键改动、验证机与结果、风险/回滚线索。
专项设计、安装包、测试细节不在这里展开：专项看 `docs/`，历史包看 `release-archive/`，用户向摘要看 `manifest`。

## 维护约定

- 新条目加在最上面，每条 1–3 行；同一次迭代的多个小版本合并记录。
- 必须写明“改了什么、为什么、在哪台真机怎么验的”；未真机验证不写“已验”。
- `tools/release_check.sh` 生成的 `release-<version>.txt` 只是发版检查元数据，不算维护日志；历史包统一放 `release-archive/`。
- 安装一律先改源码 → `bash tools/build_fpk.sh` → 测试机 Web UI 应用中心手动安装，禁止 SSH 覆盖安装。
- 回滚见 `docs/rollback-runbook.md`；监控/灰度见 `docs/rollout-rollback-monitoring.md`；装机回归清单见 `docs/kankan-regression-checklist.md`。

## 当前基线

- 源码版本：**2.7.220**（分支 `slim`）
- 最近验证机：kankan（laomi999.fnos.net），本轮 2.7.220 发布门禁构建与真机安装验证结果见 v0.0.19 Release；上一轮 momo 应用中心安装 2.7.219 并完成息屏轮询回归
- 构建：`bash tools/build_fpk.sh` → `fnos-desktop.fpk`（约 231 MB）
- 当前包形态：`run-as=package`，随包提供 cage/Xwayland、Qt6、mpv、PulseAudio 等运行依赖

## 维护记录

| 版本 | 日期 | 问题 / 改动 | 验证 |
|---|---|---|---|
| 2.7.220 | 2026-12-25 | 发布 v0.0.19：合并 2.7.219 息屏轮询修复（`_ctl_apply` 只对非 state 组记活动，且保持启动器 11150 行不增）与一方模块架构门控（`architecture.json`、`tools/check_architecture.py`、`test_architecture_gates.py`，接入 L0/CI/GitHub Actions、tests/README 与 README 说明）；deps.lock 版本号同步 | laomi 架构门控 78 模块 0 违规、单测 1381 passed / 25 skipped；门禁打包/验签与 kankan 真机安装见 v0.0.19 Release |
| 2.7.219 | 2026-12-25 | 修复屏幕「自己亮屏且不再息屏」：手机遥控/面板 `/api/remote/ping` 轮询只读 `state` 时此前也调用 `_note_activity()`，把 `ui_idle` 归零，下一拍 `_screen_idle_tick` 误判有人在用而 `_screen_apply(False)` 点亮屏幕，持续轮询又永远到不了息屏阈值；现在只有实际操作（voice/media/ui）才记活动，只读 state 查询不计入 | momo 应用中心安装 2.7.219；临时 20s 阈值下息屏后连续 4 次 `/api/remote/ping` 仍保持 dpms=Off、ui_idle 正常递增；随后发真实 `home` 操作可正常唤醒，静置 20s 再次自动息屏；已恢复 600s |
| 2.7.218（架构门控） | 2026-12-24 | 先出 `docs/architecture-gates-report.md`，再落地 `architecture.json` + 标准库 AST 检查器：新模块必须登记层级/显式依赖/`__all__`/隔离测试，禁止组合根反依赖、`_P`、全局服务定位、私有接口与新依赖环；旧依赖、`_P`、私有接口、动态加载、主文件行数和 legacy 清单只减不增；接入 L0、CI 与 GitHub Actions | laomi/kankan 均 29 项正反例通过、78 模块零违规、L0 通过；laomi 全量 1378 passed/25 skipped/1 failed（runtime-dir 单测待修）；FPK 重建成功，kankan 现有 2.7.218 进程、HTTP=200、数据保留复核通过；未升版、未发版 |
| 2.7.218 | 2026-12-24 | 供应链 + 架构重构收口：启动器拆出 `fnos_tv_launcher_{processes,display,audio,input,apps}.py` 五个模块，面板抽 `panel_services.py` 显式服务装配；测试树统一到 `tests/`（含 `tests/tv`、`tests/fixtures/fpk-fixture`），CI 固定 `python:3.11.9-bookworm` + 哈希锁依赖；`fnos_tv_bundle.py` 面板默认端口改为引用 `fntv_contracts.ports`；2.7.144 包用户改造前遗留的 25 项 privd/systemd/LightDM 旧测试标注 skip 待重写 | laomi 单测 1351 passed / 25 skipped（先跳过旧架构测试后全绿）；其余验真见下条发布记录 |
| 2.7.217（供应链） | 2026-12-24 | 建立可复现构建、统一依赖锁、发布级 SBOM 与 Release 签名/验签链路：`build_fpk.sh` 固定 `SOURCE_DATE_EPOCH` 并规范化 FPK，新增 `deps_lock.py`/`requirements-dev.lock`、`release_artifact.py`（SBOM/文件清单/签名/验签）、`verify_reproducible_build.sh`、`test_supply_chain.py` 与 `docs/supply-chain.md`；未发版、未 tag、未 push | laomi 连续两次完整构建逐字节一致（FPK sha256 `ce5c617ee493bf5c25daa468a3eef95853e95b2fd24b97b8ccea9287d5df6d2e`，SBOM sha256 `17d55a5c4166e2615ac46c2a60d3383e3691f371940bbf75095f22125943df37`）；真实 Ed25519 签名与 `release_artifact.py verify --require-signature`/openssl 验签通过；kankan 经 Web UI 应用中心卸载旧 2.7.217 后手动安装规范化包，版本 2.7.217、面板/启动器进程正常、HTTP 18620 返回 200、`/vol1/@appdata/fnos-desktop` 数据保留，安装日志无错误 |
| 2.7.217 | 2026-12-24 | 补齐 TV 面板静态页清理：`panel_static.py` 在包用户模式隐藏登录用户名/root 登录/依赖服务/自动回滚等旧项，文案改为电视桌面与 cage 语义，运行状态表显示包用户、uid、desktop_running 与真实自启 | momo Web UI 应用中心安装 2.7.217；面板标题/配置项已切包用户语义，旧 LightDM/root 项隐藏；状态表显示包用户 fnos-desktop（uid 999）· cage + XWayland、桌面运行中、版本 2.7.217，launcher 正常 |
| 2.7.216 | 2026-12-24 | 清理包用户模式下的过时遗留：TV 面板状态/配置隐藏 LightDM/Xorg/root 字段并显示包用户、cage、desktop_running 与真实自启状态；回滚手册改为应用中心+包用户路径，监控/特权分离文档标注历史边界，同步源码注释与技能文档 | momo 安装 2.7.216 成功但静态页改动未进包，由 2.7.217 补齐并复验 |
| 2.7.215 | 2026-12-24 | 打开音乐TV黑屏约 5 秒：为规避 4K30 pageflip EBUSY 加的 `BlackSplash` 原来固定等 4200ms；改为 `SPLASH_MS=600`，保留 `finish()` 同步整页重绘，桌面与语音入口同步生效 | momo 连续启动抓帧：黑屏约 1.4–1.7 秒，直接到完整首页，无半屏黑块/闪桌面 |
| 2.7.214 | 2026-12-24 | 红果TV等原生应用退出后立即息屏：`_native_finished()` 在 `_native_proc=None` 后统一调用 `_screen_wake()`，重新从面板 600 秒倒计时 | momo 红果TV播放约160秒退出，日志首个 tick `idle=2102ms`；新增回归单测 |
| 2.7.210–213 | 2026-12-23 | 语音提示在直播/视频中被压住、半透明圆角胶囊被换回实色底条、白边锯齿：改为随包 Wayland ARGB 浮层 `fnos-voice-overlay`，cage 保持置顶，4x 超采样 + 双层柔光描边 | momo 桌面/直播截图确认半透明胶囊与平滑边缘 |
| 2.7.202–209 | 2026-12-22–23 | 四应用音量提示样式不统一 → 抽 `tv_volume_osd.py` 居中卡片；cage 无 DPMS 扩展 → 包内 cage 控制 socket 真关输出；空闲计时无 X saver → 启动器输入活动计时；焦点看门狗/缓冲误报/直播软解等修复（`gles2`、`WLR_RENDERER`） | momo 真机回归音量提示、息屏唤醒、焦点、直播播放；相关单测通过 |
| 2.7.181–194 | 2026-12-21–22 | 直播按键/返回/OSD/浮层闪烁、mpv 与浮层叠层：新增 `video_host` 子窗口分层、统一输入去重、去掉周期 raise；音乐TV启动防闪桌面/半张黑块：启动器真正 unmap、主窗口整页重绘 + 纯黑遮罩 | momo 直播/音乐TV真机回归；后续 2.7.215 再缩短遮罩等待 |
| 2.7.144–180 | 2026-12-21–22 | 包用户大改造：`run-as=package`、bwrap 私有命名空间、依赖随包、去除 apt/systemd/Xorg/root 特权；上架合规与入口修复；直播后端/HLS/mpv 修复；影视TV硬解与音乐TV启动入口修复 | momo 应用中心安装回归；详见 `docs/dependencies.md`、`docs/privileged-separation.md`；全量单测通过 |
| 2.7.137–143 | 2026-12-20–21 | 商店上架合规：更名老米TV桌面、`platform=x86`、统一网关最低版本、去除内部数据库直连、特权 helper 改 socket 按需激活、补 `config/resource` 声明 | 748+ 单测通过；kankan/momo 真机安装核对入口 |
| 2.7.106–136 | 2026-12-15–19 | 音乐TV并入桌面包并由面板统一配置；语音点歌401重登刷新 mpv Authorization；豆芽播报静音其他音频；裸歌名按曲库点歌；依赖/路径/入口修复 | 对应版本单测与 momo/kankan 真机回归，详见公开记录 `README.md` |
| v0.0.1–v0.0.11（2.7.1–2.7.105） | 2026-12-09–15 | 早期公开发布线：安全复核、语音/唤醒、音频热插拔与手动输出、电影音频直通、桌面插件与桌宠、原生应用与面板雏形 | 公开 Release 与 `release-v0.0.*/`；逐版说明见 `README.md`「公开发布记录」 |

## 相关入口

- 公开发布记录：`README.md`「公开发布记录」
- 应用商店摘要/更新说明：`manifest`（保持用户向、少于 2000 字）
- 发布检查与门禁：`tools/release_check.sh`、`release-gates/`、`docs/kankan-regression-checklist.md`
- 历史安装包：`release-archive/`、`release-v0.0.*/`