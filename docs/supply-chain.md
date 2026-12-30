# 供应链：可复现构建、依赖锁、发布 SBOM 与 Release 签名

本文说明 fnos-tv-desktop 2.7.217 起的发布供应链门禁。所有工具只使用 Python 标准库与
系统 `openssl`（Ed25519），不新增运行时 Python 依赖，也不改变 `fnos-desktop.fpk` 的安装格式。
版本发布仍必须经用户确认，本文中的命令不会自动 tag / push / 发布应用中心。

## 1. 一键门禁

```bash
# 正式发布前：依赖锁 + pytest + 可复现构建 + 发布 SBOM + Ed25519 签名/验签 + 归档
FNTV_RELEASE_SIGNING_KEY="$HOME/.config/fnos-tv-desktop/release-signing-key.pem" \
  bash tools/release_check.sh

# 本机只验证构建链、不签名（日志明确标记 unsigned，禁止发布）
bash tools/release_check.sh --allow-unsigned

# 独立验证一个已构建/下载的 FPK（离线，不需要私钥）
python3 tools/release_artifact.py verify --fpk fnos-desktop.fpk --require-signature
```

`tools/build_fpk.sh` 仍只负责构建与生成 SBOM/清单，不自动签名；签名只发生在
`release_check.sh` 或人工调用 `release_artifact.py sign` 时，私钥绝不进入仓库或 FPK。

## 2. 可复现构建

### 2.1 固定输入

| 项目 | 固定方式 |
|---|---|
| 构建宿主 | `tools/vendor_baseline.json` 锁定 `debian 12 bookworm / amd64 / glibc 2.36 / CPython 3.11`；`prepare_vendor.py` 与 `vendor_lock.py verify` 强校验 |
| vendor 依赖 | `tools/vendor_baseline.json` 锁定 325 个组件、1466 个随包文件/链接哈希、342 份许可证哈希、离线 .deb sha256 |
| 开发/测试依赖 | `requirements-dev.lock` 固定版本与 Linux x86_64/CPython 3.11 wheel sha256，CI 用 `--require-hashes --only-binary=:all:` 安装 |
| 构建工具 | `deps.lock.json` 锁定 `fnpack 1.3.3` / Python `3.11` / OpenSSL `>=3.0`（Ed25519）；`build_fpk.sh` 构建前执行 `deps_lock.py verify --tools` |
| 时间基准 | `SOURCE_DATE_EPOCH`：优先环境变量，否则取 `git log -1 --format=%ct`，非 git 树退化为 `0`。`build_fpk.sh` 导出给 `prepare_vendor.py`、文件 mtime 与归档规范化 |

### 2.2 规范化内容

1. `prepare_vendor.py` 的 `generated_at` 与 `vendor/SBOM.cdx.json` 的 `timestamp` 由
   `SOURCE_DATE_EPOCH` 推出，不再用 `datetime.now()`；`serialNumber` 继续由内容哈希派生。
2. `build_fpk.sh` 在调用 `fnpack` 前把所有构建树文件/目录 mtime 钉到 `SOURCE_DATE_EPOCH`，
   并统一 uid/gid 之外的权限规则。
3. `fnpack build --nosign` 输出后，`release_artifact.py canonicalize` 对未签名 FPK 重打为
   确定性 tar.gz：内层 `app.tgz` 与外层包按路径排序，mtime 固定为 `SOURCE_DATE_EPOCH`，
   uid/gid/uname/gname 归零，gzip 头 `mtime=0`、filename 为空、固定压缩级别 9；同时重算
   外层 `manifest` 的 `checksum = md5(app.tgz)`。
4. `build_fpk.sh` 末尾生成 `<fpk>.cdx.json` / `.files.json` / `.build.json` / `.sha256`；
   所有 JSON 按 key 排序、无本机时间，相同输入重复生成逐字节一致。

注意：若构建机配置了 fnpack 开发证书，`fnpack build` 会写入平台签名，且签名算法本身
可能带随机性，因此**平台签名包不保证逐字节可复现**；本工具不对其重打（避免破坏签名）。
可复现性校验使用未签名包；Release 外部签名覆盖最终 FPK 字节，发布归档同时保留 fnpack
平台签名（若构建机配置）与独立 Ed25519 附件签名，两者用途不同。

### 2.3 维护者验证

```bash
bash tools/verify_reproducible_build.sh
```

脚本连续构建两次到临时目录（不覆盖仓库根 `fnos-desktop.fpk`），要求两次的
`.fpk`、`.fpk.cdx.json`、`.fpk.files.json`、`.fpk.build.json` 与 `.fpk.sha256` 哈希字段
完全一致，并分别调用 `release_artifact.py verify`。该验证需要完整 laomi 构建宿主
（Debian 12 基线依赖齐全），不适合普通 GitHub runner；CI 负责锁文件与工具单元测试。

## 3. 统一依赖锁

### 3.1 `deps.lock.json`

由 `python3 tools/deps_lock.py generate` 生成，`verify` 重算并逐字段比对；不写生成时间。
锁文件把以下内容绑定在一起：

- `tools/vendor_baseline.json` 的 sha256、组件数、文件/链接数与摘要、全部许可证哈希摘要、
  离线 `.deb` sha256、宿主指纹与 `THIRD_PARTY_NOTICES.md` sha256；
- `app/server/voice-assets/` 8 个随包第三方组件（pypinyin / espeak-ng / pcaudiolib /
  sonic / cffi / pycparser / srt / tqdm）的版本、许可证、来源、文件路径与许可证全文 sha256，
  以及 `app/lib/fntv_contracts/deps.py` 的 sha256；
- `requirements-dev.lock` 文件 sha256 与其中每个包的版本、wheel sha256；
- 构建工具版本（fnpack 1.3.3 / Python 3.11 / OpenSSL 3.x Ed25519）与根 `LICENSE` sha256。

升级 vendor、语音资源、`requirements-dev.lock` 或修改版本号后必须重新 generate 并提交；
CI 与 `build_fpk.sh` 会在锁过期时直接失败。

### 3.2 `requirements-dev.lock`

当前锁定开发/测试依赖（目标平台 Linux x86_64、CPython 3.11）：

`pytest 9.1.1`、`iniconfig 2.3.0`、`packaging 26.2`、`pluggy 1.6.0`、`Pygments 2.14.0`、
`PyQt6 6.4.2`、`PyQt6-Qt6 6.4.2`、`PyQt6-sip 13.4.1`、`PyQt6-WebEngine 6.4.0`、
`PyQt6-WebEngine-Qt6 6.4.0`、`requests 2.28.1`、`charset-normalizer 3.0.1`、`idna 3.3`、
`urllib3 1.26.12`、`certifi 2022.9.24`。全部带 sha256，安装命令：

```bash
python3 -m pip install --require-hashes --only-binary=:all: -r requirements-dev.lock
```

`.github/workflows/tests.yml` 使用固定 `python:3.11.9-bookworm` 镜像、安装 `openssl`、
按上述命令安装依赖，并在单测前执行 `python tools/deps_lock.py verify`。

## 4. 发布级 SBOM

构建后与 FPK 同目录生成以下附件（不塞进 FPK 内部，避免自引用哈希）：

| 文件 | 内容 |
|---|---|
| `<fpk>.cdx.json` | CycloneDX 1.5 发布 SBOM：根组件 `fnos-desktop`、全部 vendor 组件（来自包内 `vendor/SBOM.cdx.json`，含 purl/许可证/源码/许可证文本/聚合摘要）、8 个 voice-assets 组件（含许可证文本路径与文件聚合摘要）、依赖图、构建工具、FPK/`app.tgz`/锁文件/文件清单哈希；时间戳只来自 `SOURCE_DATE_EPOCH` |
| `<fpk>.files.json` | 最终 FPK 全量逐成员清单：外层成员 + 内层 `app.tgz` 每个文件/目录/链接的路径、类型、模式、uid/gid、mtime、大小、sha256/链接目标、归属组件 |
| `<fpk>.build.json` | 构建元数据：版本、`source_date_epoch`、FPK/app.tgz 大小与 sha256、文件数、`vendor_baseline` 与 `deps.lock.json` sha256、文件清单/SBOM sha256、fnpack/Python/OpenSSL 版本 |
| `<fpk>.sha256` | 标准 `sha256sum` 格式校验文件 |

SBOM 的 `metadata.component.properties` 与组件级属性（`fntv:release-layer`、
`fntv:fpk-sha256`、`fntv:deps-lock-sha256`、`fntv:file-inventory-sha256` 等）把锁文件、
最终 FPK 与文件清单绑定。根组件的 MIT 声明附有 `fntv:license-scope`，明确 MIT 只覆盖
项目原创源码；第三方组件许可证分别列出，完整文本随包在 `THIRD_PARTY_NOTICES.md`、
`vendor-licenses/` 与 `app/server/voice-assets/licenses/`。

`release_artifact.py verify` 会重新解流 FPK，逐字节重算文件清单、重算预期 SBOM 并比对；
任何文件、SBOM、锁文件或版本不一致都会失败。

## 5. Release 签名与验签

### 5.1 密钥约定

- 算法：**Ed25519**（OpenSSL 3.x `pkeyutl -rawin`）。
- 私钥：仓库外，默认 `~/.config/fnos-tv-desktop/release-signing-key.pem`，权限必须 `0600`；
  可通过 `FNTV_RELEASE_SIGNING_KEY` 指向别处。**不得提交到 git、不得打进 FPK、不得留在仓库目录**。
- 公钥：`tools/release-signing-public.pem` 随仓库提交，用于离线验签与分发。
- 轮换：新私钥生成后覆盖 `tools/release-signing-public.pem` 并提交；归档包保留当时签名，
  验旧包需使用对应历史公钥。私钥丢失无法补签旧包，必须换钥并重新签名发版。

生成新密钥（仅在需要轮换时执行，仓库外）：

```bash
install -d -m 700 "$HOME/.config/fnos-tv-desktop"
openssl genpkey -algorithm ED25519 \
  -out "$HOME/.config/fnos-tv-desktop/release-signing-key.pem"
chmod 600 "$HOME/.config/fnos-tv-desktop/release-signing-key.pem"
openssl pkey -in "$HOME/.config/fnos-tv-desktop/release-signing-key.pem" -pubout \
  -out tools/release-signing-public.pem
```

### 5.2 签名与离线验签

```bash
# 对最终 FPK 生成二进制分离签名 <fpk>.sig
python3 tools/release_artifact.py sign --fpk fnos-desktop.fpk \
  --key "$HOME/.config/fnos-tv-desktop/release-signing-key.pem" \
  --pubkey tools/release-signing-public.pem

# 离线验证：FPK 哈希 + 文件清单 + 预期 SBOM + 锁 sha + Ed25519 签名
python3 tools/release_artifact.py verify --fpk fnos-desktop.fpk --require-signature

# 不依赖本工具的直接 openssl 验签
openssl pkeyutl -verify -pubin -inkey tools/release-signing-public.pem -rawin \
  -in fnos-desktop.fpk -sigfile fnos-desktop.fpk.sig
```

签名覆盖最终 FPK 字节（无论是否带 fnpack 平台签名）；`.sig` 是 Ed25519 原始 64 字节。
`release_check.sh` 在构建后自动 `sign` + `verify --require-signature`，并把
`fnos-desktop-<version>.fpk` 及 `.sha256/.cdx.json/.files.json/.build.json/.sig` 一起归档到
`release-archive/`，同时在 `release-<version>.txt` 记录 `deps_lock_sha256`、
`sbom_sha256`、`signature_alg=Ed25519` 与 `signature_sha256`。

## 6. 测试与 CI 覆盖

- `tests/tv/unit/test_supply_chain.py`：校验当前 `deps.lock.json` 与仓库一致；用不同
  mtime/uid/gid 合成两个 FPK，验证 `canonicalize` 后逐字节相同；验证 `prepare` 生成的
  SBOM/文件清单/构建元数据可被 `verify` 复算，篡改 FPK 失败；用临时 Ed25519 密钥验证
  签名/验签、签名篡改失败与私钥权限过宽拒绝。
- `.github/workflows/tests.yml`：哈希锁定安装依赖、执行 `deps_lock.py verify` 后跑
  `tests/ci/run_unit_tests.sh`（含上述单测）。
- 完整两次构建对比由 `tools/verify_reproducible_build.sh` 在锁定构建宿主执行；当前
  2.7.217 已在 laomi 实测两次构建逐字节一致，并在 kankan 通过 Web UI 应用中心手动安装
  规范化包验收（版本、进程、HTTP 18620、数据保留；见 `docs/maintenance-log.md` 记录）。

## 7. 发布检查清单

1. 确认 `manifest` 中的版本号（升级版本须经用户确认），更新 `deps.lock.json`：
   `python3 tools/deps_lock.py generate && python3 tools/deps_lock.py verify`。
2. 在锁定宿主运行 `bash tools/verify_reproducible_build.sh`，两次构建全部 IDENTICAL。
3. 运行 `FNTV_RELEASE_SIGNING_KEY=... bash tools/release_check.sh`，确认：
   - pytest 通过；
   - 生成 `.cdx.json/.files.json/.build.json/.sha256/.sig`；
   - `verify --require-signature` 通过；
   - 归档目录包含 FPK 与全部附件。
4. 把公钥指纹、FPK sha256、SBOM sha256、签名 sha256 随 Release 说明公开；用户下载后运行
   `release_artifact.py verify --require-signature` 或上面的 `openssl` 命令自行验签。
5. 经用户确认后才 tag / push / 发版。版本号与发布动作始终由用户最终确认。

## 8. 已知边界

- 完整可复现性依赖锁定的 Debian 12 bookworm amd64 宿主与相同 `fnpack 1.3.3`、
  Python 3.11、OpenSSL 3.x；跨发行版/架构构建会被 `vendor_lock` 与 `deps_lock` 拒绝。
- `fnpack` 证书签名包不保证逐字节一致（平台签名随机性），本工具不对其规范化重打。
- 发布 SBOM 是随包第三方组件的完整清单 + 全量文件清单；项目自身源码不再按源文件
  拆成数千个 CycloneDX 组件，而是以根组件 + `.files.json` 逐文件摘要表达。
- 签名私钥当前不纳入自动化密钥托管；丢失后按 5.1 换钥重签，旧归档使用旧公钥验证。