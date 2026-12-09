# -*- coding: utf-8 -*-
"""web_search_server.py —— 统一检索服务（三套通道：TAVILY → SEARCH → EXA），对外是 MCP。

为什么要有这一层
    直接连远程网关时，搜索参数（禁 topic=news、必开 include_answer、域名白名单、
    max_results）只能写在 instructions 里让模型「自觉遵守」——那是提示，不是约束，
    模型仍有乱填的空间（曾经它自己加了 topic:"news"，搜回一堆镜像软文）。
    把参数写进服务端代码后，模型根本没有填错的入口，只能传 query。

为什么备用检索也放在服务端
    放客户端（本地 function_tool）有两个毛病：配置分散在两个文件；主备切换靠
    instructions 让模型判断，模型可能跳过前级、也可能失败后不切。
    放到服务端后，web_search 内部就能自己兜底——代码级 fallback，模型零决策。

    ┌────────────┐  stdio/HTTP  ┌───────────────────┐  HTTPS  ┌──────────────────┐
    │  agent 脚本 │ ───────────► │ web_search_server │ ───────► │ ①TAVILY 网关 首选 │
    │            │   JSON-RPC   │  web_search       │ ───────► │ ②SEARCH 网关 备选 │
    │            │              │  逐级降级 ────────┼──HTTPS─► │ ③Exa 第二备选     │
    └────────────┘              └───────────────────┘         └──────────────────┘

两种跑法（同一份代码，靠环境变量切换）
    1) stdio（默认）：由 agent 拉起子进程，随脚本生灭，不用常驻、不用管端口。
           python web_search_server.py
    2) 常驻 HTTP 服务：手动起一次，多个脚本/多台机器共用。
           PowerShell:  $env:WEB_SEARCH_MCP_TRANSPORT="http"; python web_search_server.py
           cmd:         set WEB_SEARCH_MCP_TRANSPORT=http && python web_search_server.py
           → 端点 http://127.0.0.1:8077/mcp
           对端用 MCPServerStreamableHttp(params={"url": ".../mcp"}) 接入。

⚠️ 环境注意（本机 ags 环境实测）
    - mcp 是 2.3.0：FastMCP 已改名为 MCPServer，网上 v1 教程的
      `from mcp.server.fastmcp import FastMCP` 在这里会直接 ModuleNotFoundError。
    - HTTP 客户端是 httpx2（openai 依赖 httpx2>=2.12），没有顶层 httpx 模块，
      所以下面做了 try/except 兼容导入。

⚠️ stdio 模式下 stdout 是 JSON-RPC 专线
    任何 print 到 stdout 都会破坏协议、导致客户端解析失败。
    所以本文件所有日志一律写 stderr，见 _log()。

🔒 安全
    token 走 load_provider(前缀)，不硬编码、不打印值。
    链路：① TAVILY_* ② SEARCH_*（同协议，换网关）③ EXA_*（另一种协议）。
    某套缺 BASE_URL 或 TOKEN 时自动跳过、继续下一级，不算整体失败。

⚠️ BASE_URL 的写法
    .env 里可能写成 https://host/tavily/search（已含 /search），也可能写成
    https://host/tavily（不含）。_endpoint() 会归一化，两种都能用——别再手工拼
    /search，否则会得到 /search/search 和 404 no such endpoint。
"""
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

try:                                    # 标准环境
    import httpx
except ModuleNotFoundError:             # 本机 ags 环境：只有 httpx2
    import httpx2 as httpx

from mcp.server import MCPServer

from get_config import load_provider

HERE = Path(__file__).parent

# ── 通道链：顺序即优先级 ───────────────────────────────────────────────────
# 前两套是同一套 Tavily 网关协议（只换 host 和 token），第三套 Exa 协议不同，
# 所以拆成两个常量：循环走 GATEWAY_CHAIN，最后再单独试 Exa。
GATEWAY_CHAIN = ["TAVILY", "SEARCH"]   # ① 首选 ② 备选；调换顺序即可换优先级
EXA_ENV_PREFIX = "EXA"                 # ③ 第二备选

# 票房/排片类查询的权威源
BOX_OFFICE_DOMAINS = [
    "maoyan.com",
    "piaofang.maoyan.com",
    "dianyingjie.com.cn",
    "endata.com.cn",
    "58921.com",
]

# 预设：把「哪类问题该配什么参数」写死，模型只能选名字，不能改参数
#   box_office 额外开 include_raw_content="markdown"：猫眼首页的票房数字常被
#   JS 渲染剥掉（正文只剩「万」「亿」），原始 markdown 里才有完整数字。
PRESETS = {
    "general": {},
    "box_office": {
        "include_domains": BOX_OFFICE_DOMAINS,
        "include_raw_content": "markdown",
    },
}

# 固定参数：所有请求一律带上，模型无权修改
FIXED_PARAMS = {
    "topic": "general",          # 显式 general，物理禁止 news（新闻源多是软文/镜像站）
    "search_depth": "basic",     # advanced 贵一倍且对榜单类无增益
    "include_answer": "basic",   # 让网关先给一段提炼答案
    "max_results": 5,
    "chunks_per_source": 1,
}

MAX_CONTENT_CHARS = 1200         # general：单条摘要截断，防撑爆 context
RAW_CONTENT_CHARS = 1800         # box_office：原始 markdown 多留一点，数字常在页面中段
HTTP_TIMEOUT = 40.0              # 网关 search 常 2~8s，留足余量

# ── 噪音源过滤（代码级，不靠 instructions 提醒）────────────────────────────
# 只按用户明确的清单来（oid= / cyou / 镜像域名 / facebook、微博、小红书），不擅自扩大：
# 多加一类就可能误删可用来源，而且多一条规则也意味着多一处误伤。
NOISE_HOSTS = (
    "facebook.com", "weibo.com", "weibo.cn", "xiaohongshu.com", "xhslink.com",
)
NOISE_HOST_SUFFIXES = (".cyou",)   # 常见镜像站后缀
NOISE_URL_MARKERS = ("oid=",)


def _is_noise(url: str) -> bool:
    """判断这条结果该不该丢。只看 URL，不看标题/正文。"""
    u = (url or "").strip().lower()
    if not u:
        return True
    if any(marker in u for marker in NOISE_URL_MARKERS):
        return True
    host = urlparse(u).hostname or ""
    if not host:
        return True
    if any(host == h or host.endswith("." + h) for h in NOISE_HOSTS):
        return True
    return any(host.endswith(suffix) for suffix in NOISE_HOST_SUFFIXES)


# ── ③ Exa 第二备选 ─────────────────────────────────────────────────────────
# 正文必须在服务端截断：不截时 2 条结果就有 137600 字节（整页全文），必爆 context；
# maxCharacters=800 实测 3 条结果约 4KB。下面还会再截一次兜底。
EXA_MAX_CHARS = 800
EXA_NUM_RESULTS = 5
EXA_TIMEOUT = 40.0

# 前级全部不可用时是否继续往下一级降级。只想走单一通道就改成 False。
ENABLE_FALLBACK = True

_server = MCPServer(
    name="web-search",
    instructions=(
        "统一联网检索服务。搜索参数已锁定，只需传 query 与 preset；"
        "通道顺序、返回字段（via / failed_channels / attempts）、噪音过滤规则"
        "都写在 web_search 的工具描述里。"
    ),
)


def _log(msg: str) -> None:
    """日志一律走 stderr —— stdio 模式下 stdout 是 JSON-RPC 专线，不能污染。"""
    print(f"[web-search-server] {msg}", file=sys.stderr, flush=True)


def _clip(text: str, limit: int) -> str:
    s = (text or "").strip()
    return s if len(s) <= limit else s[:limit] + "…[truncated]"


def _fail(stage: str, detail, **extra) -> dict:
    """失败原因结构化，不 raise。

    原因：SDK 会把工具异常统一吞成「Error executing tool web_search」，
    而 MCPServerStdio 又不转发子进程 stderr，结果日志、模型、人三方都看不到
    真实原因（404 那次就这样被藏了三次）。所以失败也当正常返回值传出去。
    """
    payload = {"ok": False, "stage": stage, "detail": str(detail)[:500], **extra}
    _log(f"ERROR {json.dumps(payload, ensure_ascii=False)}")
    return payload


def _endpoint(prefix: str, path: str = "/search") -> str:
    """把 <PREFIX>_BASE_URL 归一化成完整端点。

        https://host/api/tavily          → 补 /search
        https://host/api/tavily/search   → 原样使用
    （踩过：直接 f"{base}/search" 会拼成 /search/search，网关回 404 no such endpoint）
    """
    base = (load_provider(prefix).get(f"{prefix}_BASE_URL") or "").strip().rstrip("/")
    if not base:
        raise RuntimeError(f"缺 {prefix}_BASE_URL（当前 .env: {HERE / '.env'}）")
    return base if base.endswith(path) else base + path


# ── ①② Tavily 协议网关（TAVILY / SEARCH 同协议，只换 host 与 token）──────
async def _gateway(prefix: str, query: str, preset: str) -> dict:
    """调某一套网关。返回 {ok:True, via:<前缀小写>, ...} 或 {ok:False, stage, detail, ...}。"""
    if preset not in PRESETS:
        return _fail("preset", f"未知 preset: {preset!r}，可选 {list(PRESETS)}")

    try:
        cfg = load_provider(prefix)
        token = cfg.get(f"{prefix}_TOKEN") or cfg.key
        endpoint = _endpoint(prefix)
        if not token:
            raise RuntimeError(f"缺 {prefix}_TOKEN")
    except Exception as e:
        return _fail("config", e, channel=prefix.lower())

    payload = {"query": query, **FIXED_PARAMS, **PRESETS[preset]}
    _log(f"{prefix.lower()} preset={preset} endpoint={endpoint} query={query!r}")

    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            resp = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
    except Exception as e:                                  # 网络层：超时 / DNS / TLS
        return _fail("network", f"{type(e).__name__}: {e}", endpoint=endpoint,
                     channel=prefix.lower())

    if resp.status_code >= 400:                             # HTTP 层：401 / 404 / 429 / 5xx
        return _fail("http", resp.text, status=resp.status_code,
                     endpoint=endpoint, channel=prefix.lower())

    try:
        data = resp.json()
    except ValueError:
        return _fail("bad_json", resp.text, status=resp.status_code,
                     endpoint=endpoint, channel=prefix.lower())

    results = []
    dropped = 0
    for item in (data.get("results") or [])[: FIXED_PARAMS["max_results"]]:
        if _is_noise(item.get("url")):          # 噪音源在服务端直接删，模型看不到就不会引
            dropped += 1
            continue
        results.append({
            "title": item.get("title"),
            "url": item.get("url"),
            # box_office 走 raw_content（完整 markdown，带数字），general 走摘要
            "content": _clip(
                (item.get("raw_content") or item.get("content") or "")
                if preset == "box_office"
                else (item.get("content") or ""),
                RAW_CONTENT_CHARS if preset == "box_office" else MAX_CONTENT_CHARS,
            ),
        })

    usage = data.get("usage") or {}
    _log(f"{prefix.lower()} ok results={len(results)} dropped_noise={dropped} "
         f"credits={usage.get('credits')} rt={data.get('response_time')}s")

    return {
        "ok": True,
        "via": prefix.lower(),
        "query": data.get("query", query),
        "answer": data.get("answer"),
        "results": results,
        "dropped_noise": dropped,
        "response_time": data.get("response_time"),
        # 保留网关原始的 usage 结构（trace_log 的计费行按 usage.credits 取值）
        "usage": {"credits": usage.get("credits")},
    }


# ── ③ 第二备选：Exa（协议不同，参数单独拼）────────────────────────────────
async def _exa(query: str, num_results: int = EXA_NUM_RESULTS) -> dict:
    """调 Exa 官方 REST。返回 {ok:True, ...} 或 {ok:False, stage, detail, ...}。"""
    try:
        cfg = load_provider(EXA_ENV_PREFIX)
        token = cfg.get(f"{EXA_ENV_PREFIX}_TOKEN") or cfg.key
        endpoint = _endpoint(EXA_ENV_PREFIX)
        if not token:
            raise RuntimeError(f"缺 {EXA_ENV_PREFIX}_TOKEN")
    except Exception as e:
        return _fail("config", e, channel="exa")

    n = max(1, min(int(num_results or EXA_NUM_RESULTS), 10))
    payload = {
        "query": query,
        "type": "auto",
        "numResults": n,
        # 关键：让 Exa 服务端就截断，别把整页全文传回来
        "contents": {"text": {"maxCharacters": EXA_MAX_CHARS}},
    }
    _log(f"exa endpoint={endpoint} num={n} query={query!r}")

    try:
        async with httpx.AsyncClient(timeout=EXA_TIMEOUT) as client:
            resp = await client.post(
                endpoint,
                headers={"x-api-key": token, "Content-Type": "application/json"},
                json=payload,
            )
    except Exception as e:
        return _fail("network", f"{type(e).__name__}: {e}", endpoint=endpoint, channel="exa")

    if resp.status_code >= 400:
        return _fail("http", resp.text, status=resp.status_code,
                     endpoint=endpoint, channel="exa")

    try:
        data = resp.json()
    except ValueError:
        return _fail("bad_json", resp.text, status=resp.status_code,
                     endpoint=endpoint, channel="exa")

    results = []
    dropped = 0
    for item in (data.get("results") or [])[:n]:
        if _is_noise(item.get("url")):
            dropped += 1
            continue
        text = item.get("text") or ""
        if len(text) > EXA_MAX_CHARS:            # 二次兜底，防服务端不守 maxCharacters
            text = text[:EXA_MAX_CHARS] + "…[truncated]"
        results.append({
            "title": item.get("title"),
            "url": item.get("url"),
            "published": item.get("publishedDate"),
            "content": text,
        })

    cost = data.get("costDollars")
    total = cost.get("total") if isinstance(cost, dict) else None
    _log(f"exa ok results={len(results)} dropped_noise={dropped} cost={total} USD")

    out = {
        "ok": True,
        "via": "exa",
        "query": query,
        "results": results,
        "dropped_noise": dropped,
        "request_id": data.get("requestId"),
        "cost_usd": total,
        # Exa 按美元计费，不是积分；带单位塞进 credits，日志里才不会误读成积分
        "usage": {"credits": f"{total} USD"} if total is not None else None,
        "note": "Exa 结果未经域名白名单过滤，数字必须回正文核对后才能采信。",
    }
    if not results:
        out["note"] = "Exa 未返回任何结果，换更具体的说法再试一次。"
    return out


# ── 对外工具 ──────────────────────────────────────────────────────────────
@_server.tool()
async def web_search(query: str, preset: str = "general") -> str:
    """联网搜索网页并返回正文摘要。搜索参数已由服务端固定，只能传 query 与 preset。

    三套通道由服务端按 TAVILY → SEARCH → Exa 逐级降级，某一级失败或返回 0 条会自动
    走下一级。调用方不需要自己切换通道，也不需要指定 topic / 域名 / 条数。

    Args:
        query: 要查的内容，写清主体 + 时间，例如「今日电影票房 排行榜」。
        preset: 搜索范围，只有两个合法值：
            - "general"（默认）：通用网页搜索。
            - "box_office"：电影票房 / 排片 / 累计票房 / 票房榜专用。服务端已锁定
              猫眼、电影界、艺恩、58921 等权威源并开启原始正文，问这类问题必须用它。

    Returns:
        JSON 字符串，字段含义：
        - ok / stage / detail：成功为 true；失败为 false，stage 取
          config / network / http / bad_json / empty / all_failed / preset 之一，
          detail 是原始错误文本（有状态码时另带 status 与 endpoint）。
        - via：命中的通道——tavily（首选）/ search（备选）/ exa（第二备选）。
          只要不是 tavily，就说明前级不可用，原因见 failed_channels。
        - failed_channels：仅在前级失败过时出现，逐条 {channel, stage, detail, status}。
        - attempts：仅 stage=all_failed 时出现，三套通道各自的失败原因。
        - results：已剔除噪音源（oid= / .cyou 镜像 / facebook / 微博 / 小红书）后的
          [{title, url, content}]，content 为截断后的正文摘要。exa 通道另带 published。
        - dropped_noise：被剔除的噪音条数。
        - answer：网关提炼的结论，**不是数据源**；其中的金额、数字必须回 results.content 核对。
        - usage.credits：网关积分；Exa 通道为 "x USD" 形式的美元金额。

    调用方需自行遵守（工具无法代为保证）：
        数字必须能在 results.content 里找到原文；回答末尾列 results 中原样出现过的 url，
        不得自行拼接或改写域名；查不到就如实说没查到，禁止用记忆或推算补齐。
    """
    # 参数错不是通道故障，直接返回，别浪费后面几级的调用
    if preset not in PRESETS:
        return json.dumps(_fail("preset", f"未知 preset: {preset!r}，可选 {list(PRESETS)}"),
                          ensure_ascii=False, indent=1)

    failures = []

    # ①② Tavily 协议网关：前一级不可用才走下一级
    for prefix in GATEWAY_CHAIN:
        got = await _gateway(prefix, query, preset)
        if got.get("ok") and got.get("results"):
            if failures:                     # 前级挂过，把原因一并带出去
                got["failed_channels"] = failures
            return json.dumps(got, ensure_ascii=False, indent=1)

        if got.get("ok"):                    # 通着但 0 条结果，也算这一级没解决
            reason = {"channel": prefix.lower(), "stage": "empty",
                      "detail": "该通道返回 0 条结果"}
        else:
            reason = {"channel": prefix.lower(),
                      **{k: got.get(k) for k in ("stage", "detail", "status") if got.get(k)}}
        failures.append(reason)
        _log(f"{prefix.lower()} unusable ({reason.get('stage')}) → 降级")

    # ③ Exa：只有允许降级时才试
    if ENABLE_FALLBACK:
        alt = await _exa(query, EXA_NUM_RESULTS)
        if alt.get("ok"):
            if failures:
                alt["failed_channels"] = failures
            return json.dumps(alt, ensure_ascii=False, indent=1)
        failures.append({"channel": "exa",
                         **{k: alt.get(k) for k in ("stage", "detail", "status") if alt.get(k)}})

    # 全都不可用：每一级的失败原因一起返回，别让模型瞎猜
    return json.dumps(
        _fail("all_failed",
              "三套检索通道均不可用" if ENABLE_FALLBACK else "前两级检索通道均不可用",
              attempts=failures),
        ensure_ascii=False, indent=1)


def main() -> None:
    # 新名优先，旧名兜底，避免老脚本/老快捷方式失效
    transport = (os.getenv("WEB_SEARCH_MCP_TRANSPORT")
                 or os.getenv("TAVILY_MCP_TRANSPORT") or "stdio").strip().lower()
    if transport in ("http", "streamable-http", "streamable_http"):
        host = os.getenv("WEB_SEARCH_MCP_HOST") or os.getenv("TAVILY_MCP_HOST") or "127.0.0.1"
        port = int(os.getenv("WEB_SEARCH_MCP_PORT") or os.getenv("TAVILY_MCP_PORT") or "8077")
        _log(f"streamable-http on http://{host}:{port}/mcp")
        _server.run(transport="streamable-http", host=host, port=port)
    else:
        _log("stdio ready")
        _server.run(transport="stdio")


if __name__ == "__main__":
    main()
