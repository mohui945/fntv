# 架构解耦与门控改造报告

日期：2026-12-24  
适用版本：2.7.218（laomi 已有开发线；本次只改工程规则、测试和 CI，不升版、不改变运行功能）
目标：后续新增能力默认落在可独立加载、可用 fake 依赖测试的模块中；旧隐式耦合只减不增。

## 1. 改造前审计

本报告以 laomi `/vol2/1000/fnos-tv-desktop` 当前工作树为准，不沿用文件名或函数数量推断耦合程度，而是直接解析 Python AST。

| 项目 | 当前基线 | 风险 |
|---|---:|---|
| `app/server/panel.py` | 5481 行 | 继续添加业务逻辑会扩大 composition root |
| `app/server/fnos-tv-launcher.py` | 11150 行 | UI、生命周期和系统适配仍容易反向耦合 |
| 服务端一级 Python 模块 | 68 个、55162 行 | 文件数量不能代表模块边界 |
| 使用 `_P` 的旧模块 | 13 个 | 依赖无法由导入表和类型完整表达 |
| `_P` 名称引用 | 2532 处（其中属性访问 2525 处） | monkeypatch 面大、模块重复加载、静态分析困难 |
| `panel.py` 与 `fnos_tv_bundle.py` | 存在组合层相互依赖 | 新模块不得再加入该环 |
| 旧私有跨模块导入 | 42 处 | 下划线接口被兄弟模块直接复用 |

已有 `panel_services.py` 正确定义了 ConfigStore、AuthService、TaskManager、Installer、NasClient 等显式接口，应继续作为面板服务契约。旧 `_P`、Mixin 和动态加载不能在本次门控改造中直接删除，否则会把架构治理变成高风险功能重写。因此采用“新代码严格、存量只减不增”的迁移方式。

## 2. 模块边界

新功能先按职责选择层级，再写代码：

| 层级 | 内容 | 允许依赖 |
|---|---|---|
| domain | 纯数据、规则、Protocol、纯函数 | 仅 domain 与标准库 |
| adapter | 配置存储、认证、NAS、进程、显示、音频、输入等外部能力 | domain；不依赖 route/UI |
| service | 安装、任务、媒体等用例编排 | domain、adapter、service |
| route | HTTP 参数解析、鉴权入口、响应映射 | service 的公共接口 |
| ui | Qt/页面交互与展示 | service/adapter 的公共接口 |
| entrypoint | 启动入口 | 仅负责调用 composition root |
| composition root | 现有 `panel.py`、launcher 与显式装配位置 | 唯一允许知道具体实现如何连接的位置 |

跨模块只使用公共接口。新模块不得导入 `panel` 或启动器，不得读取 `_P`，不得通过 `global`、`sys.modules` 或动态加载绕过依赖声明，也不得导入其他模块的下划线私有符号。全局缓存不是一律禁止；新模块如需可变状态，放入实例或显式注入的状态适配器，避免用模块全局变量充当服务定位器。

## 3. 门控设计

新增机器可读清单 `architecture.json` 和零第三方依赖检查器 `tools/check_architecture.py`。扫描 `app/server/**/*.py`（排除随包第三方 `voice-assets`）与 `app/lib/**/*.py`。

### 3.1 新模块严格规则

新文件必须先在 `architecture.json` 的 `modules` 登记：

```json
"feature_service.py": {
  "layer": "service",
  "summary": "负责什么，不负责什么",
  "depends_on": ["panel_services.py"],
  "tests": ["tests/test_feature_service.py"]
}
```

检查器强制执行：

1. **登记完整性**：未登记的新生产模块直接失败；清单重复、未知依赖、非法测试路径也失败。
2. **显式依赖**：所有一方本地 import 必须出现在 `depends_on`；新增 import 而未登记会失败。
3. **禁止反向依赖主程序**：新模块不得导入 `panel`、launcher 或把组合根写入依赖。
4. **禁止隐式全局代理**：`_P`、任何 `global` 声明、`sys.modules` 服务定位用法均为失败。
5. **公共 API**：新模块必须定义非空、纯字符串且不包含下划线私有名的 `__all__`。
6. **禁止私有接口复用**：不得从本地模块导入下划线符号，也不得经模块对象访问其私有属性。
7. **动态加载显式化**：默认禁止 importlib/`__import__`；只有确属插件加载等能力时才可在清单声明，不允许借此加载组合根。
8. **独立测试**：登记的测试文件必须存在、位于 `tests/`，且不得导入组合根或使用 `_P`；测试通过 fake/构造参数注入依赖。
9. **无新依赖环**：新模块参与的 Python import 环失败；现存组合层环单独登记，不作为新增环的借口。

### 3.2 存量防退化规则

1. 当前文件记录在 `legacy_modules`，另有 78 个旧模块上限和清单 SHA-256；新增 legacy 文件或改清单而不同步摘要会失败，不能把新文件悄悄加入 legacy 绕过严格规则。确有模块迁移时，必须在同一评审中显式调整清单与摘要。
2. 每个旧文件的本地依赖边记录在 `legacy_dependencies`；新增依赖边失败，删除依赖允许。
3. `_P` 按文件记录引用上限；只能减少，不能增加，未使用的旧文件若新增 `_P` 会直接失败。
4. 旧私有导入按“文件、目标模块、符号”精确登记；新增其他私有接口失败。
5. 旧动态加载按文件和次数设上限；新动态加载点不能扩散。
6. `panel.py` 与 launcher 分别设置 5481、11150 行上限。修 bug 可以改旧行，但新增能力不得继续把主文件写大。
7. 新形成的 import 环失败；当前唯一允许保留的是已登记的组合层环，后续应随迁移删除。

这些不是“白名单放行”：它们只覆盖已测得的存量，不覆盖新文件、新依赖边、新私有符号或新增代理引用。

## 4. 测试与接入

新增 `tests/tv/unit/test_architecture_gates.py`，使用临时目录构造最小仓库，至少覆盖：

- 未登记模块失败；
- 未声明本地依赖失败；
- 新模块导入 panel/launcher 失败；
- `_P`、`global`、`sys.modules` 失败；
- 缺少 `__all__`、导出私有名失败；
- 私有 import 和私有属性访问失败；
- 动态加载、依赖环失败；
- 缺少隔离测试或测试反向依赖组合根失败；
- 旧 `_P`、旧依赖边、旧私有导入、主文件行数只能只减不增；
- legacy 模块数量不能增加，清单变化必须同步摘要；
- 合法模块与当前仓库基线通过。

接入位置：

- `tests/run.sh l0` / `tests/tv/l0/check_static.sh`：本地快速门控；
- `tests/ci/run_unit_tests.sh`：干净 CI fixture 运行单测前先执行检查；
- `.github/workflows/tests.yml`：保留独立架构检查步骤，失败即阻断；
- 相关 pytest 反例进入现有单元测试树，不新增另一套测试入口。

## 5. 新需求执行流程

1. 写清职责、输入输出、依赖接口和错误行为。
2. 新建独立模块，定义公共 API 与 `__all__`，通过构造参数接收依赖。
3. 在 `architecture.json` 登记层级、依赖与隔离测试。
4. 只在 composition root 增加装配代码；route/UI 只调用公共接口。
5. 用 fake 依赖写单元测试，不通过 monkeypatch panel/launcher 让测试通过。
6. 运行 `python3 tools/check_architecture.py`、`bash tests/run.sh l0` 和相关 pytest。
7. 如同一改动替代了旧路径，应删除旧路径并减少 legacy 基线，而不是保留包装函数继续访问全局状态。

## 6. 验收标准与边界

本次完成标准：报告、清单、检查器、反例测试、统一测试/CI 接入全部落地；当前仓库门控通过；构造的违规样例均失败；laomi 完成构建验证。

本门控能保证**显式边界和不增耦**，不能仅凭 AST 证明业务设计一定合理。代码评审仍需判断职责是否单一、接口是否过宽、依赖方向是否符合上表。不得为了提高行数或引用计数而做无意义改写；旧模块每次迁移应减少对应基线并保留功能回归。

### 已落地产物

- `architecture.json`：78 个旧模块、逐文件依赖、2532 处 `_P`、42 处私有导入、2 处私有属性访问、6 个动态加载文件的基线；新模块契约目前为空，后续新增文件必须登记。
- `tools/check_architecture.py`：标准库 AST 检查器，不 import 业务模块；同时覆盖主文件 5481/11150 行上限、依赖环、公共 API 和隔离测试契约。
- `tests/tv/unit/test_architecture_gates.py`：29 项正反例，包括 legacy 数量/摘要防扩展。
- L0、CI 单元脚本和 GitHub Actions 均已接入；README、测试说明和本报告同步更新。

### 验证结果（2026-12-24）

| 项目 | 结果 |
|---|---|
| kankan 工作镜像 | 架构检查零违规；29 项正反例通过；完整 L0 通过 |
| laomi 独立检查 | `ARCHITECTURE OK: 78 modules (78 legacy, 0 governed), _P=2532, violations=0`；29 项正反例通过；完整 L0 通过 |
| laomi CI 单元入口 | 架构前置检查通过；全量结果为 1378 passed / 25 skipped / 1 failed，剩余失败为 `test_bundle_runtime_dirs.py::test_ensure_runtime_dirs_creates_package_uid_runtime_dir`，不是架构门控用例，尚未宣称全量全绿 |
| laomi 最终构建 | 2.7.218 未签名本地验证包构建成功；FPK 235135677 字节，sha256 `c697c734126b06b7e277ecc892a77059777fa0531fb95e2eff8edc1b5ec2e758`；app 文件 2619 项、SBOM 333 个组件 |
| kankan 运行验收 | 应用中心提示已装相同或更高版本，因此未强制卸载重装；现有配置为 2.7.218，panel/launcher/cage/Xwayland/PulseAudio 正常，HTTP 18620 返回 200，应用数据目录保留；临时 FPK 已删除 |

laomi 的 2.7.218 是本轮门控前已有提交，本轮没有升版、commit、push、tag 或发版。后续要宣称 CI 全量通过，仍需单独处理上述 runtime-dir 测试失败；不得用架构门控的通过替代业务回归。

AST 门控不能识别所有运行期反射或刻意规避，也不能代替模块职责评审。基线数值和清单的修改必须随功能 diff 一起评审，禁止通过抬高预算让违规消失。
