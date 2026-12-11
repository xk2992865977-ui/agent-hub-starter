# Agent Hub 统一工具箱（`_tools/`）

本目录用于存放所有跨课题复用的科研与效率工具技能。因目录名以 `_` 开头，**所有 AI 客户端不会在启动时全量扫描本目录**，从而做到：

1. **零提示词膨胀**：客户端全局仅常驻唯一的 `hub-sync` 路由入口，无论安装 10 个还是 100 个工具，都不占用每轮常规对话的上下文 Token；
2. **零误触发、按需加载**：在任意对话中输入 **`工具`**（或 `tools`）11 ms 展示分类清单并按代号点选，或直接输入 **`工具 <词> <任务>`** / **`用 <词> <任务>`** 一轮直达加载单个目标工具；
3. **三层插槽物理隔离**：升级公开框架时物理保护付费 Pro 技能与个人/实验室私有定制工具。

## 目录分层规范

| 子目录 | 定位 | `update_hub` 同步策略 |
| :--- | :--- | :--- |
| **`_tools/core/`** | 官方开源基础工具包（Apache-2.0：`paper-reading`、`group-meeting-ppt`、`plasmid-cloning`、`sequencing-order` 等） | 随公开仓增量自动升级 |
| **`_tools/pro/`** | 官方进阶商业工具包（闭源独立授权，如湿实验 WB/共聚焦 → Illustrator 矢量拼图、完整组会 PPT 质检、测序峰图 `.ab1` 校验等） | **永久物理保护（绝不覆盖/删除）** |
| **`_tools/custom/`** | 个人或课题组自行开发的私有工具技能 | **永久物理保护（绝不覆盖/删除）** |

## 新增自定义工具规范

在 `_tools/custom/<tool-id>/SKILL.md` 中添加轻量 YAML frontmatter，即可立即被 `工具` 路由自动发现（无需重启或重跑挂载）：

```yaml
---
name: my-tool
title: 我的自定义科研工具
category: bio          # 可选：bio | writing | data | general（或任意自定义分类名）
tier: custom           # 未写时自动按所在目录 core / pro / custom 推断
aliases: [别名1, alias2]
summary: "一句话说明本工具解决什么问题（展示在工具卡片上）"
---
```
