# Agent Hub · 科研 AI 跨会话「存档点」与按需工具箱

> **Apache-2.0 开源 · 100% 纯本地运行（未发表数据绝不出本机） · 跨 Antigravity / Claude Code / Codex / DSH NEXT**

这是一套专为科研人员与工程开发者打造的**跨会话、跨电脑、跨 AI 客户端**工作流底座与按需科研工具箱。

核心设计只有四句话：
1. **聊完说「存档」，新开窗口说「接力」**。选中课题后即可查看上次进度和下一步计划。
2. **单入口零膨胀，一句「工具」按需打开科研工具箱**——AI 客户端全局**仅常驻 1 个 `hub-sync`**，几十个垂直工具全部收纳在 `_tools/` 中，平时 0 Token 占用、绝不误触发，输入 **`工具`** 展卡点选或 **`用 测序 <任务>`** 一轮直达；
3. **轻档案与重数据物理分离**——`agent-hub/` 只放极轻的 `.md` 进度卡、文献铁律与纯 Python 零依赖脚本，原始论文 PDF / WB·共聚焦原图 / 实验数据全放平级目录；
4. **一切工具按需启用、三层插槽物理隔离**——开源基础工具（`_tools/core/`）、进阶商业工具（`_tools/pro/`）、个人/课题组自定义工具（`_tools/custom/`）统一路由、互不覆盖，一键 `./update_hub` 可回滚升级。

---

## 一、3 分钟快速启用（按顺序执行）

### 第 1 步：放到你的工作根目录
从 GitHub 克隆（或解压压缩包后将文件夹重命名为 `agent-hub`），放到任意一个**简洁无空格**的目录中（如 Windows `D:\MyResearch\agent-hub`、macOS `~/MyResearch/agent-hub`）：
```bash
git clone https://github.com/xk2992865977-ui/agent-hub-starter.git agent-hub
```

### 第 2 步：运行一次性环境与引擎自检（纯只读 · 通过后自动清理）
打开终端进入 `agent-hub` 目录运行：
* **Windows (PowerShell)**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\check_env.ps1
  ```
* **macOS / Linux**：
  ```bash
  chmod +x ./check_env.sh ./link_skills.sh ./update_hub.sh
  ./check_env.sh
  ```
脚本会只读检测你本机**已有的** Python / Conda / Node.js / uv / Git / Adobe Illustrator / PowerPoint / LibreOffice / R、已装 AI 客户端以及 `hub-sync` 接力与工具引擎连通性。**自检全部通过后自动删除一次性自检程序**（异常自动保留，需手动保留加 `-Keep` / `--keep`）。

### 第 3 步：一键挂载唯一总入口与双端极速钩子
* **Windows**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\link_skills.ps1
  ```
* **macOS / Linux**：
  ```bash
  ./link_skills.sh
  ```
它会自动完成 4 件事：
1. 在 `agent-hub` 同级创建空的外部工作目录（`../00_inbox`、`../literature`、`../paper-notes`）；
2. 采用**单入口精简模式**，在所有已装 AI 客户端中仅常驻挂载唯一的 `hub-sync`（并自动清理旧版平铺残留联接，彻底告别多技能提示词膨胀与互相撞车；如需旧版全挂载可加 `-IncludeAll` / `--include-all`）；
3. 为 Antigravity（`hooks.json`）与 Claude Code（`settings.json`）自动安全注册**极速预注入 + 工具路由 + 轮数自检存档提醒钩子**（`接力` / `工具` / `用 <别名>` / `检索` 单轮极速响应，Claude Code 另享 `PreCompact` 压缩前防遗忘）；
4. 写入 `~/.config/agent-hub/root` 指针支持全局原生插件寻根（根目录内置 `.claude-plugin/plugin.json`）。

### 第 4 步（按需可选）：配置常用科研 MCP（Illustrator / PowerPoint / R）
如需让 AI 联动 **Adobe Illustrator / PowerPoint / R**：查看 [mcp/README.md](./mcp/README.md)，Windows 可直接运行按需勾选配置脚本：
```powershell
powershell -ExecutionPolicy Bypass -File .\mcp\setup_mcp.ps1
```
*(日常不用这些软件可直接跳过！)*

### 第 5 步：打开 AI 客户端，直接输入 `接力` 或 `工具`！
* 输入 **`接力`**。首次使用时按提示建立课题。已有多个项目时，先展示选择卡，选定后再读目标项目的详细档案。只有一个明确目标时会直接接手。完成一个阶段后说 `存档`。
* **代号只对应当前卡片。** 项目更新或新增后，下一张卡的编号可能变化。直接回复当前卡上的代号即可。跨会话直达可使用稳定的支线别名，例如在支线卡填入 `aliases: [report]`，之后输入 `接力 report`。
* **工作区无需单独配置接力入口。** 如果旧工作区的 `AGENTS.md` 要求每次会话先读全部项目资料，请把读档条件改为「选定目标或直接交办项目任务后」。升级脚本会保留个人工作区的规则。接力脚本的扫描耗时不包含客户端启动、网络和模型回复时间。
* 输入 **`工具`**：展示分类科研工具卡（含 `1a`/`1b`/`2a` 代号），回复代号即可按需启用；熟手可直接敲 **`工具 测序 <任务>`** 或 **`用 测序 <任务>`** 一轮直达！

---

## 二、核心口令与 `_tools/core/` 开源技能一览

### 1. 总控快捷口令（由唯一常驻的 `hub-sync` 统一路由）

| 口令 | 作用与机制 |
| :--- | :--- |
| **`接力`** / **`接力 <代号或词>`** | 按需读取课题和支线的进度摘要，直出带 `file:///` 链接与 `1`/`2a`/`2b` 代号的卡片；唯一命中时直接锁定上下文 |
| **`存档`** / **`sync`** | 并发安全写路径（跨进程 OS 排他锁 + 原子替换 + CAS 冲突拦截退出码 `3` + 6 小时同支线并行会话日志保留），冲突时重读合并 |
| **`工具`** / **`工具 <词> [任务]`** / **`用 <别名> [任务]`** | 按需打开 `_tools/{core,pro,custom}/` 科研工具箱（平时 0 上下文占用）；支持课题 `tools: [...]` 常用置顶与自然口语严格防误触护栏 |
| **`检索 <关键词>`** / **`查避坑 <关键词>`** | 零 SQLite 纯内存全文流式检索 `_shared/`、课题进度、`references/`、`_tools/` 避坑手册与答疑本，返回带 `#L` 行号的精准卡片 |
| **`校验仓`** / **`hub check`** | 全仓静态体检：frontmatter、索引漂移、`_tools/` 重复 id、相对路径断链、绝对路径违规与 `.sh` BOM/CRLF |
| **`接力提问`** / **`归档提问`** | 独立答疑本索引续接，不打开已封箱分册、不干扰课题进度 |

### 2. 内置开源工具箱（`_tools/core/` · Apache-2.0）

| 分类 | 工具目录 | 快捷别名 | 核心能力 |
| :--- | :--- | :--- | :--- |
| 🔬 分子与湿实验 | [`plasmid-cloning`](./_tools/core/plasmid-cloning/SKILL.md) | `载体` / `克隆` / `读码框` / `dna` | **纯 Python 零依赖**：原生读写 SnapGene `.dna` / GenBank `.gb` / 出版级矢量 `.svg`；70+ 限制酶与甲基化预警；同源重组（Gibson/ClonExpress/LIC）/ 酶切连接 / 反向 PCR 域缺失 / 菌落 PCR 条带预测；多片段精确模拟克隆与融合读码框 / 启动子 / CRISPR scaffold 暗坑体检 |
| 🔬 分子与湿实验 | [`sequencing-order`](./_tools/core/sequencing-order/SKILL.md) | `测序` / `送测` / `生工` / `sanger` / `擎科` / `金唯智` | **纯 Python 零依赖**：内置**生工一代 Sanger（含 200+ 免费通用引物表）+ 三代 KBSeq 双官方空白模板**，并支持**任意第三方测序公司空白 `.xlsx` 模板即插即用**（自动识别表头/列映射/跨表下拉枚举）；支持自选测序方式（三代全质粒全长免引物 / 三代插入片段 / 一代 Sanger 单向·双向·长片段自动 Primer Walking 步移），字节级无损填表并回读校验 |
| 📄 文献与汇报 | [`paper-reading`](./_tools/core/paper-reading/SKILL.md) | `论文` / `泛读` / `精读` | 科研文献三档阅读流：对话速览（默认）/ 学术型单文件泛读 HTML + 自动 PDF 原图裁切嵌入 / 逐句对照精读 Markdown |
| 📄 文献与汇报 | [`group-meeting-ppt`](./_tools/core/group-meeting-ppt/SKILL.md) | `ppt` / `组会` / `汇报` | Assertion-Evidence 学术叙事框架 + `python-pptx` 无变形嵌图库 + Windows PowerPoint / LibreOffice 逐页渲染视觉质检闭环 |

---

## 三、开源版（Core）与进阶生态（Pro 预告 / 课题组定制）

Agent Hub 坚持 **Open-Core 透明路线**：**跨会话存档底座、统一工具路由与日常高频核心技能永久开源免费**，确保任何个人科研工作者都能 0 门槛用起来；同时在 `_tools/pro/` 与 `_tools/custom/` 预留物理隔离插槽，面向追求深度自动化与团队沉淀的用户提供可选的进阶生态：

| 能力模块 | 开源免费版 (`agent-hub-starter` · Apache-2.0) | 进阶商业生态 (`Agent Hub Pro` / `Lab Edition` · 筹备中) |
| :--- | :---: | :---: |
| **跨会话「存档点」底座**（按需接力 / 并发锁存档 / 检索 / 体检 / 5 端兼容） | ✅ 永久免费开源 | ✅ 完全共享同一底座 |
| **`_tools/` 单入口按需路由与自定义工具槽** | ✅ 永久免费开源 | ✅ 直接放入 `_tools/pro/` 无缝混排 |
| **文献三档流 / 分子克隆 `.dna` 与读码框体检 / 通用测序填表（生工双模板 + 任意公司模板自适应）/ PPT 基础框架** | ✅ 永久免费开源 | ✅ 持续受益 |
| **湿实验出图一条龙**（WB 自动定标定量 & 共聚焦 `.lif`/`.czi` 无拉伸拆通道 → Adobe Illustrator 三图层可编辑 `.ai`） | — | 🔒 进阶 Pro 技能包（内测筹备中） |
| **组会汇报完整实战流 & CNS 风格统计自动出图**（`.ai`/`.svg` 矢量直出、显著性自动标注、进阶模板） | 基础框架 | 🔒 进阶 Pro 技能包（内测筹备中） |
| **`.ab1` 测序峰图批量比对、杂峰/移码自动纠错与突变位点可视化报告** | 测序送样填表（任意公司模板） | 🔒 进阶 Pro 技能包（内测筹备中） |
| **1v1 环境与 MCP 远程部署 / 课题组私有知识库与实验室 SOP 定制** | 自助文档 | 🤝 可选付费技术服务 / 实验室年度授权 |

### 💬 交流社群、Pro 内测候补与课题组合作

* **问题反馈 / 新工具许愿 / 开源共建**：欢迎直接提交 [GitHub Issues](https://github.com/xk2992865977-ui/agent-hub-starter/issues) 或参与仓库 Discussions（所有高频呼声都会优先排期！）。
* **部署排错交流群 / `Agent Hub Pro` 湿实验出图内测候补 / 课题组私有部署与定制合作**：
  * 欢迎在 [GitHub Issues](https://github.com/xk2992865977-ui/agent-hub-starter/issues) 留言标注 `[Pro 候补]` 或 `[课题组定制]`，或通过演示视频置顶评论 / 主页简介中的交流方式联系作者。

---

## 四、一键可回滚升级框架（永久保护个人课题与 Pro/Custom 工具）

当上游发布更快的引擎、漏洞修复或新的 `_tools/core/` 开源工具时，只需在 `agent-hub` 目录下运行一行命令：
* **Windows (PowerShell)**：
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\update_hub.ps1
  ```
* **macOS / Linux**：
  ```bash
  ./update_hub.sh
  ```
*(先预览变更可加 `-DryRun` / `--dry-run`。)*

* **网络代理与自动降级**：脚本默认自动识别 Windows / macOS 系统代理及代理环境变量（`HTTPS_PROXY` / `ALL_PROXY` / `HTTP_PROXY`），若 `git clone` 失败或超时会自动降级为 HTTPS 压缩包下载；也可显式指定代理与超时：
  * Windows：`powershell -ExecutionPolicy Bypass -File .\update_hub.ps1 -Proxy http://127.0.0.1:7890 -TimeoutSec 45`
  * macOS / Linux：`./update_hub.sh --proxy http://127.0.0.1:7890 --timeout 45`
* **离线压缩包升级**：可直接传入下载好的 `.zip` 压缩包或解压目录：
  * Windows：`powershell -ExecutionPolicy Bypass -File .\update_hub.ps1 -LocalSource "C:\path\to\agent-hub-starter.zip"`
  * macOS / Linux：`./update_hub.sh --local-source /path/to/agent-hub-starter.zip`

**四项升级保护**：
1. 仅增量同步上游公共框架与 `_tools/core/` 开源工具，同步后自动重跑 `link_skills` 刷新挂载与钩子；
2. **绝不覆盖**你的任何个人课题目录（含同名含 `PROGRESS.md` 自动防撞跳过）；
3. **永久物理保护**你的 `_shared/` 文献标准库、`_tools/pro/` 已购进阶工具与 `_tools/custom/` 个人/实验室定制工具；
4. **绝不复活**已自动删除的一次性 `check_env.*`。

---

## 五、开源协议与声明（License）

* 本仓库（`agent-hub-starter`）所有公开源码、脚本与模板文档均基于 **[Apache License 2.0](./LICENSE)** 开源（详见 [NOTICE](./NOTICE)），个人科研、高校课题组与企业团队均可放心免费使用与二次开发。
* 依据 Apache-2.0 第 6 条及 [NOTICE](./NOTICE) 说明：本协议不授予将“Agent Hub”或“Agent Hub Pro”品牌名用于冒充官方发布或包装第三方商业课程/闭源分发包的商标权限；未纳入本公开仓的闭源进阶工作流（`Agent Hub Pro` / `Lab Edition`）受其独立商业授权协议约束。

## 存档和升级恢复

运行 `check.py --rev CARD --include-body` 同时读卡和取指纹。命令行存档必须提供 `--expect-rev`，修改正文时另加 `--patch` 一次提交正文与日志，详见 [写入协议](./hub-sync/REFERENCE.md)。每份历史以 JSON 保存在课题的 `history/`。输入 `检索` 可搜索历史，命令行可用 `--scope history` 限定范围。同机锁只覆盖使用新版脚本的写入者，跨电脑操作前请完成同步。

升级前暂停写入。新版升级器要求来源提供 `hub-release.json`，从可信发布包校验文件哈希，运行框架测试，然后备份到 `.hub-backups/`。升级失败自动恢复，异常断电后再次执行升级可恢复未完成事务。Windows 使用 `./update_hub.ps1 -Rollback`，macOS/Linux 使用 `./update_hub.sh --rollback` 撤回最近一次升级。备份后若受影响文件又被修改，会中止以保留人工编辑。客户端重新挂载发生在框架提交之后，外部设置不在回滚范围内。首次从旧版迁移请先自行备份。
