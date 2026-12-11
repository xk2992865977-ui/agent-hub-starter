---
name: plasmid-cloning
title: 分子克隆与载体构建
category: bio
tier: core
aliases: [cloning, plasmid, dna, snapgene, 质粒, 载体, 克隆, 分子克隆, 模拟克隆, 引物, 同源重组, 读码框, 菌落pcr]
summary: "纯 Python 零依赖读写 SnapGene .dna / SVG，多片段模拟克隆、读码框与暗坑体检、菌落 PCR 预测"
description: >-
  跨课题通用分子克隆、质粒构建、引物设计与 SnapGene .dna / SVG 图谱工程技能（纯 Python 3.8+ 标准库，零依赖）。
  支持解析与生成原生 SnapGene .dna 二进制图谱、GenBank .gb、FASTA 与出版级矢量 SVG 图谱；覆盖限制酶切位点扫描（含 Type IIS Golden Gate 与甲基化预警）、无缝同源重组（Gibson / ClonExpress / In-Fusion / LIC）/ 传统酶切连接 / 定点突变与结构域缺失（反向 PCR）/ 菌落 PCR 鉴定引物设计、多片段精确模拟克隆（Features 与引物坐标无损重映射）、融合蛋白读码框与分子量校验、以及结构要素完整性体检（启动子/终止子/抗性/CRISPR Pol III 启动子与 sgRNA scaffold 缺失排查）。
  当用户提到“质粒构建”、“载体构建”、“分子克隆”、“模拟克隆”、“画图谱”、“SnapGene”、“设计引物”、“克隆引物”、“同源重组”、“同源臂”、“Gibson”、“ClonExpress”、“LIC”、“酶切连接”、“酶切位点”、“定点突变”、“缺失突变”、“菌落 PCR”、“验证引物”、“读码框检查”、“查图谱”、“载体设计”或点名 plasmid-cloning 时必须立即激活。
---

# 通用分子克隆、质粒构建与 SnapGene 图谱工作流（plasmid-cloning）

本技能为跨课题通用湿实验分子克隆工具，位于 `<agent-hub>/_tools/core/plasmid-cloning/`，纯 Python 标准库零依赖，适用于任意质粒图谱（`.dna` / `.gb` / `.gbk` / `.fasta`）或裸序列的载体设计、引物设计与模拟克隆出图。

> **与测序登记衔接**：载体构建完成、菌落 PCR 阳性后需要填写测序登记表（生工一代 Sanger / 三代 KBSeq 或任意测序公司空白模板）时，直接衔接同级通用技能 [sequencing-order](../sequencing-order/SKILL.md)——本技能写出的 `.dna` / `.gb` 成品图谱可被 `sequencing_order.py` 直接读取填表。

## 1. 启动与文件索引

* **仓库总规范**：[AGENTS.md](../../../AGENTS.md)（大文件与产物 `.dna` / `.svg` 严禁写入 `agent-hub/`，一律输出至用户指定的工作目录）
* **分子克隆红线与避坑手册**：[cloning_playbook.md](./references/cloning_playbook.md)（融合读码框、起始终止密码子、启动子/终止子/CRISPR scaffold 完整性、甲基化与重复序列避坑）
* **核心零依赖引擎脚本**：[plasmid_cloning.py](./scripts/plasmid_cloning.py)

## 2. 接到载体构建 / 引物设计 / 模拟克隆需求时的标准 5 步流

*(Windows 若 `python` 命中商店占位别名导致空输出退出码 1，请改用 `py -3` 或 `uv run --no-project python`；macOS/Linux 用 `python3`。)*

1. **第一步：先查双亲本图谱并做自动化体检（严禁盲目拼接）**
   * 对骨架载体与供体/插片文件分别运行 `inspect`，核对全长、拓扑、Features、已有引物、唯一单切酶及**自动化健康体检告警**（提前暴露启动子/终止子/CRISPR Pol III 启动子或 sgRNA scaffold 缺失、移码、内部提前终止、重复序列等暗坑）：
     ```bash
     python -B ./scripts/plasmid_cloning.py inspect <vector.dna>
     python -B ./scripts/plasmid_cloning.py inspect <donor_or_insert.dna>
     ```
2. **第二步：选定线性化位点 / 克隆策略**
   * 需要找酶切位点时，自动筛出“载体唯一切点 + 插片内部 0 切点”的安全酶组合：
     ```bash
     python -B ./scripts/plasmid_cloning.py enzymes <vector.dna> --unique --exclude-insert <insert.fa>
     ```
   * 常见策略对照：
     * **无缝同源重组（Gibson / ClonExpress / In-Fusion / LIC）**：单/双酶切或 PCR 线性化 + 15–20 bp 同源臂（默认推荐，无多余疤痕且不怕插片内切）。
     * **传统酶切连接**：双酶切防自连，自动加 5' 保护碱基并校验插片无内切位点。
     * **结构域缺失 / 定点突变（反向 PCR）**：扩增保留骨架 + 15 bp 末端重叠 + `DpnI` 消化模板自环化。
3. **第三步：设计克隆引物并校验 Tm / 唯一性 / 读码框**
   * **同源重组（Gibson / ClonExpress / LIC）**：
     ```bash
     python -B ./scripts/plasmid_cloning.py design-primers --method gibson \
       --vector <vector.dna> --sites EcoRI,BamHI \
       --insert <donor.dna> --insert-feature MyGene --overlap 18
     ```
   * **传统双酶切连接**：
     ```bash
     python -B ./scripts/plasmid_cloning.py design-primers --method restriction \
       --insert <donor.dna> --insert-feature MyGene --fwd-enzyme EcoRI --rev-enzyme BamHI
     ```
   * **结构域缺失或定点突变（反向 PCR）**：
     ```bash
     python -B ./scripts/plasmid_cloning.py design-primers --method delete \
       --vector <parent.dna> --delete-feature DomainX --overlap 15
     ```
   * **常规 PCR 扩增**：`--method pcr --template <file> --feature <name>`
   * *(融合表达需要去终止密码子或补移码碱基/Linker 时，用 `--left-extra` / `--right-extra` 或在 `clone` 中用 `--left-linker` / `--right-linker` 精确控制。)*
4. **第四步：执行精确模拟克隆并写出 SnapGene `.dna` + 矢量 `.svg` 图谱**
   * 单片段模拟克隆（自动重映射骨架与插片全部 Features、可选 `--auto-primers` 嵌入引物、同步校验融合读码框）：
     ```bash
     python -B ./scripts/plasmid_cloning.py clone \
       --vector <vector.dna> --sites EcoRI,BamHI \
       --insert <donor.dna> --insert-feature MyGene --insert-name MyGene \
       --name pMyConstruct --auto-primers --check-frame MyGene,GFP \
       --out-dna <output/pMyConstruct.dna> \
       --out-svg <output/pMyConstruct.svg>
     ```
   * 多片段拼接（如启动子 + CDS + Linker + 标签）使用 `--spec assembly.json`（格式见 [cloning_playbook.md](./references/cloning_playbook.md)）；也可附加 `--out-gb` 输出 GenBank 文件。
   * 已有图谱需单独复核融合蛋白读码框或出矢量图：
     ```bash
     python -B ./scripts/plasmid_cloning.py check-frame <construct.dna> --feature GeneA,Linker,TagB
     python -B ./scripts/plasmid_cloning.py draw-map <construct.dna> -o <output/map.svg>
     ```
5. **第五步：设计菌落 PCR 鉴定引物并向用户交付完整验收单**
   * 基于成品 `.dna` 与空载对照 `.dna` 一键生成菌落 PCR 鉴定引物（输出阳性条带 vs 空载对照条带大小及推荐退火温度）：
     ```bash
     python -B ./scripts/plasmid_cloning.py design-primers --method colony-pcr \
       --template <output/pMyConstruct.dna> --feature MyGene --empty-vector <vector.dna>
     ```
   * **强制交付核对项**：向用户清晰回报 ① 成品 `.dna` / `.svg`（及 `.gb`）文件链接与新质粒总长；② **引物清单表（名称、5'→3' 序列、长度、退火核 Tm 与全长 Tm、GC%、预期 PCR 产物长度）**；③ 左右接缝 ±20 bp 序列与融合读码框 / 理论分子量（kDa）校验结果；④ 所有体检告警（如启动子/终止子/sgRNA scaffold 缺失、甲基化敏感酶、重复元件风险）。
