# hub-sync 架构规范、并发协议、边界安全策略与回归检查清单

> 本文件供维护 `hub-sync` 脚本与单元测试时查阅；日常“接力/存档/检索/接力提问”口令只需读精简入口 [SKILL.md](./SKILL.md)。

## 1. 真实根目录定位与路径隔离

1. 技能目录可能通过符号链接、Windows NTFS Junction 或全局原生插件缓存（`.claude-plugin` / Antigravity plugin）运行，逻辑父目录不一定是真实 `agent-hub`。
2. `discover.py` 按以下优先级定位唯一真实根目录（要求同时含 `AGENTS.md`、`_shared/README.md` 且有 `hub-sync/SKILL.md`、`_template/PROGRESS.md` 或至少一个课题）：
   * ① 脚本 `realpath` 的父目录之父目录（本地/软链/Junction 热路径，零额外 syscall）；
   * ② 脚本逻辑父目录之父目录；
   * ③ 环境变量 `AGENT_HUB_ROOT`；
   * ④ 用户级轻量指针文件 `~/.config/agent-hub/root`（每次运行 `link_skills.ps1` / `link_skills.sh` 自动写入）。
   * 全部失败则以退出码 `2` 输出 UTF-8 JSON 错误并提示设置或重跑 `link_skills`，绝不扫描磁盘或静默返回空列表。
3. 课题目录、总控台、`tracks/` 与所有支线卡均取 `realpath` 去重，跳过 `_` 与 `.` 开头条目（免疫 `.git`、`.claude-plugin` 及原子写入临时文件），拒绝越界链接；断链、越界、重复链接、不可读文件与索引漂移均进入 `warnings` 显式告警。

## 2. 极致响应速度与双端钩子架构（Antigravity + Claude Code）

1. **热路径隔离原则**：`check.py`（写路径校验与并发锁）与 `search.py`（跨课题检索）与 `discover.py` 物理拆分为独立脚本，确保 `hook.py` 每次导入 `discover.py` 时零额外 AST/模块负担（核心发现+渲染保持 `~11 ms`）。
2. **双协议极速钩子（[hook.py](./hook.py)）**：
   * **Antigravity (`PreInvocation`)**：`~/.gemini/config/hooks.json` → `hub-sync-instant`（零引号相对路径 `python -B -S skills/hub-sync/hook.py`）；`invocationNum >= 1` 工具链中间步经字节级预筛 0-import 秒退；触发 `接力` / `接力提问` / `工具` / `用 <别名>` / `检索 <词>` 时以零 `metadata` 纯 `systemMessage` 预注入成品卡片或唯一锁定路径（绕过 `v2.35–v2.38` `ScrubInternalFields` panic；保留 `HUB_SYNC_INSTANT_TERMINATE=1`）。
   * **Claude Code (`UserPromptSubmit` + `PreCompact`)**：自动识别 `prompt` / `hook_event_name` / `session_id` / `transcript_path`，输出标准 `hookSpecificOutput.additionalContext`（`UserPromptSubmit`）或 `{"systemMessage": "...", "continue": true}`（`PreCompact`）；同时提供仓库根目录 `.claude-plugin/plugin.json`（仅常驻 `./hub-sync` 单入口）与 `.claude-plugin/hooks.json`，且 `link_skills` 检测到 `~/.claude/` 时自动无损合并 `~/.claude/settings.json`。
3. **按需工具路由与三层插件槽（`_tools/{core,pro,custom}`）**：
   * 所有跨课题工具技能统一收纳于 `_tools/`（客户端全局默认仅挂载唯一的 `hub-sync`，0 常驻 Token 膨胀）；`discover.py --mode tools` 按分类生成 `1a`/`1b`/`2a` 紧凑代号并支持 `PROGRESS.md` `tools: [...]` 课题置顶推荐。
   * `工具` 展卡点选；`工具 <词> [任务]` 支持 `rank <= 1` 唯一命中一轮直达；自然口语 `用 <词> [任务]` 实行严格 `rank == 0` 唯一精确命中护栏，未命中任何已装工具别名时静默放行，零误触。
3. **轮数自检存档提醒 + 多会话漂移预警**：
   * 每个会话的状态文件隔离存放在会话私有目录（Antigravity：`artifactDirectoryPath/scratch/.hub_sync_state.json`；Claude Code：系统临时目录 `agent-hub-hook-state/`），**严禁向 `agent-hub` 写入任何临时状态或锁文件**。
   * 增量按字节偏移扫描 `transcriptPath`（兼容 Antigravity `PLANNER_RESPONSE.tool_calls` 与 Claude Code `assistant.message.content[].tool_use`）：自动绑定当前会话读写的课题/支线卡，统计实质性编辑/命令操作；一旦**本会话自身**触发 `存档`/`sync`、写入进度卡或运行 `check.py --touch`，计数立即清零。
   * 同时满足「距上次存档 ≥ 默认 **6 轮** 或 ≥ **25 步**」+「有实质操作或已绑定课题」+「冷却期（默认 6 轮）已过」（环境变量 `HUB_SYNC_REMIND=0` 可关闭，`HUB_SYNC_REMIND_TURNS` / `HUB_SYNC_REMIND_STEPS` / `HUB_SYNC_REMIND_COOLDOWN` 可调）时，向主模型注入 1 条不打断主任务的静默自检提示：仅当上下文确有阶段性进展时才在回复末尾附 1 行轻量存档提醒，纯闲聊自动静默忽略。
   * **同支线并发漂移检测**：若磁盘上已绑定进度卡的 `mtime_ns` 晚于本会话上次读/写基线，钩子在 `存档` 回合（及提醒回合）立即注入防覆盖预警，强制重读合并。

## 3. 写路径并发安全与全仓校验（[check.py](./check.py)）

* **同支线多会话顺序 / 同时存档防 Bug 机制**：
  1. **跨平台排他文件锁（`FileLock`）**：锁文件落于系统临时目录 `tempfile.gettempdir()/agent-hub-locks/<hash>.lock`（绝不污染 Git 与网盘同步），通过原子 `O_CREAT | O_EXCL` 抢锁，内置进程存活检查与 30s 僵尸锁自动回收及随机退避重试。
  2. **原子替换写入（`atomic_write_bytes`）**：先写入同目录隐藏临时文件 `.name.pid.rand.tmp`（`discover.py` 自动忽略）并 `fsync`，再 `os.replace` 原子切换（Windows 上对瞬时 `PermissionError` 自动重试），杜绝半截写坏。
  3. **CAS 乐观并发控制（`--rev` + `--touch --expect-rev`）**：默认 `--on-conflict fail` 检测到另一会话抢先提交时立即拦截并返回退出码 **`3`**（附对方刚写入的 `current_rev`、`summary` 与最近日志）；纯追加场景可用 `--on-conflict merge` 在锁内自动合并摘要并保留双边记录。
  4. **6 小时并行会话日志自动保护**：`--touch --done` 检测到同一卡片在 6 小时内刚由另一会话更新时，自动将前序会话记录保留为 `* **并行会话（时间）**：...`，彻底修复同支线顺序存档冲掉前序记录的问题。
* **全仓静态体检（`--check`）**：校验 frontmatter 完整性与 `status`/`updated_at` 合法性、同课题支线 `id` 去重、`PROGRESS.md` ↔ `tracks/` 索引漂移、仓内相对路径断链（忽略外部平级工作区与代码块/占位符）、绝对路径硬编码违规以及 `.sh` 的 UTF-8 BOM / CRLF 污染。

## 4. 跨课题零依赖全文检索（[search.py](./search.py)）

* 100% 纯 Python 内存流式扫描（无 `.sqlite` 常驻缓存、零同步冲突），覆盖 `_shared/`、`PROGRESS.md`、`tracks/`、`tracks/_done/`、`references/` 与 `references/qa_notes/`。
* 支持中英文 NFKC 归一化、引号短语、多词 AND 优先（无全词命中时显式降级部分词命中）、`--regex`、路径/标题/同句共现/共享库加权排序，并输出带 `#L<行号>` 可点击链接与所属章节标题的成品卡片。

## 5. 排序、代号与工作区匹配契约

* **排序规则**：活跃/进行中优先 → 有效更新时间从新到旧（精确到分钟/秒级时间戳，带时区 ISO 统一按 UTC 比较；纯日期且与文件 `mtime` 同日时自动用 `mtime` 补全 `HH:MM`） → 相对路径字典序破平局。
* **紧凑代号规则**：课题按展示顺序编号 `1`、`2`…；单支线代号与课题编号合一（兼容 `1a`/`1.1`）；多支线 `2a`/`2b`/`2c`（兼容 `2.1`/`2.2`）；无 `tracks/` 显示 `单线（无子课题卡）`。
* **工作区匹配**：默认取 `os.getcwd()`，优先匹配活跃支线卡 frontmatter `workspace`，其次回退支线 `id`/文件名/单支线目录名。
* **关键词选择优先级**：`code` 与 `id/alias`（rank 0） > `filename` / `project_exact`（rank 1） > `title` / `project_substring`（rank 2） > `bounded fallback`（rank 3）。

## 6. 回归检查清单

每次调整 `hub-sync` 后必须运行：
```bash
python -B -m unittest discover -s hub-sync -p "test_*.py" -v
python -B hub-sync/check.py --check
```
并核验：
* `discover.py` 全套回归（卡片排版、排序、代号、工作区匹配、越界/断链/重复/索引漂移、QA 模式、`.` 开头隐藏条目跳过、`AGENT_HUB_ROOT` / 指针寻根）。
* `check.py` 全套回归（`--check` 断链/绝对路径/无效 frontmatter/BOM/CRLF 检出；`--rev` + `--touch` 精准时间戳；多线程并发抢写同一支线卡 0 损坏；CAS 冲突拦截退出码 `3` 与 `--on-conflict merge` 无损合并；顺序存档 6 小时内自动保留前序并行会话日志）。
* `search.py` 全套回归（跨课题中英文多词 AND / 降级部分词 / `--regex` / `--scope` / `--project` / 越界链接隔离）。
* `hook.py` 全套回归（`python -B -S` 无 `site` 启动；Antigravity `invocationNum > 0` 秒退；Antigravity & Claude Code 双协议接力/QA/检索；轮数 & 步数阈值提醒、纯闲聊静默、本会话存档自动归零、冷却防刷屏、同支线磁盘漂移预警、Claude Code `PreCompact` 警告与压缩后次轮追提醒）。
