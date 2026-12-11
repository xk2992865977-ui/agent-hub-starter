# 分子克隆设计红线与避坑手册（Cloning Playbook）

> 本手册沉淀跨课题通用的质粒构建与引物设计科学红线，供 `plasmid-cloning` 工作流在方案审校、模拟克隆与排错时对照核验。

---

## 一、出图与下单前必查 6 条红线

1. **融合蛋白读码框（In-Frame）与终止密码子去留**
   * **N 端融合（`Target–Linker–Tag`）**：上游 `Target` 的 **3' 终止密码子（`TAA`/`TAG`/`TGA`）必须去掉**，否则下游标签/效应域无法翻译；下游 `Tag` 末尾必须保留终止密码子。
   * **C 端融合（`Tag–Linker–Target`）**：上游 `Tag` 去终止密码子；若需独立表达则目标基因自带 `ATG`（真核系统推荐在 `ATG` 上游补 Kozak 序列如 `GCCACC` 或植物常用 `AACA`）。
   * **真实物理连续核验**：`plasmid_cloning.py check-frame --feature A,B` 会自动提取 A 与 B 之间真实的质粒连续序列（含未标注酶切疤痕与 Linker），任何 1–2 bp 移码或跨接产生的内部提前终止（`*`）都会直接拦截。
2. **表达框完整性（启动子 / 终止子 / 抗性 / CRISPR 专检）**
   * **普通蛋白表达框**：确认 `Promoter → (5' UTR/Kozak) → ATG...CDS...Stop → Terminator` 方向一致且无意外反向插入。
   * **CRISPR / dCas9 / CRISPRa 构建专项**：若载体需共表达 sgRNA，**必须同时核查 Pol III 启动子（`AtU6` / `OsU6` / `OsU3` / `hU6` / `7SK`）与完整 `sgRNA scaffold` 序列**（`GTTTTAGAGCTAGAAATAGCAAGTTAAAATAAGGCTAGTCCGTTATCAACTTGAAAAAGTGGCACCGAGTCGGTGC` 或优化型 A-U flip 变体）是否都在新构建中保留，切忌只拷了 spacer 或只拷了启动子而漏掉 scaffold！
   * **植物双元载体**：注意 `LB` / `RB` T-DNA 边界位置，确认目的表达框与植物筛选标记（`Hyg`/`Basta`/`Kan`）都落在 `RB–LB` 之间，大肠杆菌筛选抗性与农杆菌筛选抗性（如 `Kan`/`Spec` + `Rif`/`Gent`）不冲突。
3. **同源重组（Gibson / ClonExpress / In-Fusion / LIC）同源臂规范**
   * 单片段常规重组：同源臂 **`15–20 bp`**（`Tm ≈ 50–58 °C`）；多片段（≥3 片段）推荐 **`20–25 bp`**。
   * 同源臂末端避免强二级结构（连续 `≥ 6 bp` 反向互补发夹）与长单碱基重复（`≥ 5` 个同碱基）。
   * 3' 端基因特异性退火核心推荐 **`18–25 nt`、`Tm 58–62 °C`、`GC 40–60%`、F/R 退火核心 `ΔTm ≤ 3 °C`**，且 **3' 端 14 bp 在模板全质粒上唯一结合**。
4. **传统酶切连接与甲基化避坑**
   * 下单前务必用 `enzymes <vector> --unique --exclude-insert <insert>` 确认所选酶在**载体唯一切割、在插入片段内部 0 切点**。
   * 5' 端必须加 **3–6 bp 保护碱基**（`NotI` / `NdeI` 等需更长保护碱基，脚本内置表已自动附加）。
   * **Dam / Dcm 甲基化陷阱**：`BclI` 被 Dam 完全阻断（大肠杆菌 `DH5α` 切不开，须用 `dam-/dcm-` 菌株）；`XbaI` / `ClaI` / `BspEI` 当识别位点与 `GATC` 重叠时被 Dam 阻断；`ApaI` / `StuI` / `MscI` 与 `CCWGG` 重叠时被 Dcm 阻断。
   * **Type IIS（Golden Gate：`BsaI` / `BsmBI` / `BbsI`）**：注意识别位点必须**朝向插入片段内侧**（使切割后识别序列被丢弃在废片段上，产物中不再残留酶切位点），4 nt 粘性末端须互不回文且彼此不互补。
5. **重复序列与多拷贝启动子陷阱**
   * 植物双元载体常见双 `35S`（如同时驱动目的基因与抗性基因）或重复 `NOS` 终止子。
   * **严禁**把 PCR 扩增引物、同源臂或菌落 PCR / 测序引物落在重复区域内；务必用脚本做全质粒唯一结合校验。
6. **菌落 PCR 鉴定设计规范**
   * 最佳实践为 **“一端在载体骨架 + 一端在插入片段内部”** 的跨接组合（空载严格无带、阳性单一亮带），或 **“跨插入区双侧翼”**（阳性与空载条带长度差至少 ≥ 300 bp 且易于琼脂糖凝胶区分）。
   * 域缺失 / 点突变载体（反向 PCR + `DpnI`）鉴定：必须确认 `DpnI` 消化彻底，并优先跨缺失区扩增看条带缩短，最终以全长/插入段/Sanger 测序（可衔接 [sequencing-order](../../sequencing-order/SKILL.md)）为准。

---

## 二、多片段组装 JSON 规格示例（`clone --spec`）

当需要将 2 个及以上片段（例如：`启动子 + CDS + Linker + 标签`）一次性组装进同一载体切口时，可编写 UTF-8 JSON 并运行 `python -B scripts/plasmid_cloning.py clone --spec assembly.json --out-dna out.dna --out-svg out.svg`：

```json
{
  "name": "pMyVector-GeneA-mYFP",
  "vector": "../workspace/pBackbone.dna",
  "sites": "EcoRI,BamHI",
  "notes": "Gibson 2-fragment assembly: GeneA + GS-linker + mYFP",
  "inserts": [
    {
      "file": "../workspace/pDonor_GeneA.dna",
      "feature": "GeneA",
      "name": "GeneA",
      "rc": false
    },
    {
      "seq": "GGAGGCGGAGGAAGC",
      "name": "GGGGS_linker"
    },
    {
      "file": "../workspace/pDonor_mYFP.dna",
      "feature": "mYFP",
      "name": "mYFP",
      "rc": false
    }
  ]
}
```

* 载体线性化方式除 `"sites"` 外，也支持 `"replace_range": "1000-1500"`、`"insert_at": 1200`、`"replace_feature": "ccdB"`、`"delete_feature": "DomainX"` 或 `"delete_range": "2498-3271"`。
* 插入片段支持 `"file"`（可选配合 `"feature"` 或 `"range"` 与 `"rc": true/false`）或直接写裸序列 `"seq"`。

---

## 三、SnapGene `.dna` 与上游/下游工具互通说明

* **原生 `.dna` 二进制兼容**：`plasmid_cloning.py` 写出的 `.dna` 包含标准 Packet 9（Cookie）、Packet 0（序列与环状/线性标志）、Packet 10（1-based 彩色 Features 与 CDS 自动翻译）、Packet 5（0-based `BindingSite` 内嵌 Primers）与 Packet 6（Notes 克隆记录），可直接在 **SnapGene / SnapGene Viewer** 打开，也可无缝喂给同级技能 **`sequencing-order`** 自动填写生工或任意第三方测序登记表。
* **多软件兜底**：若合作者使用 Benchling / ApE / Geneious，可同时加 `--out-gb <out.gb>` 输出 GenBank 格式，并加 `--out-svg <out.svg>` 生成可直接用浏览器或 Illustrator 编辑的出版级矢量图谱。
