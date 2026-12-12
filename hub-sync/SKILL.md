---
name: hub-sync
description: >-
  agent-hub 全局唯一常驻总控路由：跨会话项目接力、按需工具路由（零提示词膨胀）、并发安全存档、跨课题检索、仓库体检与答疑续接。
  当用户输入“接力”、“续接”、“接入课题”、“resume”、“存档”、“sync”、“工具”、“工具箱”、“tools”、“用 <工具名>”、“接力提问”、“归档提问”、“检索”、“查避坑”或“校验仓”时必须立即激活（发现阶段严禁顺手读取任何课题或工具 SKILL.md）。
  极速通道：收到“接力”执行 `discover.py --format card`，收到“工具”执行 `discover.py --mode tools --format card`（带词加 `--query "<词>"`），未自动锁定时原样直出结果。
---

# Agent Hub 快捷口令总控台（接力 / 工具 / 存档 / 检索 / 校验 / 答疑）

> 详细架构规范、锁与并发协议、边界安全策略与回归测试清单见 [REFERENCE.md](./REFERENCE.md)（仅维护本技能时按需查阅，**日常接力/存档严禁读取**）。

## 口令一：接力 / 续接 / 接入课题 / resume

发现阶段先于任何课题的启动读档。若钩子已返回本轮卡片或锁定结果，直接复用。用户紧接着回复明确代号时，按本对话上一张接力卡的链接定位，跳到第 3 步。代号仅对那张卡有效，不能按历史顺序猜测。若只选了有多条活跃支线的课题，先让用户在该卡内选支线。没有可用卡片或用户重新发出接力口令时，执行第 1 步。

1. **一步发现**：保持调用者的工作目录。禁止为找课题而遍历目录、预读课题档案或探测运行环境。只需运行下列发现脚本，按需由脚本限量读取进度卡。
   * 立即执行只读发现脚本（`-B` 禁止生成 `__pycache__`；macOS/Linux 若无 `python` 请用 `python3`；Windows 若 `python` 命中应用商店占位别名导致空输出退出码 1，请自动改用 `py -3` 或 `uv run --no-project python` 重试；脚本自动识别当前工作区 `cwd` 并高亮匹配项）：
     ```bash
     python -B <skill_dir>/discover.py --format card
     ```
   * 用户带关键词或代号（如 `接力 sim`、`接力 2a`、`接力 1`）时追加 `--query "<词>"`。
   * 若脚本输出错误并返回非零退出码，原样展示错误并停止，不得回退空目录或扫描磁盘（仅 Windows `python` 空输出退出码 1 属商店别名占坑，按上条改用 `py -3` / `uv run --no-project python` 重试即可）。
2. **首屏原样直出（零二次改写）**：
   * **0 课题冷启动**：若脚本提示当前为 0 个课题，原样返回冷启动引导；用户回复 3 项信息后先查 `../_shared/README.md`，再从 `../_template/` 创建首个课题（将 `SKILL.md.tmpl` 改为 `SKILL.md`）并提示重跑 `link_skills`。
   * **未带词且无唯一进行中自动锁定**：将脚本标准输出**一字不改原样返回给用户**（已按最近更新时间从新到旧排序，内含课题中文名、`YYYY-MM-DD HH:MM`、`file:///` 可点击链接、`活跃支线` / `2a` `2b` `2c` 代号、高密度摘要、工作区对应标注与异常提醒），禁止改写排版或额外读文件。
   * **多命中 / 零命中**：将脚本输出原样返回给用户确认消歧，禁止静默默认。
   * **唯一高置信度命中 / 唯一进行中自动锁定**：跳过首屏询问，直接进入第 3 步。已完成支线仅在用户明确点名时进入。
3. **锁定后加载上下文**：
   * 并行读取：根目录 [AGENTS.md](../AGENTS.md)、目标课题 `SKILL.md`、`PROGRESS.md`、目标 `tracks/<track>.md` 及文档挂载的 `../_shared/` 必要档案。
   * 用 3–5 行汇报：课题与支线、上次进度、并发资源占用与建议下一步。不运行代码时不探测服务器/GPU。

## 口令二：存档 / sync（支持同支线多会话顺序 / 并发安全合并）

1. **锁定目标**：确认当前会话对应的课题与支线卡；无法判断时先询问，严禁误写。多轨模式默认**仅更新当前 `tracks/<track>.md`**，严禁并发改写 `PROGRESS.md` 或其他支线；仅新增全局共享参数/脚本、外置配置或支线结项时同步 `PROGRESS.md`；单线模式更新 `PROGRESS.md`。
2. **写前重读 + 防并发覆盖铁律（解决同支线多窗口顺序/同时存档冲突）**：
   * 写入前**必须重新读取最新目标卡片**，并执行 `python -B <skill_dir>/check.py --rev <card> --include-body` 从同一次读取获取完整内容和当前修订指纹 `rev`。
   * 若发现磁盘上的 `updated_at` / `summary` / `最近一次会话记录` 已被另一并行会话更新，**必须合并保留**前序会话的进展、待办与摘要，**严禁依据旧上下文覆盖，也严禁使用 `write_file(Overwrite=True)` 整文件覆写**。
   * 正文与元数据一起提交。正文改动用临时 UTF-8 JSON 文件，内容如 `[{"old":"原文唯一片段","new":"替换内容"}]`。仅允许修改 frontmatter 与最近会话章节之间的正文，不直接编辑进度卡。没有正文改动则省略 `--patch`。
   * 使用本次读档的原始修订指纹，提交前不可只刷新指纹。现有会话 ID 可通过 `--session` 指定。
     ```bash
     python -B <skill_dir>/check.py --touch <card> --expect-rev <rev> --patch <edits.json> --summary "合并摘要" --done "本轮完成" --next "待办"
     ```
   * 退出码 3 时重读、合并双方进展和待办，重新生成补丁再提交。只有纯追加日志可以指定 `--on-conflict merge`，冲突时正文和状态变更均会被拒绝。同机新版本写入者共享系统锁。跨设备先同步和核对差异，避免同时修改同一张卡。
   * 最近会话只展示有限条目。历史以每次提交一份 JSON 存放在课题的 `history/`，按需用 `search.py <词> --scope history` 查找。若返回 `history_pending`，卡片已提交，下一次存档自动恢复历史，勿重复提交。
3. **必更 frontmatter 与路径规范**：确保卡片保留规范 YAML frontmatter（`id` / `status` / `updated_at` / `aliases` / `workspace` / `summary`），遵循 [AGENTS.md](../AGENTS.md) 全相对路径与大文件不入仓红线；新踩的关键报错沉淀至 `references/`。
4. **结项与回读校验**：结项时先改 `status: done`，经用户确认后再决定是否移入 `tracks/_done/` 并同步索引。存档完成后运行 `python -B <skill_dir>/check.py --check --target <card>` 校验 0 错误，并向用户反馈更新路径、是否合并了并行会话进展、是否同步总控台及本轮摘要。

## 口令三：接力提问 / 归档提问

* **接力提问**：跳过课题进度，直接运行 `python -B <skill_dir>/discover.py --mode qa --format card` 仅扫描各课题 `references/qa_notes/README.md`；无索引直接回复“没有答疑索引”，严禁回退普通接力或打开已封箱分册。用 2–3 行汇报已封箱与待续项，等用户点名后再按需读未封箱正文（机制口径以 `../_shared/` 为准）。
* **归档提问 / 记进答疑本**：严禁改写 `PROGRESS.md` 或 `tracks/*.md`；无索引直接报“没有答疑索引”，多索引先选择。写入或新建唯一编号的 `references/qa_notes/<编号>_<主题>.md`（约 100–150 行），同步更新 `README.md` 一行索引并回读反馈路径。

## 口令四：检索 / 查避坑 / 校验仓

* **跨课题全文检索（`检索 <关键词>` / `查避坑 <关键词>`）**：运行 `python -B <skill_dir>/search.py "<关键词>" --format card`（支持 `--project <课题>`、`--scope shared|refs|tracks|done|qa|progress|history`、`--regex`），毫秒级扫描 `_shared/`、`references/`、`tracks/_done/` 与 `qa_notes/`，原样展示带行号链接的命中卡片，按需再读详情。
* **仓库静态体检（`校验仓` / `hub check`）**：运行 `python -B <skill_dir>/check.py --check`，一键检查全仓 frontmatter、索引漂移、`_tools/` 结构、相对路径断链、绝对路径违规与 `.sh` 换行/BOM。

## 口令五：工具 / 工具箱 / tools / 用 <词>（`_tools/` 按需路由，零提示词膨胀）

所有跨课题复用技能收纳于 `../_tools/{core,pro,custom}/`（未调用前 0 上下文占用，彻底杜绝技能变多后的误触发与提示词污染）：

1. **浏览点菜式（`工具` / `tools`）**：
   * 立即执行只读扫描脚本（无钩子客户端必跑；Antigravity / Claude Code 钩子已 11 ms 预注入则直接原样输出）：
     ```bash
     python -B <skill_dir>/discover.py --mode tools --format card
     ```
     *(若当前已处于某课题内，可附加 `--project <课题名>` 自动置顶该课题常用工具。)*
   * **原样直出分类工具卡**（含 `1a`/`2a` 代号、`file:///` 链接与一行摘要），禁止提前读取任何工具的 `SKILL.md`；等用户回复代号（如 `1a` 或 `1a 帮我检查某质粒读码框`）后，再仅 `read_file` 那唯一 1 个目标工具的 `SKILL.md` 并执行。
2. **一轮直达式（`工具 <词> [任务]` / `用 <词> [任务]`）**：
   * 例如 `工具 测序 帮我填 pDemo1 的生工表` 或 `用 泛读 看 00_inbox 的 PDF`：执行 `python -B <skill_dir>/discover.py --mode tools --query "<词>" --format card`。
   * 若唯一高置信度命中，直接 `read_file` 该工具 `SKILL.md` 并在本轮执行附带任务；若命中多个或零命中，原样输出消歧卡片请用户点选代号。
