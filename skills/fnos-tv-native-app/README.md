# fnos-tv-native-app

飞牛 fnOS 电视桌面（fnos-tv-desktop）原生应用的技能包：按包用户模式（`run-as: package`）+ 随包 vendor 的平台约定写 PyQt6/mpv 电视应用，再打成应用中心 fpk。

## 内容

| 路径 | 说明 |
|------|------|
| `SKILL.md` | 技能主入口：14 条平台硬约定、七步落地流程、排查表 |
| `agents/doubao.yaml` | 技能面板元数据（中文显示名「飞牛TV原生应用」） |
| `references/platform-contracts.md` | 包用户会话链路（cage + Xwayland + bwrap）、磁贴模型、遥控链路、启动器控制 socket、语音能力注册、网页注入钩子、手机 APP 与 FN Connect、显示选档与缩放 |
| `references/fpk-contracts.md` | manifest 全字段、`run-as: package`、vendor 依赖、`cmd` 生命周期（无 systemd/root）、`ui/config` 网关声明、面板 iframe、实测坑 |
| `references/acceptance-checklist.md` | 真机验收清单（含包用户/无 root/无 psql 检查） |
| `assets/fpk-template/` | fpk 打包骨架（manifest、cmd/、config/、ui/config；不含 root 单元和数据库直写脚本） |
| `assets/web-config/webconfig_skeleton.py` | 设置面板双栈骨架（TCP + `app.sock` 网关） |
| `scripts/build_fpk.sh` | 打包脚本 |
| `scripts/tv_tile.py` | 电视桌面磁贴注册（面板 API，需要登录态） |
| `scripts/verify_install.sh` | 装后基础验收（只读，无需 root） |
| `skills/fnos-webui-install/` | 配套技能：在应用中心 Web UI 手动安装 / 升级 fpk（含 `file upload` → 选包 → 同意 → `fnos-cli` 校验的完整流程） |

三份契约文档只放在 `references/` 下，仓库根目录不再保留旧版副本。

## 安装到本地技能目录

```bash
git clone https://github.com/mohui945/fnos-tv-native-app.git ~/Doubao/skills/fnos-tv-native-app
cp -a ~/Doubao/skills/fnos-tv-native-app/skills/fnos-webui-install ~/Doubao/skills/
```

## 更新同步

技能内容改动后，在仓库所在机器执行：

```bash
./sync.sh <fnos-tv-native-app 技能目录> <fnos-webui-install 技能目录>
```

脚本会把两个目录 rsync 进仓库（保留 README/`sync.sh`/`.git`），有变化就 `commit` 并 `push`；无变化直接退出。不带参数时只做一次「提交并推送」现状快照。

## 边界

- 仓库只放技能与模板，不放具体项目的源码、安装包（`dist/`、`*.fpk`）和任何凭据。
- 任何设备密码、GitHub token 一律不入库。
