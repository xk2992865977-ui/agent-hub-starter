# 常用科研 MCP 按需配置指南

> **核心原则：先自检，按需选配，已有程序绝不重复下载！**  
> 本目录提供 3 个经实战验证、最受科研人欢迎的 MCP 配置模板。它们全部是**可选项**——你只装自己真正会用到的即可，不用不配。

---

## 一、推荐科研 MCP 一览

| MCP 名称 | 核心用途 | 本机前置条件（请先跑 `../check_env.ps1` 自检） | 推荐指数 |
| :--- | :--- | :--- | :---: |
| **`illustrator`** | 直接让 AI 读取/编辑/整理 **Adobe Illustrator** 矢量图与论文组图（`ie3jp/illustrator-mcp-server`，含 66 个工具） | 本机已装 **Adobe Illustrator** + **Node.js ≥ 20**（已有请勿重装） | ⭐⭐⭐⭐⭐ |
| **`office-powerpoint-mcp`** | 让 AI 直接创建、读取和精修可编辑 `.pptx` 幻灯片（锁定 `2.0.7` + `mcp<2` 防兼容报错） | 本机已装 Python + **`uv` / `uvx`**（若无 `uv` 执行 `pip install uv` 即可，勿重装 Python） | ⭐⭐⭐⭐ |
| **`r-mcptools`** | 让 AI 直接运行本地 R 代码、画 `ggplot2` 投稿级统计图并返回图片/环境状态 | 本机已装 **R (`Rscript`)** + R 包 `mcptools`、`btw`（平时不用 R 可直接跳过） | ⭐⭐⭐ |

> **补充（若使用 DSH NEXT 客户端）**：桌面自动化（`dsh-windows-mcp`）可直接在 DSH NEXT 插件市场一键开启，无需手动写 JSON。

---

## 二、一键按需配置（Windows 推荐）

1. 若尚未自检环境，可先在上一级目录运行一次性只读自检（跑完会自动清理自检脚本；如已跑过跳过本步直接看第 2 步）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\check_env.ps1
   ```
2. 再运行按需 MCP 配置脚本（会先实时自检三大 MCP 条件并列出选项，**不会覆盖你已有的其他 MCP 或顶层配置**，写入前自动备份 `.bak`）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\mcp\setup_mcp.ps1
   ```
   *(只想预览会生成什么配置而不写入磁盘，可加 `-DryRun` 参数)*

---

## 三、手动配置参考（Antigravity / Claude Code / Codex / DSH NEXT）

### 1. JSON 格式（Antigravity `~/.gemini/config/mcp_config.json` / Claude / Cursor）

按需把你需要的条目合并进 `mcpServers` 中（**不要删除文件中原有的其他服务器**）：

#### Illustrator MCP（Windows 推荐 `cmd /c npx` 防止找不到 `npx.cmd`；macOS/Linux 直接用 `"command": "npx"`）
```json
"illustrator": {
  "command": "cmd",
  "args": ["/c", "npx", "-y", "illustrator-mcp-server@1.14.0"],
  "env": {
    "ILLUSTRATOR_MCP_NO_UPDATE_CHECK": "1"
  }
}
```

#### Office PowerPoint MCP（已锁定稳定版本，规避 SDK 2.x 冲突）
```json
"office-powerpoint-mcp": {
  "command": "uvx",
  "args": ["--with", "mcp<2", "--from", "office-powerpoint-mcp-server==2.0.7", "ppt_mcp_server"],
  "env": {}
}
```

#### R 语言 MCP（仅装了 R 且安装了 `install.packages(c("mcptools", "btw"))` 时添加）
```json
"r-mcptools": {
  "command": "Rscript",
  "args": [
    "-e",
    "mcptools::mcp_server(tools = list(btw::btw_tool_run_r, btw::btw_tool_env_describe_environment, btw::btw_tool_docs_help_page))"
  ],
  "env": {}
}
```

### 2. TOML 格式（Codex `~/.codex/config.toml`）

```toml
[mcp_servers.illustrator]
command = "cmd"
args = ["/c", "npx", "-y", "illustrator-mcp-server@1.14.0"]

[mcp_servers.illustrator.env]
ILLUSTRATOR_MCP_NO_UPDATE_CHECK = "1"

[mcp_servers.office-powerpoint-mcp]
command = "uvx"
args = ["--with", "mcp<2", "--from", "office-powerpoint-mcp-server==2.0.7", "ppt_mcp_server"]
```

---

## 四、Adobe Illustrator MCP 科研作图实战避坑备忘

把以下几条经验直接告诉 AI（或写入你的课题规范），可以少踩很多坑：

1. **含渐变的 SVG 严禁直接 `import_svg_as_editable` 后大范围平移**：在 Illustrator 新版本中可能出现坐标读数正确但导出位置错位。正确做法是直接用 `open_document` 打开 SVG，在原文档整理图层并另存为 `.ai`，再合入组图，位置 100% 正常。
2. **多组科研图（如显微荧光/WB）排版铁律**：
   * 动手前先让 AI 查看当前画布截图与已有模板间距，不要凭空猜坐标；
   * 保留画布上已有的图像和位置，新组放到空白区，避免覆盖旧图；
   * 标题/构建标签栏与图像分层留白，防止长标签压住图片或相邻组；
   * 未明确指示时，不要让 AI 擅自裁剪画布、改变图像亮度和配色。
3. **首次启动提示**：Windows 上使用前先手动打开 Adobe Illustrator 软件；首次运行 `npx -y illustrator-mcp-server` 会拉取约数 MB 的包（之后本地缓存秒启），首次连接如有 Illustrator 权限弹窗点允许即可。
