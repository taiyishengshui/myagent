# -*- coding: utf-8 -*-
"""ex_2.py —— 通过本地 MCP 服务调用 Tavily 的「票房查询」示例。

跑法：
    cd D:/code/agents/myagent
    python ex_2.py

与上一版的区别
    以前：脚本直连远程 Tavily 网关（MCPServerStreamableHttp），搜索参数写在
          instructions 里靠模型自觉遵守。
    现在：脚本拉起本地 MCP 服务 tavily_server.py（MCPServerStdio），参数在服务端
          代码里写死，模型只能传 query + preset，没有填错的空间。

    ┌───────────┐   stdio    ┌────────────────┐   HTTPS   ┌──────────┐
    │ ex_2.py   │ ─────────► │ tavily_server  │ ────────► │  Tavily  │
    │  Agent    │  JSON-RPC  │ search 参数锁定 │  Bearer   │  网关    │
    └───────────┘            └────────────────┘           └──────────┘

    想改成常驻 HTTP 服务：给 tavily_server.py 设 TAVILY_MCP_TRANSPORT=http 单独起，
    本文件把 MCPServerStdio 换成 MCPServerStreamableHttp(params={"url": ".../mcp"}) 即可。
"""
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from agents import (Agent, AsyncOpenAI, OpenAIChatCompletionsModel, Runner,
                    function_tool)
from agents.mcp import MCPServerStdio

from get_config import load_provider
from trace_log import enable_trace_log

enable_trace_log()

HERE = Path(__file__).parent
qd1 = load_provider("OOIOO")
print("TAVILY 配置项:", list(load_provider("TAVILY").values))     # 只打印键名，不打印值

client = AsyncOpenAI(api_key=qd1.api_key, base_url=qd1.base_url)
model = OpenAIChatCompletionsModel(model=qd1.model, openai_client=client)

INSTRUCTIONS = (
    "你是个幽默的智能机器人，但涉及数据必须严谨。\n"
    "\n"
    "【工具用法】\n"
    "搜索只用 web_search(query, preset)：\n"
    "- 票房、排片、累计票房、票房榜 → preset 必须传 \"box_office\""
    "（服务端已锁定猫眼、电影界、艺恩等权威源，并开启原始正文）；\n"
    "- 其它问题用默认值 \"general\"。\n"
    "搜索参数由服务端固定，你无法也不需要指定 topic、域名、条数。\n"
    "\n"
    "【三条硬约束】\n"
    "A. 票房、排片、累计票房等任何数字，必须能在 results 的 content 里找到原文；"
    "answer 字段里的金额同样要回正文核对，正文没有就不许写，"
    "找不到就直说“没查到”，禁止用记忆、常识或推算补齐。\n"
    "B. 禁止引用含 oid= / cyou / 镜像域名 / facebook、微博、小红书帖子的结果；"
    "这类页面一律当噪音丢弃。\n"
    "C. 回答末尾必须有【来源】小节，逐条粘贴 results 里**原样出现过**的 url；"
    "禁止自行拼接、猜测或改写域名（例如把 www.maoyan.com 写成 piaofang.maoyan.com）；"
    "没有来源就不许给结论。\n"
    "\n"
    "【工具失败时】\n"
    "web_search 返回 {\"ok\": false, \"stage\": ..., \"detail\": ...} 表示调用失败，"
    "把 stage 与 detail 原样告诉用户（例如 http 404、network timeout），"
    "最多换一次关键词重试；仍然失败就停止，禁止编造数据填补。"
)


@function_tool
def query_db(keyword: str) -> str:
    "AI知识库，根据关键字查询知识库，并返回摘要"
    notes_db = {
        "mcp": "MCP 让模型调用外部工具和资源。",
        "a2a": "A2A 用于 Agent 之间的互操作。",
    }
    return notes_db.get(keyword.lower(), "未找到相关内容")


@function_tool
def get_current_time() -> str:
    """获取当前时间，涉及到昨天，今天，明天，本周的最近时间类需求的需要用到"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S 星期%a")


async def run_with_retry(agent: Agent, prompt: str, retries: int = 1) -> str:
    """跑 agent；final_output 为空（上游偶发返回 null）时重跑，最多 retries 次。"""
    for i in range(retries + 1):
        result = await Runner.run(agent, prompt)
        text = "" if result.final_output is None else str(result.final_output).strip()
        if text:
            return text
        print(f"[warn] 第 {i + 1} 次运行模型返回空内容（final_output 为空）")
        if i < retries:
            print("[warn] 自动重跑一次…")
    raise RuntimeError(f"连续 {retries + 1} 次运行均返回空内容，请检查模型渠道是否正常")


async def main():
    # 用 sys.executable 而非硬编码路径：父进程跑在哪个解释器，子进程就用同一个，
    # 否则子进程可能找不到 mcp / httpx2 依赖。
    async with MCPServerStdio(
        name="tavily",
        params={
            "command": sys.executable,
            "args": [str(HERE / "tavily_server.py")],
            "cwd": str(HERE),                   # 让子进程能找到同目录的 .env 与 get_config
        },
        cache_tools_list=True,
        client_session_timeout_seconds=60,      # 默认 5s，搜索偶尔超过 5s 会误超时
    ) as web_search:
        print("MCP 工具清单:", [t.name for t in await web_search.list_tools()])

        my_agent = Agent(
            name="MyAgent",
            model=model,
            instructions=INSTRUCTIONS,
            # query_db 与影视数据无关（3 轮全「未找到」），本场景不挂；需要时加回列表即可
            tools=[get_current_time],
            mcp_servers=[web_search],
        )

        # MCP 必须在已连接的 async 上下文里跑，不能用 Runner.run_sync
        answer = await run_with_retry(my_agent, "今天电影票房")
        print("\n===== 最终回答 =====")
        print(answer)


if __name__ == "__main__":
    asyncio.run(main())
