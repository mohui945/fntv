# kankan 回归清单（R1）与观察期（R2）

发布前用脚本记录门禁，禁止凭记忆口头确认：

```bash
python3 tools/release_gate.py init 2.7.117
python3 tools/release_gate.py mark 2.7.117 kankan_install ok "Web UI 应用中心手动安装"
python3 tools/release_gate.py show 2.7.117
```

## R1：kankan（Web UI 应用中心手动安装）

- [ ] `kankan_install`：在 kankan Web UI 应用中心手动安装 fpk 成功，未使用 SSH/dpkg。
- [ ] `version_match`：安装后 `/api/status` 版本号与 `manifest` 一致。
- [ ] `launcher_ok`：面板与 `fnos-tv-launcher` 进程正常，控制口可读。
- [ ] `home_tiles`：首页 4 个默认磁贴（影视TV/直播/相册/音乐TV）显示正常，音乐TV 可打开。
- [ ] `remote`：遥控器方向/OK/返回/语音键可用。
- [ ] `voice_audio`：语音唤醒、识别、回答正常；音频输出切换正常。
- [ ] `playback`：影视TV/直播/音乐TV 播放与返回正常。
- [ ] `monitor`：`fnos-tv-monitor.timer` 为 active，`status.json` 无异常告警，面板告警条/历史可见。
- [ ] `logs_clean`：`install.log`、`panel.log` 无新增错误。

任一项失败：停止晋级，按 `docs/rollback-runbook.md` 回滚并保留告警记录。

## R2：观察期（24 小时或至少一轮重启 + 升级）

```bash
python3 tools/release_gate.py observe 2.7.117 24 ok "无 P0/P1 告警；重启/待机/唤醒正常"
python3 tools/release_gate.py status 2.7.117
```

验收：无 P0/P1 告警；重启、待机、唤醒、升级回环正常；`status.jsonl` 可回溯；
Webhook（如启用）收到告警/恢复各一次且无重试风暴。
