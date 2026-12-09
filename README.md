# myagent —— OpenAI Agents SDK 实战练习

一个边学边跑的目录：每个文件解决一个具体问题，公共部分抽成两个模块复用。
配置全部走 `.env`，代码里不出现任何密钥。

## 目录结构

```
myagent/
├── ex_1.py            # 最小可跑示例：第三方渠道 + 同步运行
├── ex_2.py            # 只连本地检索服务（票房查询）
├── ag8.py             # 直连远程 Tavily MCP 网关（Streamable HTTP）
├── web_search_server.py  # 统一检索服务：主通道 + Exa 备用，代码级自动 fallback
├── get_config.py      # 公共模块：按前缀读整组环境变量
├── trace_log.py       # 公共模块：模型请求 / 工具调用全链路日志
├── .env               # 真实配置（已在 .gitignore，禁止提交）
├── .env.example       # 配置模板
└── log/
    └── agent_YYYY-MM-DD.log   # 按天落盘的日志
```

## 环境

- Python 解释器：`D:\app\miniconda3\envs\ags\python.exe`（下文命令里的 `python`
  都指它，激活环境后可直接写 `python`）
- 关键依赖：`openai-agents`、`mcp`（**2.x**）、`httpx2`、`python-dotenv`

本机 `mcp` 是 2.3.0，`FastMCP` 已改名为 `MCPServer`；网上 v1 教程里的
`from mcp.server.fastmcp import FastMCP` 在这里会直接抛 `ModuleNotFoundError`。

本机也没有顶层 `httpx`，只有 `httpx2`（`openai` 的依赖就是 `httpx2<3,>=2.12.0`）。
需要 HTTP 客户端时用兼容导入：

```python
try:
    import httpx
except ModuleNotFoundError:
    import httpx2 as httpx
```

## 配置

复制 `.env.example` 为 `.env` 后填真实值。当前脚本用到的键：

```ini
# 主模型渠道（三个脚本都用）
OOIOO_API_KEY=...
OOIOO_BASE_URL=...
OOIOO_MODEL=...

# 备用渠道（ex_1.py 里已加载，暂未使用）
LLM_API_KEY=...
LLM_BASE_URL=...
LLM_MODEL=...

# 检索网关（当前用这套；代码里 PRIMARY_ENV_PREFIX = "SEARCH"）
SEARCH_TOKEN=...
SEARCH_BASE_URL=...          # 写成 .../tavily 或 .../tavily/search 都行，代码会归一化
SEARCH_MCP_URL=...

# 备用检索：Exa 官方 REST（ex_2.py 的 exa_search 工具用）
EXA_TOKEN=...                # 有 key 后不再受免费额度限制
EXA_BASE_URL=...             # 可写 .../search 或只到主机，代码会归一化
EXA_MCP_URL=...              # 托管 MCP 地址，当前代码未使用，留作备用

# 另一个渠道（当前脚本未使用，留着备用）
YD_API_KEY=...
YD_BASE_URL=...
YD_MODEL=...
```

`.env` 里还并存一套 `TAVILY_*`，与 `SEARCH_*` 是两个不同网关、两端都能通；
把 `web_search_server.py` 里的 `PRIMARY_ENV_PREFIX` 改成 `"TAVILY"` 即可切过去。

> `.env.example` 里还是旧的 `AGENT_*` 前缀，与实际不一致，以本节为准。

## 公共模块

### get_config.py

按前缀把 `.env` 里所有 `<前缀>_*` 整组读出来，键名保持原样：

```python
from get_config import load_provider

tav = load_provider("TAVILY")
list(tav.values)          # ['TAVILY_BASE_URL', 'TAVILY_MCP_URL', 'TAVILY_TOKEN']
tav["TAVILY_TOKEN"]       # 单个取值
tav.key                   # 自动兜底：API_KEY → TOKEN → KEY → SECRET → ACCESS_TOKEN
print(tav)                # repr 只显示键名，不显示值
```

老写法仍然可用（内部会拼 `{前缀}_API_KEY`）：

```python
qd = load_provider("OOIOO")
qd.api_key, qd.base_url, qd.model
```

`load_provider(prefix, env_path=None)` 的 `env_path` 可传 `.env` 文件或所在目录，
不传则用模块同级的 `.env`。

### trace_log.py

把 SDK 每次模型请求和工具调用的入参/出参打到控制台，同时写 `log/agent_当天日期.log`：

```python
from trace_log import enable_trace_log

enable_trace_log()                 # 默认写到 log/agent_YYYY-MM-DD.log
enable_trace_log(to_file=False)    # 只打控制台
```

输出形如：

```
[2026-12-09 18:06:39] [TRACE 开始] Agent workflow
[2026-12-09 18:06:40] ===== 第1次模型请求 =====
[2026-12-09 18:06:41] ----- 工具调用: web_search -----
[2026-12-09 18:06:44] 计费: credits=1, 耗时=2.61s
[2026-12-09 18:06:45] [TRACE 结束] Agent workflow
```

每条日志首行带时间戳，多行详情归属首行时刻；文件追加写入，同一天多次运行不覆盖。
`计费:` 行只有返回体里带 `response_time` / `usage.credits` 的工具才会出现。

## 各脚本

### ex_1.py —— 最小可跑示例

```bash
python ex_1.py
```

第三方渠道 + 同步运行的最短链路：读配置 → 挂日志 → client → model → Agent →
`Runner.run_sync` → 取 `final_output`。文件内每步都有中文注释，适合当模板改。

### ex_2.py —— 只连一个检索服务

```bash
python ex_2.py
```

拉起 `web_search_server.py` 作为子进程（stdio），本文件不持有任何检索配置：

```python
async with MCPServerStdio(name="web-search", params={...}) as web:
    agent = Agent(..., tools=[get_current_time], mcp_servers=[web])
```

主备两条通道都在服务端，**主通道失败由服务端自动切 Exa**，模型不需要判断：

| 通道 | 工具 | 触发条件 |
|---|---|---|
| 主通道 | `web_search(query, preset)` 内部优先走 SEARCH 网关 | 默认 |
| 备用 | 同上，服务端内部切 Exa REST（`via: "exa"`） | 主通道 `network`/`http`/`bad_json` 失败，或返回 0 条 |
| 显式备用 | `exa_search(query, num_results)` | 想刻意换一路语义检索时 |

搜索参数固定在服务端，模型只能传 `query` 和 `preset`。
指令里保留三条硬约束：数字必须有正文原文出处、禁止引用镜像站与社媒、
末尾必须列原样出现过的来源 URL。另有空输出自动重试一次。

Exa 为什么用 REST 而不是托管 MCP：MCP 返回整页全文无法截断（2 条结果就 137KB），
额度耗尽时不报错而是长时间挂住，也拿不到 `costDollars`。
REST 侧用 `contents.text.maxCharacters=800` 在服务端截断（实测 137KB → 4KB），
返回体带 `costDollars.total`（计费行显示成 `credits=0.007 USD`）、`requestId`，
失败时按 `stage`（config/network/http/bad_json）返回结构化 JSON 而不是抛异常。

### web_search_server.py —— 统一检索服务

```bash
python web_search_server.py                                  # stdio（默认，由 agent 拉起）
$env:WEB_SEARCH_MCP_TRANSPORT="http"; python web_search_server.py  # 常驻 streamable-http
```

常驻模式默认监听 `http://127.0.0.1:8077/mcp`，可用 `WEB_SEARCH_MCP_HOST` /
`WEB_SEARCH_MCP_PORT` 覆盖（旧的 `TAVILY_MCP_*` 名字仍兼容）；
对端换成 `MCPServerStreamableHttp(params={"url": ...})` 接入。

暴露两个工具：

```python
web_search(query: str, preset: str = "general")   # 主通道，失败自动切 Exa
exa_search(query: str, num_results: int = 5)      # 显式走备用通道
#   general     → 通用网页搜索
#   box_office  → 票房/排片专用：锁定猫眼、电影界、艺恩等源，并开 include_raw_content
```

服务端固定参数：`topic=general`（物理禁止 news）、`search_depth=basic`、
`include_answer=basic`、`max_results=5`、`chunks_per_source=1`。
另外做四件事：正文截断（general 1200 / box_office 1800 / Exa 800 字符）、
主通道失败自动切 Exa（`ENABLE_FALLBACK` 可关）、返回体保留 `response_time`
与 `usage.credits` 供计费行解析、失败时返回结构化错误 JSON
（`{ok:false, stage, detail, status}`）而不是直接抛异常
——SDK 会把工具异常吞成一句 `Error executing tool web_search`，且 stdio 子进程的
stderr 不会进日志，只有把原因放进返回值，模型和日志才看得到。

> `BASE_URL` 别手工拼 `/search`：`.env` 里那份通常已经带上，再拼一次会变成
> `/search/search`，网关回 `404 no such endpoint`。`_endpoint()` 已做归一化。

### ag8.py —— 直连远程 MCP 网关

```bash
python ag8.py
```

不走本地服务，直接 `MCPServerStreamableHttp` 连网关，先打印服务端真实工具清单，
再让 agent 自行选工具。`TOOL_ALLOW` 留空表示全量暴露；填名字后会自动包成
`{"allowed_tool_names": [...]}` 收紧权限。

## 硬性约束（都踩过）

| 约束 | 原因 |
|---|---|
| `trace_log` 必须排在 `agents` 之前 import | 它在模块加载时设置脱敏开关，`_debug.py` 把开关读死成常量，晚了无效 |
| MCP 相关全在 `async def main()` 里 | 连接是 `async with`，`Runner.run_sync` 里没法建连 |
| `tool_filter` 静态形式必须是 dict | 传 list 会被判为动态过滤器，`list_tools()` 报 `UserError: run_context and agent are required` |
| stdio 服务不能 print 到 stdout | stdout 是 JSON-RPC 专线，任何多余输出都会破坏协议；日志一律走 stderr |
| `MCPServerStdio` 用 `sys.executable` | 硬编码解释器路径换环境就挂；子进程必须和父进程同一个环境才能找到依赖 |
| `client_session_timeout_seconds` 要放大 | 默认 5 秒，搜索偶发超过 5 秒会误判超时 |

## 日志与排错

```bash
# 看今天跑了什么
grep '^\[20' log/agent_2026-12-09.log | tail -40

# 只看骨架：回合边界 / 模型请求 / 工具调用
grep -E '\[TRACE (开始|结束)\]|第[0-9]+次模型请求|工具调用:' log/agent_2026-12-09.log

# 统计积分消耗
grep '计费:' log/agent_2026-12-09.log

# 找空返回（上游偶发 output: null）
grep '模型返回(output): null' log/agent_2026-12-09.log
```

日志含明文用户输入与工具结果，**只用于本地调试**，不要提交、不要外发。

## 常见报错

| 现象 | 处理 |
|---|---|
| `Session termination failed: 400` | 网关不支持 `DELETE /mcp`，属关闭会话时的无害告警，忽略 |
| `run_context and agent are required for dynamic tool filtering` | `tool_filter` 传了 list，改成 `{"allowed_tool_names": [...]}` |
| `ModuleNotFoundError: mcp.server.fastmcp` | mcp 2.x 已改名，用 `from mcp.server import MCPServer` |
| `An error occurred while running the tool.` / `Error executing tool web_search`（无细节） | SDK 吞掉了原始异常，且 stdio 子进程 stderr 不进日志；改成在工具内部 catch 并**返回**结构化错误 JSON |
| `404 {"message":"no such endpoint"}` | `BASE_URL` 已含 `/search` 却又拼了一次，变成 `/search/search`；交给 `_endpoint()` 归一化 |
| 返回 `{"stage":"both_failed"}` | 主通道和 Exa 都挂了；看里面的 `primary` / `exa` 两个子字段定位是哪边、什么状态码 |
| 返回里带 `primary_error` 但 `ok:true` | 主通道失败，这份结果来自 Exa；来源不受域名白名单约束，数字要更严格核对 |
| Exa 首次搜索卡住不返回 / 429 | 免 key 的免费额度用完；在 `.env` 填 `EXA_TOKEN`（`exa_search` 会自动带 `x-api-key`） |
| `402 X402_PAYMENT_REQUIRED`（`api.exa.ai`） | 没带 `x-api-key` 或 key 无效；带 key 后实测返回 200 |
| Exa 返回 `{"stage":"http","status":401}` | `EXA_TOKEN` 填错或过期，去 dashboard.exa.ai/api-keys 换一个 |
| Exa 返回体积过大撑爆 context | 忘了 `contents.text.maxCharacters`；服务端截断后 3 条约 4KB |
| `All URLs failed validation` | `urls` 被模型传成了字符串化数组；在工具里强制转成 `list` |
