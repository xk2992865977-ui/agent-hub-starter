---
name: group-meeting-ppt
title: 学术组会与科研汇报 PPT
category: writing
tier: core
aliases: [ppt, pptx, slides, 组会, 汇报, 答辩]
summary: "Assertion-Evidence 学术叙事框架 + 无变形嵌图库 + 逐页渲染视觉质检闭环"
description: >-
  跨课题通用学术组会与科研汇报 PPT 制作工作流（含叙事框架、python-pptx 无变形嵌图库与逐页视觉渲染质检闭环）。
  当用户提到“组会 PPT”、“汇报 PPT”、“做个 PPT”、“答辩 PPT”、“讲好一个故事”或点名 group-meeting-ppt 时激活。
---

# 学术组会与科研汇报 PPT 制作工作流

本技能所在目录为 `<agent-hub>/_tools/core/group-meeting-ppt/`，适用于生命科学、计算生物学、农学、理工等各类科研课题的组会进展、新方法探索、文献精讲与阶段汇报，内置：
- 跨课题共享文献标准库索引：[_shared/README.md](../../../_shared/README.md)（制作任何汇报前先按关键词匹配共享文献档案，确保幻灯片与文献原件口径一致）
- 学术叙事与版式参考手册：[academic_ppt_playbook.md](./references/academic_ppt_playbook.md)
- 无变形嵌图与子图精裁辅助库：[ppt_image_utils.py](./scripts/ppt_image_utils.py)
- 逐页视觉渲染质检脚本（Windows PowerPoint COM）：[render_pptx_slides.ps1](./scripts/render_pptx_slides.ps1)

---

## 一、核心原则：先讲好科学故事，再动手画幻灯片

1. **严禁盲目堆图**：科研分析常产出 10+ 张图，**主讲 PPT 绝不全部平铺**。
   * 常规组会进展 / 新方法探索汇报：**主讲页控制在 5–8 页**（封面 + 1 页立题 + 3–4 页核心证据 + 1 页局限/下一步与请导师拍板的问题），其余质检图、参数图、补充分析统一沉入 **`Backup（备用页）`**，仅在导师追问时切出。
2. **先对齐 3 件事再生成 `.pptx`**（若上下文或课题 `tracks/` 已明确，直接给精炼逐页大纲请用户确认一次即可开工）：
   * **听众与目标**：汇报给谁（如课题组导师 / 同门组会 / 开题评审）？本次核心想推动什么决策？
   * **一句话科学主线**：本套数据回答了大课题里的哪一个具体问题？
   * **素材来源**：核对本地实际图片路径（含高 DPI PNG、GIF、交互式 HTML 现场演示链接）。
3. **结论前置标题（Assertion-Evidence 风格）**：
   * 少用“结果一：聚类分析”这种空洞标签，改为**直接说出该页核心科学结论的短标题**，让听众 3 秒抓住重点。
4. **“屏上极简 + 备注详实”原则**：
   * 幻灯片正文**绝不贴大段论文段落**，每页要点控制在 **3–4 条短句**（单条尽量 ≤ 25 字），高亮关键数字与关键基因/指标；
   * 完整的口播讲解词、逻辑衔接与防导师追问话术，统一写入该页的 **PowerPoint 演讲者备注（Speaker Notes）**。

---

## 二、视觉排版与 `python-pptx` 工程规范

*(依赖按需安装：执行前先确认本机是否已有 `python-pptx` 与 `pillow`，有则直接复用，无则按需 `pip install python-pptx pillow`。若已配置 `office-powerpoint-mcp`，也可联动使用。)*

1. **画布与字体**：
   * 统一 **16:9 宽屏**（`13.333 × 7.5 in`），四周留足呼吸边距（左右 ≥ `0.45 in`，底部留 `0.35 in` 统一细页脚与页码）。
   * **中英混排字体规范**：中文采用 **`Microsoft YaHei`（微软雅黑）**（macOS 可用 `PingFang SC`），英文、数字、编号、基因名与公式符号统一采用 **`Times New Roman`**（与科研论文图表字体无缝统一）。
2. **清爽学术配色（白底高对比，拒绝廉价模板感）**：
   * 主色：深海青/墨蓝（`#0F4C5C` / `#134E4A` / `#1E3A5F`）用于页眉条、主标题与主卡片顶边；
   * 强调色：科研砖红（`#C62828`）或琥珀橙（`#B45309`）仅用于核心数字、关键位点与核心机制高亮；
   * 中性底色：纯白画布（`#FFFFFF`）+ 极浅灰卡片（`#F8FAFC`，边框 `#E2E8F0`）+ 深炭灰正文（`#1F2937`）。
3. **科研图嵌入铁律（严禁拉伸变形与“邮票图”）**：
   * **绝不同时硬指定图片的 `width` 和 `height`** 导致拉伸畸变！一律使用 [ppt_image_utils.py](./scripts/ppt_image_utils.py) 中的 `add_picture_fit()` 按原图宽高比自动等比适配进目标框；
   * 当源图是 2×2 甚至 2×3 的多面板大图、但本页只讲其中 1–2 个子面板时，优先使用 `crop_panel()` 无损裁切目标子面板（输出至系统临时目录再嵌入 `.pptx`），保证投影大屏上坐标轴字号清晰可读；
   * 若存在离线交互 HTML（如交互式图表或 3D 可视化页），在对应幻灯片角落放置清晰的 **“现场交互演示提示标签”** 并在演讲备注注明对应本地文件名。

---

## 三、强制视觉质检闭环（绝不盲交 `.pptx`）

每次通过 `python-pptx` 生成或修改 `.pptx` 后，**必须执行以下视觉复核流程，未肉眼检查前严禁交付**：

1. **逐页渲染为 PNG**（输出至系统临时目录或会话 `scratch/`，不污染交付目录）：
   * **Windows（本机装有 Microsoft PowerPoint）**：
     ```powershell
     powershell -ExecutionPolicy Bypass -File "<agent-hub>/_tools/core/group-meeting-ppt/scripts/render_pptx_slides.ps1" -PptxPath "<目标.pptx>" -OutDir "<临时输出目录>"
     ```
   * **Linux / macOS（若装有 LibreOffice + pdftoppm）**：
     ```bash
     soffice --headless --convert-to pdf "<目标.pptx>" --outdir "<临时目录>" && pdftoppm -png -r 150 "<临时目录>/<同名>.pdf" "<临时目录>/slide"
     ```
2. **逐页图像审查**：查看导出的每一张 `Slide*.PNG`，重点排查：
   * 文字是否溢出卡片/文本框、中英文行距是否拥挤；
   * 图片是否被裁坏、是否与标注/页脚重叠、坐标轴刻度在投影上是否清晰；
   * 封面、目录、主讲页与 Backup 页视觉风格是否统一。
3. **修复重验 & 清理**：发现任何瑕疵立即调整生成脚本重跑并再次查看问题页，直至全部页面干净无误；交付前确保交付目录不留临时渲染图。

---

## 四、跨设备交付路径与仓库体积约束

* **与具体课题联动时**：将最终 `.pptx` 及生成脚本交付至该课题对应的外部工作区目录（如与 `agent-hub` 平级的 `../../../../<topic-workspace>/ppt/` 或用户指定路径），并在对应课题的 `PROGRESS.md` 或 `tracks/*.md` 记录交付路径。
* **独立/跨课题汇报时**：默认交付至与 `agent-hub` 平级的 `../../../../presentations/<日期-汇报主题>/`。
* **严格遵守 [AGENTS.md](../../../AGENTS.md)**：**严禁**将 `.pptx`、高清 `.png` 或临时渲染图放入 `agent-hub` 仓库内。
