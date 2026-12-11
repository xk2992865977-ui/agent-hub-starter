---
name: sequencing-order
title: 通用测序送样填表（生工/任意公司）
category: bio
tier: core
aliases: [sequencing, seq, sangon, kbseq, sanger, 测序, 测序表, 送测, 测序登记, 生工, 擎科, 金唯智]
summary: "内置生工一代Sanger+三代KBSeq双空白官方模板，并支持任意公司模板即插即用；选定测序方式后自动查抗性、匹配200+通用/步移引物并字节级无损填表"
description: >-
  跨课题通用测序样本登记表自动填写技能（纯 Python 标准库零依赖）：内置生工生物官方空白 Sanger 一代模板（含 200+ 免费通用引物表）与 KBSeq 三代模板，
  同时支持任意其他测序公司（擎科/金唯智/铂尚/诺禾等）空白 .xlsx 模板即插即用自动探测与无损填表；支持用户自由选择三代全质粒全长、三代插入片段、一代 Sanger（单向/双向/长片段自动 Primer Walking 步移）或模板自带下拉测序方式。
  当用户提到“填测序表”、“生工测序”、“Sanger测序”、“KBSeq”、“三代全质粒测序”、“测序送样”、“擎科/金唯智测序表”、“测某质粒的某一段”，或点名 sequencing-order 时必须立即激活。
---

# 通用测序送样登记表自动填写工作流（生工内置双模板 + 任意公司模板自适应）

本技能为跨课题通用分子克隆测序送样工具，位于 `<agent-hub>/_tools/core/sequencing-order/`，支持任意质粒图谱（`.dna` / `.gb` / `.fasta`）的单样本或批量送测填表。

> **与载体构建衔接**：若需先做质粒构建、模拟克隆、同源重组/酶切/突变/菌落 PCR 引物设计或生成 SnapGene `.dna` / SVG 图谱，请使用同级通用技能 [plasmid-cloning](../plasmid-cloning/SKILL.md)；其生成的 `.dna` 成品图谱可直接交由本技能自动填测序表。

> **按需懒引导原则（未使用本技能前零打扰）**：本技能安装后完全静默，无需提前配置路径或厂商模板；仅当用户首次实际要求填测序表时，才按下方步骤完成本机路径/厂商登记。

## 1. 启动与文件索引

* **仓库总规范**：[AGENTS.md](../../../AGENTS.md)
* **详细填表字段、第三方模板接入与 SOP**：[sequencing_order_sop.md](./references/sequencing_order_sop.md)
* **核心零依赖脚本（纯 Python 3.8+ 标准库，无需 `pip install`）**：[sequencing_order.py](./scripts/sequencing_order.py)
* **内置官方空白模板（0 个人数据，开箱即用）**：
  * 生工一代 Sanger 官方空白模板（含第 2 页 200+ 免费通用引物表）：[sangon_sanger_template.xlsx](./scripts/templates/sangon_sanger_template.xlsx)
  * 生工三代 KBSeq 官方空白模板（版本 `KBSeq20251126`）：[sangon_kbseq_template.xlsx](./scripts/templates/sangon_kbseq_template.xlsx)
* **本机多课题与第三方厂商配置（与 `agent-hub` 平级、物理隔离，不进同步仓库）**：`../../../../sequencing-order-local.json`（兼容自动读取旧版 `../../../../sangon-kbseq-local.json`）

## 2. 首次使用按需询问（仅在缺本机配置时执行一次）

先检查与 `agent-hub` 同级的 `sequencing-order-local.json`（或旧版 `sangon-kbseq-local.json`）是否存在：
* **若已存在**：直接读取配置进入第 3 步，不重复打扰用户。
* **若尚未建立**：一次性简短询问以下 4 项（第 4 项完全可选）：
  1. **送样人姓名**（用于生成 `YYYYMMDD-<姓名>-<厂商>测序样本登记表.xlsx`，也可留空）
  2. **载体 `.dna` / `.gb` / `.fasta` 图谱目录**（或本次直接发单个图谱文件路径）
  3. **测序表默认保存目录**
  4. **【可选】是否已有本地质粒抗性表（`.xlsx`）和/或实验室引物库（`.xlsx`）？** 无表直接留空即可——脚本纯靠 `.dna`/`.gb` 也能自动识别抗性、匹配 200+ 免费通用引物或自动设计全质粒唯一引物。

## 3. 接到测序指令时的标准执行流程

### 第 1 步：确认「测序公司模板」与「测序方式」
* **测序公司 / 模板**：
  * 未特别说明时默认使用内置的**生工生物双官方空白模板**（一代 Sanger 与三代 KBSeq 自动按方式切换）；
  * 若用户提到**其他测序公司**（如擎科、金唯智、铂尚、诺禾等）或发来自己的空白模板：
    1. 若为旧版 `.xls` 格式，提示先在 Excel/WPS 另存为 `.xlsx`；
    2. 运行 `python -B ./scripts/sequencing_order.py inspect-template --template <空白模板.xlsx> --format text` 自动识别工作表、表头行、数据起始行、宽表/长表布局、列映射及所有内置下拉枚举；
    3. 核对映射无误后可调用 `save-vendor --name <厂商代号> --template <模板路径>` 永久写入本机配置，后续直接 `--vendor <厂商代号>` 复用。
* **选择测序方式**（**若用户一句话尚未明确说清测序方式，务必先给下面 4 个选项让用户点选**；若已明确说出则直接跳到第 2 步）：
  1. **一代 Sanger 测序**（`--method sanger`）：支持单向（`forward`/`reverse`）、双向（`both`）与长片段自动 **Primer Walking 步移**（`auto`/`walking`，默认读长 800 bp、重叠 180 bp，优先匹配模板/生工 200+ 免费通用引物 → 图谱内嵌/本地引物库 → 自动设计全质粒唯一合成引物）；
  2. **三代全质粒全长测序（免引物）**（`--method whole-plasmid`）：如生工 `KBSeq全长测序（三代）` 或其他公司全质粒测序，引物列自动留空；
  3. **三代插入片段测序（锚点分析引物）**（`--method insert-3rd`）：如生工 `KBSeq插入片段测序（三代）`，双向夹击或单向锚点分析引物（无需寄实体引物）；
  4. **当前模板自带的其他下拉测序类型**（`--method custom --seq-type "<下拉原文>"`）：例如生工 `KBSeq全长测序（二代+三代）`、`混合PCR产物测序(三代)`、`三代16S/ITS菌种鉴定(PCR产物)`，或第三方模板里的专属项目（可运行 `methods` 随时查看）。

### 第 2 步：先查图谱核对，再一键无损填表
1. **核对质粒图谱、抗性与可用通用/库引物**：
   ```bash
   python -B ./scripts/sequencing_order.py inspect --plasmid pDemo1
   ```
2. **按选定的测序方式与模板填表**：
   * **一代 Sanger 测序（自动选用生工 Sanger 空白模板，或 `--vendor`/`--template` 指定第三方模板）**：
     ```bash
     # 短/中片段自动双向，长片段（>1420 bp）自动 Primer Walking 步移
     python -B ./scripts/sequencing_order.py fill --method sanger --plasmid pDemo1 --sample pDemo1-1 --feature TargetGene
     # 单向正向或单向反向
     python -B ./scripts/sequencing_order.py fill --method sanger --mode forward --plasmid pDemo1 --sample pDemo1-1 --feature TargetGene
     ```
   * **三代全质粒全长测序（免引物）**：
     ```bash
     python -B ./scripts/sequencing_order.py fill --method whole-plasmid --plasmid pDemo1 --sample pDemo1-1
     ```
   * **三代插入片段测序（生工 KBSeq，双向/单向锚点引物）**：
     ```bash
     python -B ./scripts/sequencing_order.py fill --method insert-3rd --plasmid pDemo1 --sample pDemo1-1 --feature TargetGene
     ```
   * **使用任意其他公司空白模板（即插即用或已登记 `--vendor`）**：
     ```bash
     python -B ./scripts/sequencing_order.py fill --template ./tsingke_blank.xlsx --method sanger --plasmid pDemo1 --sample pDemo1-1 --feature TargetGene -o ./20261211-擎科测序表.xlsx
     ```
   * **多样本批量送测**：写成 JSON 数组后运行 `python -B ./scripts/sequencing_order.py fill --batch batch.json`（单批支持混合不同样品的 `method`/`feature`/`mode`）。
   * **防覆盖红线**：默认严禁覆盖当天或历史已有测序表；若已存在同名文件，先提示用户追加序号（如 `-2`）或确认后再加 `--overwrite`。

### 第 3 步：强制验收汇报
向用户清晰回报：输出文件可点击链接、使用的模板/测序方式与生成行数，以及每条样本的 **样品名 / 质粒全长 / 抗性 / 目标区间与长度 / 引物名称、来源（通用/自带/新合成）、序列及全质粒唯一结合坐标**，方便直接核对上传测序公司官网。
