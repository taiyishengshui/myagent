# -*- coding: utf-8 -*-
"""ex_2.py —— 只连一个本地检索服务（web_search_server.py）。

跑法：
    cd D:/code/agents/myagent
    python ex_2.py

    ┌───────────┐  stdio(JSON-RPC)  ┌────────────────────┐  HTTPS  ┌──────────────────┐
    │  ex_2.py  │ ────────────────► │ web_search_server  │ ──────► │ ①TAVILY 网关 首选 │
    │  Agent    │                   │  参数锁定 / 截断    │ ──────► │ ②SEARCH 网关 备选 │
    │           │                   │  逐级降级 ─────────┼──HTTPS─► │ ③Exa 第二备选     │
    └───────────┘                   └────────────────────┘         └──────────────────┘

三套检索通道都在服务端，本文件不再持有任何检索配置：
换了脚本、换了模型，都只需要连这个服务，降级链照样在。
via 字段标明结果来自哪一套（tavily / search / exa）。

    想改成常驻 HTTP 服务：给 web_search_server.py 设 WEB_SEARCH_MCP_TRANSPORT=http
    单独起，本文件把 MCPServerStdio 换成 MCPServerStreamableHttp(params={"url": ".../mcp"})。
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
# 三套检索配置按优先级打印键名（不打印值）
print("① TAVILY 配置项:", list(load_provider("TAVILY").values))
print("② SEARCH 配置项:", list(load_provider("SEARCH").values))
print("③ EXA    配置项:", list(load_provider("EXA").values))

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
    "某一级失败或返回空结果时，服务端会自动改走下一级，你不用自己切换；"
    "但要看懂返回体的 via 字段：\"tavily\" 首选、\"search\" 备选、\"exa\" 第二备选。\n"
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
    "返回 {\"ok\": false, \"stage\": ..., \"detail\": ..., \"attempts\": [...]} 表示三套通道全部失败，"
    "把 stage 与 detail 原样告诉用户（例如 all_failed、http 401、network timeout）；"
    "attempts 里逐条写着是哪一套、什么原因。最多换一次关键词重试，仍然失败就停止，禁止编造数据填补。\n"
    "返回里带 failed_channels 时，说明前级通道挂了、这份结果来自后面某一级——"
    "via 为 \"exa\" 时来源不受域名白名单约束，数字更要逐条回正文核对。"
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
        name="web-search",
        params={
            "command": sys.executable,
            "args": [str(HERE / "web_search_server.py")],
            "cwd": str(HERE),                   # 让子进程能找到同目录的 .env 与 get_config
        },
        cache_tools_list=True,
        client_session_timeout_seconds=150,     # 三级各 40s，最坏 120s，留余量
    ) as web:
        print("检索工具:", [t.name for t in await web.list_tools()])

        my_agent = Agent(
            name="MyAgent",
            model=model,
            instructions=INSTRUCTIONS,
            # query_db 与影视数据无关（3 轮全「未找到」），本场景不挂；需要时加回列表即可
            tools=[get_current_time],
            mcp_servers=[web],
        )

        # MCP 必须在已连接的 async 上下文里跑，不能用 Runner.run_sync
        answer = await run_with_retry(my_agent, "政策解读 定调：继续实施更加积极的财政政策和适度宽松的货币政策，加大逆周期和跨周期调节力度")
        print("\n===== 最终回答 =====")
        print(answer)


if __name__ == "__main__":
    asyncio.run(main())
