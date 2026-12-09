# -*- coding: utf-8 -*-
"""tavily_server.py —— 把 Tavily 网关封装成一个本地 MCP 服务。

为什么要有这一层
    直接连远程网关时，搜索参数（禁 topic=news、必开 include_answer、域名白名单、
    max_results）只能写在 instructions 里让模型「自觉遵守」——那是提示，不是约束，
    模型仍有乱填的空间（上一轮就是它自己加了 topic:"news"，搜回一堆镜像软文）。
    把参数写进服务端代码后，模型根本没有填错的入口，只能传 query。

两种跑法（同一份代码，靠环境变量切换）
    1) stdio（默认）：由 agent 拉起子进程，随脚本生灭，不用常驻、不用管端口。
           python tavily_server.py
    2) 常驻 HTTP 服务：手动起一次，多个脚本/多台机器共用。
           PowerShell:  $env:TAVILY_MCP_TRANSPORT="http"; python tavily_server.py
           cmd:         set TAVILY_MCP_TRANSPORT=http && python tavily_server.py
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
    token 走 load_provider("TAVILY")，不硬编码、不打印值。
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

# 票房/排片类查询的权威源（与 ex_2.py 的旧常量一致，现在下沉到这里）
BOX_OFFICE_DOMAINS = [
    "maoyan.com",
    "piaofang.maoyan.com",
    "dianyingjie.com.cn",
    "endata.com.cn",
    "58921.com",
]

# 预设：把「哪类问题该配什么参数」写死，模型只能选名字，不能改参数
#   box_office 额外开 include_raw_content="markdown"：猫眼首页的票房数字常被
#   JS 渲染剥掉（上一轮正文只剩「万」「亿」），原始 markdown 里才有完整数字。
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
HTTP_TIMEOUT = 40.0              # search 常 2~8s，留足余量

_server = MCPServer(
    name="tavily",
    instructions="Tavily 联网检索。web_search(query, preset) 即可，搜索参数已由服务端锁定。",
)


def _log(msg: str) -> None:
    """日志一律走 stderr —— stdio 模式下 stdout 是 JSON-RPC 专线，不能污染。"""
    print(f"[tavily-server] {msg}", file=sys.stderr, flush=True)


def _clip(text: str, limit: int = MAX_CONTENT_CHARS) -> str:
    s = (text or "").strip()
    return s if len(s) <= limit else s[:limit] + "…[truncated]"


def _cfg() -> tuple[str, str]:
    """返回 (base_url, token)；缺配置时抛出明确错误，不静默降级。"""
    cfg = load_provider("TAVILY")
    base = (cfg.get("TAVILY_BASE_URL") or "").rstrip("/")
    token = cfg.get("TAVILY_TOKEN") or ""
    if not base or not token:
        raise RuntimeError(f"TAVILY 配置不全，需 TAVILY_BASE_URL 与 TAVILY_TOKEN（当前 .env: {HERE / '.env'}）")
    return base, token


@_server.tool()
async def web_search(query: str, preset: str = "general") -> str:
    """联网搜索网页并返回正文摘要。

    Args:
        query: 要查的内容，写清楚主体 + 时间，例如「今日电影票房 排行榜」。
        preset: 搜索范围。general（默认，通用网页）；box_office（电影票房/排片专用，
            已锁定猫眼、电影界、艺恩、票房榜等权威源）。

    Returns:
        JSON 字符串：{query, answer, results:[{title,url,content}], response_time,
        usage:{credits}}。answer 是网关提炼的结论，必须与 results 里的正文互相
        印证后才能采信。
    """
    if preset not in PRESETS:
        raise ValueError(f"未知 preset: {preset!r}，可选 {list(PRESETS)}")

    payload = {"query": query, **FIXED_PARAMS, **PRESETS[preset]}
    base, token = _cfg()

    _log(f"search preset={preset} query={query!r}")
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        resp = await client.post(
            f"{base}/search",
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
        )

    # 关键：把 HTTP 错误原文抛出去。SDK 会把工具异常统一吞成
    # 「An error occurred while running the tool」，日志里就看不出是 429 还是参数错。
    if resp.status_code >= 400:
        raise RuntimeError(f"Tavily search HTTP {resp.status_code}: {resp.text[:300]}")

    try:
        data = resp.json()
    except ValueError as e:
        raise RuntimeError(f"Tavily search 返回非 JSON：{resp.text[:300]}") from e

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

    out = {
        "query": data.get("query", query),
        "answer": data.get("answer"),
        "results": results,
        "response_time": data.get("response_time"),
        # 保留网关原始的 usage 结构（trace_log 的计费行按 usage.credits 取值）
        "usage": {"credits": usage.get("credits")},
    }
    _log(f"search ok results={len(results)} credits={usage.get('credits')} rt={data.get('response_time')}s")
    return json.dumps(out, ensure_ascii=False, indent=1)


def main() -> None:
    transport = (os.getenv("TAVILY_MCP_TRANSPORT") or "stdio").strip().lower()
    if transport in ("http", "streamable-http", "streamable_http"):
        host = os.getenv("TAVILY_MCP_HOST", "127.0.0.1")
        port = int(os.getenv("TAVILY_MCP_PORT", "8077"))
        _log(f"streamable-http on http://{host}:{port}/mcp")
        _server.run(transport="streamable-http", host=host, port=port)
    else:
        _log("stdio ready")
        _server.run(transport="stdio")


if __name__ == "__main__":
    main()
