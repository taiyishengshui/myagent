# myagent —— OpenAI Agents SDK 实战练习

一个边学边跑的目录：每个文件解决一个具体问题，公共部分抽成两个模块复用。
配置全部走 `.env`，代码里不出现任何密钥。

## 目录结构

```
myagent/
├── ex_1.py            # 最小可跑示例：第三方渠道 + 同步运行
├── ex_2.py            # 只连本地检索服务（票房查询）
├── web_search_server.py  # 统一检索服务：TAVILY → SEARCH → Exa 三级降级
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

# ① 首选检索网关（Tavily 协议）
TAVILY_TOKEN=...
TAVILY_BASE_URL=...          # 写成 .../tavily 或 .../tavily/search 都行，代码会归一化
TAVILY_MCP_URL=...           # 网关自带的 MCP 地址，当前代码未使用

# ② 备选检索网关（同为 Tavily 协议，换个 host 而已）
SEARCH_TOKEN=...
SEARCH_BASE_URL=...
SEARCH_MCP_URL=...

# ③ 第二备选：Exa 官方 REST（协议不同，参数单独拼）
EXA_TOKEN=...                # 有 key 后不再受免费额度限制
EXA_BASE_URL=...             # 可写 .../search 或只到主机，代码会归一化
EXA_MCP_URL=...              # 托管 MCP 地址，当前代码未使用，留作备用

# 另一个渠道（当前脚本未使用，留着备用）
YD_API_KEY=...
YD_BASE_URL=...
YD_MODEL=...
```

三套检索凭证按 **TAVILY → SEARCH → Exa** 的顺序组成降级链，顺序即优先级，
在 `web_search_server.py` 里改 `GATEWAY_CHAIN = ["TAVILY", "SEARCH"]` 即可调换。
某套缺 `BASE_URL` 或 `TOKEN` 时会被跳过、自动走下一级，不算整体失败。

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
python ex_2.py                    # 用 prompt.txt（若存在）或 DEFAULT_PROMPT
python ex_2.py "今天电影票房"      # 直接把问题当参数传入
```

问题取值优先级 **命令行参数 > `prompt.txt` > `DEFAULT_PROMPT`**。Windows 终端里
中文参数常按 cp936 进出，长问题建议写成 `prompt.txt`（UTF-8），不带参数跑。
启动时会先打印 `问题: ...`，一眼能看出有没有乱码；MCP 会话没建立起来时报
`[启动失败]` 并给出解释器路径与自检项，会话建立后出错则报 `[运行中断]`，两者不混。

拉起 `web_search_server.py` 作为子进程（stdio），本文件不持有任何检索配置：

```python
async with MCPServerStdio(name="web-search", params={...}) as web:
    agent = Agent(..., tools=[get_current_time], mcp_servers=[web])
```

三套通道都在服务端，两种模式由 `SEARCH_MODE` 决定（默认 `all`），模型不需要判断：

| 模式 | 行为 | 代价 |
|---|---|---|
| `all`（默认） | 三套**并发**全跑，结果合并去重，被多源同时命中的排前面 | 约 3 份查询成本；最坏延迟 ≈ 40s（比降级的 120s 更短） |
| `fallback` | `TAVILY_*` → `SEARCH_*` → `EXA_*` 逐级降级，只返回第一套可用结果 | 1 份成本，只有一路视角 |

环境变量 `WEB_SEARCH_MODE=fallback` 可临时切换，不用改代码。

合并规则：URL 归一化（去 `www.`、尾斜杠、utm_/from/spm/ref 等跟踪参数）后去重，
组内保留正文最长的一份；排序按「被几个通道同时命中」降序，返回体每条带
`hits`（哪几个通道给出）与 `hit_count`；最后按 10 条 / 14000 字符预算截断。

`all` 模式返回体的 `via` 恒为 `merged`，实际参与的通道看 `channels` 与 `per_channel`；
部分通道挂掉时带 `failed_channels`。`fallback` 模式的 `via` 则是
`tavily` / `search` / `exa` 单值。

分工是**调用约定归工具、输出约束归 agent**：

| 内容 | 写在哪 | 原因 |
|---|---|---|
| preset 怎么选、参数已锁定、`via`/`failed_channels`/`attempts` 含义 | 服务端 `web_search` 的 docstring（即 tool description） | 每次调用模型都能看到，换脚本换模型都不用重抄 |
| 降级链顺序、噪音源过滤、正文截断 | 服务端代码 | 代码强制，不靠模型自觉 |
| 数字要有正文原文、末尾列原样来源 URL、失败如实说明 | `ex_2.py` 的 `INSTRUCTIONS` | 属于「回答怎么写」，工具管不了 |

`ex_2.py` 的指令因此只剩三条**原则性**要求——溯源（数字/金额/比例/日期/名单/加引号原文
都须在 `results.content` 有对应文字）、可查（末尾列原样 URL，不拼接不改写）、
诚实（工具报错或结果不相关就如实说明，最多换一次关键词）。三条都不含领域词，
换成政策解读、行业数据、人物履历等任何提问都成立。另有空输出自动重试一次。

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

只暴露一个工具：

```python
web_search(query: str, preset: str = "general")   # 默认三套并发合并（SEARCH_MODE=all）
#   general     → 通用网页搜索
#   box_office  → 票房/排片专用：锁定猫眼、电影界、艺恩等源，并开 include_raw_content
```

> 上一版还有个独立的 `exa_search` 工具，已删除：模型能绕过别的通道直接走 Exa，
> 与「通道优先级」冲突；Exa 本来就在链路里，删掉不损失任何能力。

服务端固定参数：`topic=general`（物理禁止 news）、`search_depth=basic`、
`include_answer=basic`、`max_results=5`、`chunks_per_source=1`。
另外做六件事：正文截断（general 1200 / box_office 1800 / Exa 800 字符）、
`all` 模式三套并发 + 合并去重（`_url_key()` 归一化 URL、`_merge()` 按命中通道数排序后
按 10 条 / 14000 字符截断）、`fallback` 模式逐级降级（`ENABLE_FALLBACK=False` 可关掉 Exa 那级）、
**噪音源过滤**（`_is_noise()` 按 `oid=` / `.cyou` / facebook / 微博 / 小红书 直接剔除，
返回体带 `dropped_noise` 条数——这类链接模型根本看不到，就不存在「引用」的可能）、
返回体保留 `response_time` 与 `usage.credits` 供计费行解析（多通道时由 `_sum_usage()` 汇总，
积分与美元分开累计）、
失败时返回结构化错误 JSON（`{ok:false, stage, detail, status, attempts}`）而不是直接抛异常
——SDK 会把工具异常吞成一句 `Error executing tool web_search`，且 stdio 子进程的
stderr 不会进日志，只有把原因放进返回值，模型和日志才看得到。

> `BASE_URL` 别手工拼 `/search`：`.env` 里那份通常已经带上，再拼一次会变成
> `/search/search`，网关回 `404 no such endpoint`。`_endpoint()` 已做归一化。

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
| 返回 `{"stage":"all_failed"}` | 三套通道全挂；看 `attempts` 数组，逐条写着是哪一套、什么状态码 |
| 返回里带 `failed_channels` 但 `ok:true` | 前级通道挂了，这份结果来自后面某一级（看 `via`）；`via:"exa"` 时来源不受域名白名单约束，数字要更严格核对 |
| Exa 首次搜索卡住不返回 / 429 | 免费额度用完；在 `.env` 填 `EXA_TOKEN`（服务端会自动带 `x-api-key`） |
| `402 X402_PAYMENT_REQUIRED`（`api.exa.ai`） | 没带 `x-api-key` 或 key 无效；带 key 后实测返回 200 |
| Exa 返回 `{"stage":"http","status":401}` | `EXA_TOKEN` 填错或过期，去 dashboard.exa.ai/api-keys 换一个 |
| Exa 返回体积过大撑爆 context | 忘了 `contents.text.maxCharacters`；服务端截断后 3 条约 4KB |
| `All URLs failed validation` | `urls` 被模型传成了字符串化数组；在工具里强制转成 `list` |
