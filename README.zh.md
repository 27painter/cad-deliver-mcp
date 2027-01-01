# cad-deliver-mcp

[![PyPI](https://img.shields.io/pypi/v/cad-deliver-mcp?logo=pypi)](https://pypi.org/project/cad-deliver-mcp/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/27painter/cad-deliver-mcp/blob/main/LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24939174.svg)](https://doi.org/10.5281/zenodo.24939174)

[English](README.md) | 中文

面向 CAD 产物的交付前门禁：**暂存、离线核验、再放行。**

它存在的理由是：*「模型说做完了」不等于交付*。这个服务不需要启动任何商业 CAD 运行时就能解析生成的
CAD 文件，按几何完整性与制图规范判断图纸是否成立；只要某个文件无法被检查，它返回 `UNKNOWN`，而不是
`PASS`。

---

## 快速开始与 MCP 客户端配置

### 安装

```bash
pip install "cad-deliver-mcp[mcp]"   # 命令行 + MCP 服务端
pip install cad-deliver-mcp          # 仅命令行
```

`ezdxf` 与 `PyMuPDF` 是默认依赖，这是有意的：少了它们，每个 DXF 和每个 PDF 都会被报成 `UNKNOWN`，
而一个只会说「判不了」的检查器没有安装价值。若想跟踪仓库而非发布版：

```bash
pip install "cad-deliver-mcp[mcp] @ git+https://github.com/27painter/cad-deliver-mcp.git"
```

### 客户端配置（`mcp_config.json`）

任何支持 MCP 的客户端都能接入，例如 Codex CLI、Claude Code、DeepSeek Harness。把下面这段加进它的
MCP 配置。**Windows 上强烈建议设置 `PYTHONUTF8=1`**，因为国标图层名与标题栏属性都是中文：

```json
{
  "mcpServers": {
    "cad-deliver": {
      "command": "python",
      "args": ["-m", "cad_deliver.server"],
      "env": {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```

本包同时注册了两个命令行入口，所以下面这种写法等价：

```json
{ "mcpServers": { "cad-deliver": { "command": "cad-deliver-mcp", "args": [] } } }
```

---

## 三阶段提交协议

```text
deliver_stage(paths, profile="GB_T_TIER1")  ──▶  STAGED    （复制文件、记录 SHA-256）
deliver_verify(staging_id)                  ──▶  VERIFIED  （离线确定性检查）
deliver_commit(staging_id, target_dir)      ──▶  COMMITTED （原子放行到目标目录）
```

* **`deliver_commit` 只接受 `VERIFIED` 状态。**
* 它在提交时重新计算暂存文件的哈希，核验之后被改动过的文件会被拒绝放行。
* 它拒绝覆盖 `target_dir` 中的同名文件，除非显式传入 `overwrite=True`——同名是版本决策，
  **绝不自动发明 `_1` 或 `_v2` 后缀**。
* **`deliver://audit/{staging_id}`** 作为 MCP 资源暴露完整审计记录：文件哈希、每一次核验尝试、
  结构化发现项，以及确定性的修复指令。

### 状态机买到了什么，没买到什么

它让「已核验」到「已放行」之间的空档变得可见。模型在核验之后又改了文件，提交时的 SHA-256 比对会抓住。

但它**不是**安全沙箱。模型完全可以把文件改完再 stage 一次，拿到干净的 `VERIFIED`。审计库记录
`attempts` 与 `history`，让这种重入循环在审计中可见——这是**协议纪律**，不是安全边界。

### 原子落盘与协议隔离

* **文件落在哪里：** 暂存在 `%TEMP%/cad-deliver-staging/<id>/`（可用 `CAD_DELIVER_STAGING` 覆盖）。
  提交之前不会碰用户的交付目录。提交时每个文件先写成 `<target_dir>/<name>.partial`，刷盘后通过
  `os.replace` 原子提升为正式名——崩溃不会留下半个文件，也避免了跨盘符改名失败。
* **`stdout` 是协议通道：** `stdio` 上的 MCP 用 `stdout` 传 JSON-RPC 帧。`server.py` 在**传输层
  初始化之前的导入阶段**就把 `print` 重定向并把 `logging` 配置到 `stderr`，确保随手的诊断输出不会
  污染协议帧。

---

## 架构与目录结构

```text
src/cad_deliver/
├── models.py          # ParsedDrawing、Check、Verdict、StageState —— 核心契约
├── core.py            # 常量与 SHA-256 文件摘要
├── taxonomy.py        # 七个图层角色、别名表、归一化
├── parsers/           # 唯一允许导入 CAD 库的一层
│   ├── dxf.py         #   ezdxf → ParsedDrawing
│   ├── dxf_fixer.py   #   安全的副本修复器（--apply-fixes，不动几何）
│   └── dwg.py         #   DWG → DXF 转换（ODA / LibreDWG / 自定义命令模板）
├── geometry/          # 与制图标准无关的几何完整性检查
│   ├── dxf_checks.py  #   标注、单位、图幅、线宽、字体、标注文字与几何是否一致
│   ├── pdf_checks.py  #   页面尺寸与文字层验证
│   ├── step_checks.py #   FILE_SCHEMA、实体数量、原始坐标包围盒
│   ├── topology.py    #   轮廓闭合：0.01 mm 容差下的悬空端点
│   ├── model_checks.py
│   └── review_checks.py
├── standards.py       # 半交付模式：取值必须来自 standards.json
├── pipeline.py        # 核验内核：一个路径进，一个判定出
├── state_machine.py   # STAGED / VERIFIED / COMMITTED + 持久化审计库
├── server.py          # MCP stdio 接口：5 个工具 + 2 个只读资源（audit、rules）
├── rules/             # 可插拔的制图标准规则
│   ├── base.py        #   BaseStandardRule(ABC) + 注册表
│   ├── codes.py       #   稳定的机器码（E_… / W_…）
│   ├── taxonomy.py    #   cad_deliver.taxonomy 的兼容再导出
│   ├── registry.py    #   PROFILES + SEVERITY_PROFILES + 执行器
│   └── gb/            #   GB/T 14689 幅面、GB/T 4457.2 图层与闭合、GB/T 10609.1 标题栏
├── spec.py            # 声明式交付需求规格（--spec / MCP spec）
├── attestation.py     # in-toto Statement v1 与可选 DSSE / cosign 辅助
├── config.py          # TOML 配置向上发现、校验与优先级合并
├── baseline.py        # 历史欠账基线生成与内容指纹匹配
├── waivers.py         # TOML 豁免模型、校验、自动发现与匹配器
├── report_formats.py  # SARIF 2.1.0、GitHub 注解与 JUnit XML 渲染器
└── cli.py             # 由 dsh-sw-cad 调用的向后兼容命令行
```

### 被强制的正交分层

| 层 | 知道什么 | 允许导入 |
| :--- | :--- | :--- |
| `parsers/` | 原始 CAD 格式（`.dxf`、`.dwg`、`.pdf`、`.step`） | `ezdxf`、`pymupdf` |
| `geometry/` | 只有 `ParsedDrawing` 事实（不含制图标准） | 标准库 + `models` |
| `rules/` | `ParsedDrawing` 事实 + 某一项制图标准 | 标准库 + `models` |

一条规则就是 `ParsedDrawing` 上的纯函数。它从不打开磁盘文件，也不知道是谁调用了它——profile 单独
决定严重级。只要 `geometry/` 或 `rules/` 导入了 CAD 库，`tests/test_layering.py` 就会让测试失败。

分层有**两种**强制手段，不是一种。导入检查挡住新增依赖；`ParsedDrawing` 上**没有**活文档字段挡住另一
条路——某个实现完全可以把 CAD 对象塞进一个不透明的字段，通过导入扫描，却照样读到文档。
`tests/test_parsers.py` 断言这个属性不会回来。

---

## 制图规则与 Profile

### `GB_T_TIER1` 中的四条规则

| 规则 ID | 标准 | 什么情况下阻断 |
| :--- | :--- | :--- |
| `gb.sheet_size` | GB/T 14689-2008 | 图幅超出 A4–A0（横竖均可，±2 mm 容差） |
| `gb.layer_taxonomy` | GB/T 4457.2-2003 | 标注不在其语义层、轮廓留在 `0` 层，或图层名无法归类 |
| `gb.closed_profile` | GB/T 4457.2-2003 | 轮廓环留下悬空端点（`0.01 mm` 容差下 `degree == 1`） |
| `gb.title_block` | GB/T 10609.1-2008 | 缺少标题栏块引用，或必填属性（`图名` / `图号` / `比例`）为空 |

* **为什么标题栏必须查到属性级：** 只查块是否存在什么也证明不了——空标题栏也是存在的。
  `gb.title_block` 检查 `ATTRIB` 的值，必填字段为空就阻断，而这正是 LLM 模型最容易产出的缺陷。
* **为什么闭合要按端点度数判：** SolidWorks 与 NX 的真实导出经常把视觉上闭合的环写成 DXF
  `closed` 标志位为 `False`、末点与首点重合。只信标志位会在合法工业图上误报——*一个总喊狼来了的门禁
  会被关掉*。端点按 `0.01 mm` 容差吸附，只有真正的悬空顶点（`degree == 1`）才报。
  注意吸附必须用邻域搜索而不是 `round(x / 容差)`：按格子取整只能把半个格内的点合并，0.008 mm 的
  往返误差仍会被判成断点。

每一条失败都附带可执行动作。只说「有问题」的发现项，对 agent 而言就是噪声；闭合规则会报出缺口坐标
以及该怎么补。

### Profile 与严重级覆盖

```python
PROFILES = {
    "LEGACY_COMPAT":  [],                 # 与 dsh-sw-cad 2.2.0 逐字节兼容
    "GEOMETRY_ONLY":  [],                 # 只做通用几何检查，不含制图标准
    "GB_T_TIER1":     ["gb.sheet_size", "gb.layer_taxonomy", "gb.closed_profile", "gb.title_block"],
    "ISO_216_TIER1":  ["gb.sheet_size"],  # 同一条规则在 ISO 216 下复用
}
```

`SEVERITY_PROFILES` 把机器码（`E_TITLE_BLOCK`、`E_SHEET_SIZE` 等）按 profile 映射到 `ERROR` 或
`WARNING`，使得 `GB_T_TIER1` 下可以严格阻断，而 `LEGACY_COMPAT` 下保持向后兼容。

```python
from cad_deliver.rules import run_profile

for result in run_profile(drawing, "GB_T_TIER1"):
    print(result.code, result.severity.value, result.detail, result.fix)
```

---

## 跨生态对照与复现

`benchmarks/fixtures/real_sw` 保存了用 **SolidWorks 2025** 导出的同一批 15 个零件，与 `benchmarks/fixtures/real`（AutoCAD 2025）在同一套规则与门禁下对比：

```text
| 来源               | CAD 系统   | n  | PASS | FAIL | UNKNOWN |
|--------------------|------------|----|------|------|---------|
| `fixtures/real`    | AutoCAD    | 15 |   15 |    0 |       0 |
| `fixtures/real_sw` | SolidWorks | 15 |    0 |    2 |      13 |
```

用发布出去的命令行可直接复现 SolidWorks 这行结果（退出码 `0`=PASS、`1`=FAIL、`2`=UNKNOWN）：

```bash
python -c "import glob, os, subprocess, sys, tempfile; out=os.path.join(tempfile.gettempdir(), 'sw_check.json'); codes=[subprocess.run([sys.executable, '-m', 'cad_deliver.cli', f, '--profile', 'GB_T_TIER1', '--out', out, '--quiet'], stdout=subprocess.DEVNULL).returncode for f in sorted(glob.glob('benchmarks/fixtures/real_sw/*.dxf'))]; print(f'PASS={codes.count(0)} FAIL={codes.count(1)} UNKNOWN={codes.count(2)}')"
# -> PASS=0 FAIL=2 UNKNOWN=13
```

逐文件裁决与总体裁决由 `pipeline.FileVerdict` 单点决定，CLI 与 MCP 共用；`CRITICAL_RULES` 上的规则弃权在两个入口都不会退化为 `PASS`。

---

## 命令行用法与退出码

```bash
cad-deliver <目录|文件>... [--profile LEGACY_COMPAT|GB_T_TIER1|GEOMETRY_ONLY|<自定义>] \
                            [--spec delivery-spec.toml] [--attestation statement.json [--sign]] \
                            [--rules-dir ./company_rules] [--require drawing,pdf] [--out delivery.json] \
                            [--config file.toml|'key = value'] [--isolated] \
                            [--baseline .cad-deliver-baseline.json] [--show-baselined] \
                            [--waivers file.toml] [--strict-waivers] [--show-suppressed] \
                            [--format tty|json|sarif|junit|github] [--json] [--quiet] \
                            [--fix-dry-run | --apply-fixes [--fix-out-dir DIR]] \
                            [--redact] [--new-from-rev REV] [--cache-dir DIR]
```

* **修复计划、置信度、脱敏与 diff（1.7.0）：** 输出结构化安全修复计划（`--fix-dry-run`），仅修改副本并自动重跑核验（`--apply-fixes`），在报告中区分 `measured` / `inferred`（比例推断标为 `inferred`），脱敏绝对路径与用户名（`--redact`），仅验 git 变更文件（`--new-from-rev`），以及可选的 SHA-256 单文件缓存（`--cache-dir`）。

* **扩展能力（1.6.0）：** 通过 `cad_deliver.rules` entry point 或 `--rules-dir` 加载外部规则，通过 `--spec` 声明交付需求，通过 `--attestation` 输出未签名的 in-toto Statement v1 声明（`signature: null`，可选通过 `--sign` 调用外部 `cosign`）。详见 [docs/extensibility.md](docs/extensibility.md)。

* **配置与基线：** 从目标目录向上自动发现 `cad-deliver.toml` 或 `pyproject.toml [tool.cad-deliver]`（优先级：CLI > 内联 `--config` > 显式 `--config` 文件 > 项目配置 > 用户配置 > 默认；`--isolated` 可关闭全部发现）。通过 `cad-deliver baseline <目录|文件>... --out .cad-deliver-baseline.json` 生成基线并用 `--baseline` 只拦新增错误。详见 [docs/baseline.md](docs/baseline.md)。

* **豁免（Waiver）：** 目标目录下的 `.cad-deliver-waivers.toml` 会自动发现（也可通过 `--waivers <file>` 显式指定）。豁免只作用于已判定的 `ERROR` 级失败，`BLOCKED` 检查与关键规则弃权（`UNKNOWN`）绝不允许被豁免成 `PASS`。完整字段与状态说明见 [docs/waivers.md](docs/waivers.md)。
* **规则目录与解释：** 运行 `cad-deliver rules [--json]` 查看全部规则与内置检查，或运行 `cad-deliver explain <CODE|rule_id> [--json]` 查询标准条款、前置条件、阈值、证据字段、修复建议与夹具示例（同样可通过 MCP 只读资源 `deliver://rules` 及自动生成的 [docs/rules.md](docs/rules.md) 获取）。

* **默认 profile 的差异：** 命令行默认 `LEGACY_COMPAT`，让现有的 `dsh-sw-cad` 工作流保持完全一致的
  向后兼容；而 MCP 服务端默认 `GB_T_TIER1`，让 agent 一接入就处于严格门禁之下。`normal` 与 `half`
  作为 `LEGACY_COMPAT` 的旧写法仍然接受。

### 输出格式（`--format`）

`delivery.json` **永远**按原契约写入 `--out`；`--format` 只决定 **stdout 的渲染**，`--json` 保留为
`--format json` 的别名。`--quiet` 只压制 `tty` 的详细输出，不影响机器可读格式。

| 格式 | 面向场景 | 说明 |
| :--- | :--- | :--- |
| **`tty`** *(默认)* | 终端 / 人工阅读 | 保持原有逐文件输出与裁决尾行 |
| **`json`** | 脚本 / `--json` 别名 | 向 stdout 输出与 `delivery.json` 相同的 JSON |
| **`sarif`** | IDE / GitHub code scanning | 经 OASIS schema 校验的 SARIF 2.1.0；相对路径 + `handle`/`location` 映射至 `logicalLocations` |
| **`github`** | GitHub Actions PR 注解 | 输出 `::error` / `::warning`（相对路径 `file=` 与 `title=`）；CAD 无行号，省略 `line=` 不编造 |
| **`junit`** | CI 测试面板 | 每文件一个 `<testcase>`（`FAIL` → `<failure>`、`UNKNOWN` → `<error>`、告警 → `<system-out>`、`skipped="0"`） |

**为何 `BLOCKED` / `UNKNOWN` 映射为 `error`（绝不是 `note` 或 `skipped`）：** SARIF 的 `level`
只有 `error` / `warning` / `note`，而 CI 面板通常把 JUnit `<skipped>` 当成通过。未检查或关键规则
弃权不等于通过，因此 `report_formats.py` 在 SARIF 中输出 `level: "error"` 与
`properties: {verdict: "UNKNOWN", blocked: true}`，在 GitHub 注解中输出带 `UNKNOWN:` 前缀的
`::error`，在 JUnit 中输出 `<error type="UNKNOWN">`。

| 退出码 | 含义 |
| :---: | :--- |
| **`0`** | **PASS** —— 在当前 profile 下交付成立 |
| **`1`** | **FAIL** —— 至少一项 `ERROR` 级检查失败 |
| **`2`** | **UNKNOWN** —— 无法判定（缺少解析器/转换器，或文件不可读） |

**`2` 永远不会是「通过」。** 被跳过的检查不能伪装成成功，因为下游 agent 看到 `PASS` 就不再往下查了。

即使工具自身跑不起来，这条契约依然成立：`cad-deliver-mcp` 无法导入时，`dsh-sw-cad` 入口仍会写出一份
`verdict: unknown` 的 `delivery.json` 并以 `2` 退出。报告缺席会被调用方理解成*「没什么可抱怨的」*。

---

## 支持的格式与能力边界

| 格式 | 检查内容 |
| :--- | :--- |
| **`.dxf`** | `DIMENSION` 实体、语义图层分类、`$INSUNITS`、纸空间布局、ISO 216 / GB/T 14689 图幅、比例声明、线宽分级、CJK 字体、重叠标注文字、标题栏属性、轮廓闭合，以及被覆盖的标注文字与底层几何是否一致 |
| **`.dwg`** | 版本标记；装有 ODA / LibreDWG 时转换后按 `.dxf` 完整检查 |
| **`.pdf`** | 页面尺寸是否合 ISO 216，以及是否存在真实的矢量文字层 |
| **`.step`** | `FILE_SCHEMA`（AP203 / AP214 / AP242）、实体数量、原始坐标包围盒 |
| **`.sldprt` / `.sldasm`** | 文件存在性、非零大小、二进制签名（没有原生 CAD 运行时时，对内部 B-Rep 几何明确报 `UNKNOWN`） |
| **`*_review_report.json`** | `evaluation.status`、issues 列表为空、checks 区块非空，以及声称生成的预览图在磁盘上确实存在 |

### 明确不做的事

本门禁**不**判断工程设计意图：尺寸公差与配合（`H7/g6`）、材料选择、热处理、尺寸链闭合，以及可加工性。
`PASS` 保证的是结构与制图规范的完整性——不是车间签字放行。

---

## 开发与路线图

```bash
pip install -e ".[dev]"
pytest
```

测试套件同时也是普通脚本，所以 pytest 是可选的：

```bash
python tests/test_rules.py
```

各测试套件：
* `tests/test_layering.py` —— 强制 `geometry/` 与 `rules/` 零 CAD 库导入
* `tests/test_geometry.py` 与 `tests/test_topology.py` —— 包围盒退化、容差吸附的环闭合、图层过滤
* `tests/test_rules.py` —— 28 个单元测试，全部基于纯内存 `ParsedDrawing` 夹具
* `tests/test_server.py` —— 端到端 `stage → verify → commit`、SHA-256 篡改拒绝、同名冲突拒绝
* `tests/test_verdict_aggregation.py` —— 弃权传播（`UNKNOWN`）、未知类型阻断及重名拒绝（CLI 与 MCP）
* `tests/test_cr_batches.py` —— 损坏 PDF 阻断、多路径暂存、TTL 清理、GBK/UTF-8 编码告警、`dim_text` 去重、单次 STEP 遍历、多页 PDF 与目标路径白名单
* `tests/test_f_batch.py` —— `--fix-dry-run`、仅改副本的 `--apply-fixes`、`confidence: "inferred"`、`--redact`、`--new-from-rev` 与 `--cache-dir`
* `tests/test_external_rules.py` —— entry point 与 `--rules-dir` 外部规则加载、自定义 profile、未知规则 fail-closed 与插件分层约束
* `tests/test_spec.py` —— `--spec` 交付需求驱动、缺项/缺值 FAIL、弃权 UNKNOWN 及 MCP 哈希锁定/防篡改
* `tests/test_attestation.py` —— in-toto Statement v1 subject SHA-256 校验、DSSE 往返与 MCP 审计资源附带
* `tests/test_config.py` —— 向上配置发现、多级优先级、`--isolated`、坏 TOML 报错、未知键告警与 `severity` 覆盖
* `tests/test_baseline.py` —— 基线生成与匹配、改文件后新增缺陷仍阻断、`W_BASELINE_STALE`、不压制 `UNKNOWN`/`BLOCKED` 与元数据忽略
* `tests/test_rules_doc.py` —— `docs/rules.md` 与注册表同步断言、`rules` / `explain` 命令稳定性、未知 ID 提示、示例夹具存在性及 `deliver://rules` 一致性
* `tests/test_waivers.py` —— 豁免命中、过期、stale、未知 code/rule、空 reason、防绕过 `UNKNOWN` 与篡改检测（CLI 与 MCP 一致）
* `tests/test_report_formats.py` —— SARIF 2.1.0 schema 校验、`real` / `real_sw` 五格式一致性、`UNKNOWN` / `BLOCKED` 语义及 `--format` / `--json` / `--quiet` 行为
* `tests/test_legacy_compat.py` —— 退出码 `0 / 1 / 2` 与 `LEGACY_COMPAT` 门禁一致性
* `tests/test_packaging.py` —— 版本一致性，以及 PyPI 会在上传时拒绝的分类器

### 路线图
- [x] **核心引擎与 2PC MCP 服务端：** 正交 `ParsedDrawing` 契约、`GB_T_TIER1` 规则集、原子提交库，以及 `dsh-sw-cad` 命令行集成。
- [x] **50 题混合基准集（`benchmarks/`）：** 15 个脱敏的真实 SolidWorks/NX 导出 + 15 个参数化 `ezdxf` 夹具 + 20 个确定性缺陷注入用例，在 G1–G3 基线上评估召回率、误杀率与耗时。

## 归档与引用

与论文 *Abstention Is Not a Pass: Pre-Delivery Verification for LLM-Generated CAD Drawings*（Aochen Wang, School of Mechanical Engineering, Liuzhou Institute of Technology）配套的核心源码（按 `wc -l` 计 `4,993` 行）、`96` 项自动化测试（`2,814` 行）、`50` 题混合基准集、`15` 件 AutoCAD 2025 / SolidWorks 2025 导出、`24` 次闭环修复实验、[`benchmarks/results/1.1.0/`](benchmarks/results/1.1.0/) 复核快照，以及三项只读修稿扩展脚本与结果表（`ablate_binary_gate.py` → `binary_gate_ablation.csv`、`sweep_thresholds.py` → `threshold_sensitivity.csv`、`eval_iso_profile.py` → `iso216_profile.csv`），均已于 `v1.1.1` 永久归档于 Zenodo：

- **DOI：** [10.5281/zenodo.24939174](https://doi.org/10.5281/zenodo.24939174)

> **版本口径说明：** 原始初审冻结快照 `v1.0.1`（[DOI: 10.5281/zenodo.24625649](https://doi.org/10.5281/zenodo.24625649)）保留初始 `benchmarks/results/*.csv`，`v1.1.0`（[DOI: 10.5281/zenodo.24886842](https://doi.org/10.5281/zenodo.24886842)）在 [`benchmarks/results/1.1.0/`](benchmarks/results/1.1.0/) 冻结了去重后快照与 96 项 `UNKNOWN` 传播加固测试：50 题召回率（`20/20`）、误杀率（`0/30`）、跨生态对照（`15/0/0` 与 `0/2/13`）及消融结果均保持不变，仅尺寸文本不匹配样本的 `counts.errors` 从 `2` 降为 `1`。最新 `v1.1.1` 版（`10.5281/zenodo.24939174`）进一步完整归档了上述三项只读修稿扩展脚本、结果 CSV 与同步后的论文源码。

## 版本

### 1.7.1

修复 1.7.0 审查报告中的全部 P1/P2/P3 问题：跨子目录同名隔离（`report_formats`、`baseline`、`dxf_fixer`）；
移除标题栏 `"TBD"` 自动填充并让 `--apply-fixes` 顶层裁决/退出码始终绑定原文件（副本复核结果写入 `fix_applied`）；
`crashed` 文件在全部格式中报 `E_FILE_CRASHED` 并计入 `counts.failures`；空 `--new-from-rev` diff 显式写入
`diff_filter` 与 `not_checked`；消除过期豁免重复计数；补充 `TOOL_CODES` 至 `rules`/`explain`/`docs/rules.md`；
移除 attestation 中冗余的 `predicate.signature`；MCP 接入用户级配置回退且默认 `auto_waivers=False`；
`ruleset_digest()` 对外部规则源码字节计算哈希；JUnit 混合 FAIL+UNKNOWN 时输出 `<system-err>`；弃权项使用具体 `rule_id`。

<details>
<summary>更早版本</summary>

- **1.7.0** — 新增结构化安全修复计划（`--fix-dry-run` 与基于副本的 `--apply-fixes`、`parsers/dxf_fixer.py`）、`confidence: "measured" | "inferred"` 维度、`--redact` 脱敏输出、`--new-from-rev` git diff 增量检查与可选 `--cache-dir` SHA-256 缓存。

- **1.6.0** — 新增外部规则插件入口（`cad_deliver.rules` entry point、`--rules-dir`、自定义 `[profiles]`）、声明式交付需求（`--spec` 与 MCP `deliver_stage(..., spec=...)`）与 in-toto Statement v1 声明（`--attestation`、DSSE 辅助函数、MCP 审计资源附带，默认未签名）。详见 [docs/extensibility.md](docs/extensibility.md)。

- **1.5.0** — 新增 TOML 配置向上发现（`cad-deliver.toml`、`pyproject.toml [tool.cad-deliver]`、用户配置、内联 `--config`、`--isolated` 及按 code 的 `severity` 覆盖）与基于内容指纹的历史基线（`cad-deliver baseline`、`--baseline`、`--show-baselined`、`W_BASELINE_STALE`、`ruleset_digest`）。详见 [docs/baseline.md](docs/baseline.md)。

- **1.4.1** — 在 `BaseStandardRule` 上补齐规则文档元数据，新增 `cad-deliver rules [--json]` 与 `cad-deliver explain <CODE|rule_id> [--json]`、只读 MCP 资源 `deliver://rules` 以及由注册表自动生成的 [docs/rules.md](docs/rules.md)（`scripts/gen_rules_doc.py --check`）。

- **1.4.0** — 将 CLI 与 MCP 裁决聚合统一收敛至 `pipeline.summarize()`，并新增可审计的 TOML 豁免机制（`cad_deliver/waivers.py`、[docs/waivers.md](docs/waivers.md)）：支持必填 `reason`、`expires`、`W_WAIVER_STALE` / `--strict-waivers`、自动发现、`--show-suppressed` 及 MCP 两阶段 SHA-256 锁定；`BLOCKED` / `UNKNOWN` 绝不可被豁免为 `PASS`。

- **1.3.0** — 新增 `--format tty|json|sarif|junit|github` 多格式 stdout 输出（`cad_deliver/report_formats.py`），`delivery.json` 仍按原契约写入 `--out`，`--json` 保留为 `--format json` 别名；`BLOCKED` / `UNKNOWN` 在 SARIF 2.1.0 / GitHub 注解中映射为 `error`，在 JUnit 中映射为 `<error type="UNKNOWN">`（绝非 `note` / `skipped`）；`FIX_HINTS` 与 `CRITICAL_RULES` 下沉至 `core.py`。

- **1.2.0** — 将 `half` 模式材料检查改为字段提取（`材料` / `MATERIAL`），新增三项可选声明检查（`heat_treatment`、`surface_treatment`、`general_tolerance`）及单公差配合检查（`φ40H7`），并在 `normal` 与 `half` 两种模式下均填充 `not_checked`。
- **1.1.1** — 在 `benchmarks/` 下新增三项只读修稿扩展脚本与结果表（`ablate_binary_gate.py` → `binary_gate_ablation.csv`、`sweep_thresholds.py` → `threshold_sensitivity.csv`、`eval_iso_profile.py` → `iso216_profile.csv`），不修改原有夹具与冻结 CSV；同步论文源码（`paper/main.tex`、`paper/references.bib`），并在 Zenodo 完成永久归档（`10.5281/zenodo.24939174`）。

- **1.1.0** — 新增 `deliver_list` / `deliver_abort` MCP 工具、`CAD_DELIVER_ALLOWED_TARGETS` 目标路径白名单、GBK/UTF-8 编码告警（`dxf.encoding`）、CI 真实夹具门禁与 `benchmarks/results/1.1.0/` 快照；去重 `models.analyse_dim_texts`，以显式 `delivery_mode` 取代全局 `standards.PROFILE`，改为单次 STEP 遍历与多页 PDF 检查，将损坏 PDF 统一判为 `UNKNOWN`（退出码 `2`），接入暂存 TTL 清理与图层名 Unicode 连字符归一化。
- **1.0.2** — 修复 CLI 与 MCP 两侧的规则弃权（`UNKNOWN`）传播（`CRITICAL_RULES` 弃权不再退化为 `PASS`），将不支持的文件类型阻断为 `UNKNOWN`（`file.kind`），拒绝跨子目录重名覆盖（`E_DUPLICATE_NAME`），并新增 `tests/test_verdict_aggregation.py`。
- **1.0.1** — 对齐包版本号、Git 标签与 Zenodo 归档记录（`10.5281/zenodo.24625649`），在论文中补齐作者单位与数据代码可用性声明，将 DOI 徽章与归档说明同步至中文 README，并修复 PyPI 许可证徽章链接。
- **1.0.0** — 首个全部指标可由仓库文件复现的正式版：确立三态裁决语义（`PASS` / `FAIL` / `UNKNOWN`）、规则池/profile/严重级正交分离、结构化证据与可执行修复建议、两阶段提交 MCP 服务端（`STAGED` → `VERIFIED` → `COMMITTED`）、50 题基准集与消融/VLM/`.dws`/SolidWorks 对照、`gb.dim_text` 比例视图识别，并将 `mcp` 依赖钉在 `>=1.20,<2`。
- **0.2.0** — 首个公开发布：`cad-deliver` 命令行与 `cad-deliver-mcp` MCP 服务端、`GB_T_TIER1` / `LEGACY_COMPAT` / `GEOMETRY_ONLY` / `PROFILE_CLOSURE` / `ISO_216_TIER1` 规则档、`.dxf`/`.dwg`/`.pdf`/`.step`/`.sldprt`/`.sldasm`/`*_review_report.json` 离线解析器及强制正交分层。

</details>

## 许可

[MIT](https://github.com/27painter/cad-deliver-mcp/blob/main/LICENSE)