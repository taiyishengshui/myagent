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
    "【三条输出约束】\n"
    "找不到就直说“没查到”，禁止用记忆、常识或推算补齐。\n"
    "B. 回答末尾必须有【来源】小节，逐条粘贴 results 里**原样出现过**的 url；"
    "禁止自行拼接、猜测或改写域名（例如把 www.maoyan.com 写成 piaofang.maoyan.com）；"
    "没有来源就不许给结论。\n"
    "C. 工具返回 ok:false 或结果明显不相关时，把 stage 与 detail 如实说明给用户，"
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
            tools=[get_current_time],
            mcp_servers=[web],
        )

        # MCP 必须在已连接的 async 上下文里跑，不能用 Runner.run_sync
        answer = await run_with_retry(my_agent, "政策解读 定调：继续实施更加积极的财政政策和适度宽松的货币政策，加大逆周期和跨周期调节力度")
        print("\n===== 最终回答 =====")
        print(answer)


if __name__ == "__main__":
    asyncio.run(main())
