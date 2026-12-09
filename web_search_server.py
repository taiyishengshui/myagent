# -*- coding: utf-8 -*-
"""web_search_server.py —— 统一检索服务（主通道 Tavily 网关 + 备用 Exa），对外是 MCP。

为什么要有这一层
    直接连远程网关时，搜索参数（禁 topic=news、必开 include_answer、域名白名单、
    max_results）只能写在 instructions 里让模型「自觉遵守」——那是提示，不是约束，
    模型仍有乱填的空间（曾经它自己加了 topic:"news"，搜回一堆镜像软文）。
    把参数写进服务端代码后，模型根本没有填错的入口，只能传 query。

为什么备用检索也放在服务端
    放客户端（本地 function_tool）有两个毛病：配置分散在两个文件；主备切换靠
    instructions 让模型判断，模型可能跳过主通道、也可能失败后不切。
    放到服务端后，web_search 内部就能自己兜底——代码级 fallback，模型零决策。

    ┌────────────┐  stdio/HTTP  ┌───────────────────┐  HTTPS  ┌──────────────┐
    │  agent 脚本 │ ───────────► │ web_search_server │ ──────► │ 主通道 SEARCH │
    │            │   JSON-RPC   │  web_search       │         └──────────────┘
    │            │              │   └─失败自动切─────┼──HTTPS─► Exa api.exa.ai
    └────────────┘              └───────────────────┘         └──────────────┘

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
    主通道：SEARCH_TOKEN / SEARCH_BASE_URL；备用：EXA_TOKEN / EXA_BASE_URL。

⚠️ BASE_URL 的写法
    .env 里可能写成 https://host/tavily/search（已含 /search），也可能写成
    https://host/tavily（不含）。_endpoint() 会归一化，两种都能用——别再手工拼
    /search，否则会得到 /search/search 和 404 no such endpoint。
"""
import json
import os
import sys
from pathlib import Path

try:                                    # 标准环境
    import httpx
except ModuleNotFoundError:             # 本机 ags 环境：只有 httpx2
    import httpx2 as httpx

from mcp.server import MCPServer

from get_config import load_provider

HERE = Path(__file__).parent

# 主通道 / 备用通道各自的 .env 前缀
PRIMARY_ENV_PREFIX = "SEARCH"     # 想切另一套网关改成 "TAVILY"（两套凭证都可用）
EXA_ENV_PREFIX = "EXA"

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
HTTP_TIMEOUT = 40.0              # 主通道 search 常 2~8s，留足余量

# ── Exa 备用通道 ───────────────────────────────────────────────────────────
# 正文必须在服务端截断：不截时 2 条结果就有 137600 字节（整页全文），必爆 context；
# maxCharacters=800 实测 3 条结果约 4KB。下面还会再截一次兜底。
EXA_MAX_CHARS = 800
EXA_NUM_RESULTS = 5
EXA_TIMEOUT = 40.0

# 主通道失败时是否自动切 Exa。只想走主通道就改成 False。
ENABLE_FALLBACK = True

_server = MCPServer(
    name="web-search",
    instructions=(
        "统一联网检索。web_search(query, preset) 即可，搜索参数已由服务端锁定；"
        "主通道不可用时服务端会自动切到备用通道，返回体的 via 字段标明结果来自哪条通道。"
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


# ── 主通道 ────────────────────────────────────────────────────────────────
async def _primary(query: str, preset: str) -> dict:
    """调主通道。返回 {ok:True, ...} 或 {ok:False, stage, detail, ...}。"""
    if preset not in PRESETS:
        return _fail("preset", f"未知 preset: {preset!r}，可选 {list(PRESETS)}")

    try:
        cfg = load_provider(PRIMARY_ENV_PREFIX)
        token = cfg.get(f"{PRIMARY_ENV_PREFIX}_TOKEN") or cfg.key
        endpoint = _endpoint(PRIMARY_ENV_PREFIX)
        if not token:
            raise RuntimeError(f"缺 {PRIMARY_ENV_PREFIX}_TOKEN")
    except Exception as e:
        return _fail("config", e, channel="primary")

    payload = {"query": query, **FIXED_PARAMS, **PRESETS[preset]}
    _log(f"primary preset={preset} endpoint={endpoint} query={query!r}")

    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            resp = await client.post(
                endpoint,
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
    except Exception as e:                                  # 网络层：超时 / DNS / TLS
        return _fail("network", f"{type(e).__name__}: {e}", endpoint=endpoint, channel="primary")

    if resp.status_code >= 400:                             # HTTP 层：401 / 404 / 429 / 5xx
        return _fail("http", resp.text, status=resp.status_code,
                     endpoint=endpoint, channel="primary")

    try:
        data = resp.json()
    except ValueError:
        return _fail("bad_json", resp.text, status=resp.status_code,
                     endpoint=endpoint, channel="primary")

    results = [
        {
            "title": item.get("title"),
            "url": item.get("url"),
            # box_office 走 raw_content（完整 markdown，带数字），general 走摘要
            "content": _clip(
                (item.get("raw_content") or item.get("content") or "")
                if preset == "box_office"
                else (item.get("content") or ""),
                RAW_CONTENT_CHARS if preset == "box_office" else MAX_CONTENT_CHARS,
            ),
        }
        for item in (data.get("results") or [])[: FIXED_PARAMS["max_results"]]
    ]
    usage = data.get("usage") or {}
    _log(f"primary ok results={len(results)} credits={usage.get('credits')} "
         f"rt={data.get('response_time')}s")

    return {
        "ok": True,
        "via": "primary",
        "query": data.get("query", query),
        "answer": data.get("answer"),
        "results": results,
        "response_time": data.get("response_time"),
        # 保留网关原始的 usage 结构（trace_log 的计费行按 usage.credits 取值）
        "usage": {"credits": usage.get("credits")},
    }


# ── 备用通道：Exa ─────────────────────────────────────────────────────────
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
    for item in (data.get("results") or [])[:n]:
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
    _log(f"exa ok results={len(results)} cost={total} USD")

    out = {
        "ok": True,
        "via": "exa",
        "query": query,
        "results": results,
        "request_id": data.get("requestId"),
        "cost_usd": total,
        # Exa 按美元计费，不是积分；带单位塞进 credits，日志里才不会误读成积分
        "usage": {"credits": f"{total} USD"} if total is not None else None,
        "note": "备用通道结果未经域名白名单过滤，数字必须回正文核对后才能采信。",
    }
    if not results:
        out["note"] = "备用通道未返回任何结果，换更具体的说法再试一次。"
    return out


# ── 对外工具 ──────────────────────────────────────────────────────────────
@_server.tool()
async def web_search(query: str, preset: str = "general") -> str:
    """联网搜索网页并返回正文摘要（主通道失败会自动切备用通道）。

    Args:
        query: 要查的内容，写清楚主体 + 时间，例如「今日电影票房 排行榜」。
        preset: 搜索范围。general（默认，通用网页）；box_office（电影票房/排片专用，
            已锁定猫眼、电影界、艺恩、票房榜等权威源）。

    Returns:
        JSON 字符串。成功：{ok:true, via:"primary"|"exa", query, answer?, results:
        [{title,url,content}], usage:{credits}, primary_error?}；失败：{ok:false,
        stage, detail, status?, endpoint?}。via 为 "exa" 表示主通道失败后由服务端
        自动切换，此时 primary_error 保留主通道的失败原因，且来源不再受域名白名单
        约束，数字必须回正文核对。answer 是网关提炼的结论，同样要回正文印证。
    """
    # 参数错不是通道故障，直接报错，别浪费一次 Exa 调用
    if preset not in PRESETS:
        return json.dumps(_fail("preset", f"未知 preset: {preset!r}，可选 {list(PRESETS)}"),
                          ensure_ascii=False, indent=1)

    primary = await _primary(query, preset)

    # 主通道可用：直接返回
    if primary.get("ok") and primary.get("results"):
        return json.dumps(primary, ensure_ascii=False, indent=1)

    # 主通道失败或空结果：代码级兜底，模型不需要判断该不该切
    reason = "empty" if primary.get("ok") else primary.get("stage", "unknown")
    _log(f"primary unusable ({reason}) → fallback to exa, enabled={ENABLE_FALLBACK}")
    if not ENABLE_FALLBACK:
        return json.dumps(primary, ensure_ascii=False, indent=1)

    primary_error = {k: primary.get(k) for k in ("stage", "detail", "status") if primary.get(k)}
    if primary.get("ok"):
        primary_error = {"stage": "empty", "detail": "主通道返回 0 条结果"}

    alt = await _exa(query, EXA_NUM_RESULTS)
    alt["primary_error"] = primary_error
    if alt.get("ok"):
        return json.dumps(alt, ensure_ascii=False, indent=1)

    # 两条都失败：把两边原因一起返回，别让模型瞎猜
    return json.dumps(
        _fail("both_failed", "主通道与备用通道均失败",
              primary=primary_error,
              exa={k: alt.get(k) for k in ("stage", "detail", "status") if alt.get(k)}),
        ensure_ascii=False, indent=1)


@_server.tool()
async def exa_search(query: str, num_results: int = EXA_NUM_RESULTS) -> str:
    """备用检索（Exa 语义搜索）。一般不用它——web_search 已内置自动兜底。

    只在需要「按语义找某类页面」时显式使用，例如找某主题的深度文章，
    或主通道结果明显不相关、想换一路检索源。

    Args:
        query: 自然语言描述想要什么内容，例如「2026年12月9日 中国内地 单日票房 排行」。
        num_results: 返回条数，默认 5，最多 10。

    Returns:
        与 web_search 相同结构，via 恒为 "exa"，另带 cost_usd（美元）与 note。
    """
    return json.dumps(await _exa(query, num_results), ensure_ascii=False, indent=1)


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
