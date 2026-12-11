# 通用测序送样登记表自动填写 SOP（生工双模板 + 任意测序公司模板自适应）

> 本手册定义跨课题通用的 **“选定测序公司模板与测序方式 → 自动解析 `.dna`/`.gb`/`.fasta` 图谱 → 查抗性 + 优先匹配 200+ 免费通用引物/本地引物库或自动设计全质粒唯一/步移引物 → 字节级无损写入原厂 Excel 模板并回读校验”** 工作流。

---

## 一、支持的两大模板来源

### 1. 内置生工生物双官方空白模板（零配置开箱即用，0 个人数据）
* **生工一代 Sanger 模板**（`scripts/templates/sangon_sanger_template.xlsx`，版本 `20240618`，5 个工作表）：
  * 主填表页 `上传列表`（A–P 列，第 4 行起填，**每条引物反应占 1 行**）：
    * `A` 样品名称、`C` 样品类型（下拉：`菌株`/`质粒`/`PCR产物(已纯化)`/`PCR产物(未纯化)`/`其他类型`）、`E` 抗性（菌株必填）、`F` 载体名称、`G`/`H` 片段长度最小/最大值、`I` 引物名称、`K` 引物类型（下拉：`通用`/`自带`/`合成`/`暂存引物`/`参照`）、`L` 测序要求（下拉：`单向`/`双向`/`测通`/`多向`）、`M` 备注、`N` 引物序列（合成引物必填，通用引物留空；O/P 列仅限旧 KBSeq，Sanger 模式自动留空）。
  * 第 2 页 `通用引物` 内置 **200+ 生工官方免费通用引物**（如 `M13-47`、`M13-48`、`T7`、`T7-TER`、`SP6`、`CaMV35S-f`、`pEGFP-N3`、`pENTR-F` 等），引擎会在测序规划时自动全质粒比对优先复用，省去合成引物费用与时间。
* **生工三代 KBSeq 模板**（`scripts/templates/sangon_kbseq_template.xlsx`，版本 `KBSeq20251126`）：
  * 主填表页 `上传列表`（A–L 列，第 4 行起填，**每个样品占 1 行**）：
    * `A` 测序类型（下拉：`KBSeq全长测序（三代）`、`KBSeq插入片段测序（三代）`、`KBSeq全长测序（二代+三代）`、`KBSeq全长测序（二代）`、`混合PCR产物测序(三代)`、`三代16S菌种鉴定(PCR产物)`、`三代ITS菌种鉴定(PCR产物)`）；
    * `B` 样品名称、`D` 样品类型、`E` 参考序列（PCR 产物必填）、`F` 抗性（菌株必填：`kana`/`amp`/`spec`/`chl`）、`G` 目标总长度、`H` 质粒总长度、`I` 样品说明/备注（**生工官网硬限制 ≤ 10 字符，常规留空**）、`J`/`K` 正反向分析引物序列（仅用于生信截取区段，无需寄实体引物；全长测序时自动留空）。

### 2. 任意第三方测序公司模板（擎科 / 金唯智 / 铂尚 / 诺禾 / 课题组自建表）
只需提供一次该公司官网下载的空白 `.xlsx` 模板（若为老式 `.xls`，先在 Excel / WPS / LibreOffice 中「另存为 `.xlsx`」）：
1. **自动探测模板结构**：
   ```bash
   python -B scripts/sequencing_order.py inspect-template --template ./vendor_blank.xlsx --format text
   ```
   引擎自动识别：主工作表、表头行、数据起始行（自动跳过“填写示例”行）、宽表（`per_sample`）或长表（`per_primer`）布局、语义列映射、以及模板自带的全部下拉枚举（支持内联列表、跨表范围引用与 Excel `<x14:dataValidations>`）；若模板自带 `通用引物`/`Universal` 工作表，也会自动加载其官方通用引物列表。
2. **一次登记、永久复用（可选）**：
   ```bash
   python -B scripts/sequencing_order.py save-vendor --name tsingke --template ./tsingke_blank.xlsx
   # 如需微调某一列映射，可加 --column-map '{"sample_name":"A","primer_seq":"H"}'
   ```
   登记后保存在与 `agent-hub/` 同级的 `sequencing-order-local.json` 的 `vendors` 节下，下次直接加 `--vendor tsingke` 即可。
3. **语义自动对齐第三方下拉框**：若第三方模板下拉用 `菌液`（而非生工的 `菌株`）、`Kan`/`Amp`（而非 `kana`/`amp`）、`通用引物`/`合成引物`（而非 `通用`/`合成`），引擎在写出前自动对齐到该模板的精确下拉选项，避免上传官网报错。

---

## 二、4 种测序方式（`--method`）选择指南

| 测序方式 (`--method`) | 适用场景 | 引物策略 | 典型命令 |
| :--- | :--- | :--- | :--- |
| **`sanger`**（一代 Sanger） | 验证突变位点、短/中插入片段，或长片段分步测通 | 优先匹配 200+ 免费通用引物 → `.dna`/本地引物库 → 自动设计全质粒唯一合成引物；`--mode auto` 在目标 `> 1420 bp` 时自动启动 **Primer Walking 步移**（默认读长 800 bp、重叠 180 bp） | `fill --method sanger --plasmid pDemo1 --sample S1 --feature GFP` |
| **`whole-plasmid`**（三代全质粒全长） | 完整验证整条质粒骨架、复杂重复结构或无现成引物 | **免引物**，引物列自动留空，目标长度自动等于质粒全长 | `fill --method whole-plasmid --plasmid pDemo1 --sample S1` |
| **`insert-3rd`**（三代插入片段） | 生工 KBSeq 插入片段等只看目标区段的三代测序 | 自动选择/设计双向（`both`）或单向（`forward`/`reverse`）全质粒唯一分析锚点引物（无需实体引物） | `fill --method insert-3rd --plasmid pDemo1 --sample S1 --feature TargetGene` |
| **`custom`**（模板其他下拉项目） | 生工二代+三代、混合 PCR、16S/ITS 或第三方专属项目 | 配合 `--seq-type "<模板下拉原文>"` 与 `--mode none/both/forward/reverse` | `fill --method custom --seq-type "KBSeq全长测序（二代+三代）" --plasmid pDemo1 --sample S1` |

---

## 三、本机多课题与厂商配置（与 `agent-hub` 物理隔离）

`sequencing_order.py` 自动定位与 `agent-hub/` 同级的 **`sequencing-order-local.json`**（若尚未创建但存在旧版 `sangon-kbseq-local.json`，无缝自动兼容读取）：

```json
{
  "default_profile": "default",
  "default_vendor": "sangon",
  "profiles": {
    "default": {
      "owner_name": "YourName",
      "map_dir": "<载体 .dna/.gb/.fasta 图谱目录>",
      "index_xlsx": "<可选：质粒抗性表 .xlsx>",
      "primer_xlsx": "<可选：实验室引物库 .xlsx>",
      "output_dir": "<测序表默认输出目录>"
    }
  },
  "vendors": {
    "tsingke": {
      "template_path": "<第三方公司空白模板 .xlsx 绝对路径>",
      "sheet": "送样单",
      "header_row": 2,
      "data_start_row": 4,
      "row_layout": "per_primer",
      "column_map": {"sample_name": "A", "sample_type": "B", "resistance": "C"}
    }
  }
}
```

---

## 四、内置自动回读校验清单（每次写出必检）
1. **ZIP 与工作簿无损**：ZIP 完整性校验 + 内部文件清单与原模板 100% 一致（完整保留 Logo、样式、多工作表、冻结窗格与全部 `dataValidation`）。
2. **索引越界防火墙**：自动校验全部 `sharedStrings` 索引与 `styles.xml` `cellXfs` 样式索引严格在合法范围内，确保 Excel / WPS 打开零修复弹窗。
3. **业务与下拉校验**：校验必填项、下拉枚举合法性（含生工备注 ≤ 10 字符、片段最大长度 ≥ 最小长度、合成引物必填序列）及每条引物在环状/线性全质粒上的精确唯一结合位点与链方向。
