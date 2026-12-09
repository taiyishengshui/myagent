# -*- coding: utf-8 -*-
from get_config import load_provider
from trace_log import enable_trace_log
from datetime import datetime
import asyncio

from agents import (OpenAIChatCompletionsModel, Agent, Runner,
                    AsyncOpenAI, function_tool)
from agents.mcp import MCPServerStreamableHttp

enable_trace_log()

qd1 = load_provider("OOIOO")
tr = load_provider("TAVILY")
print("TAVILY 配置项:", list(tr.values))     # 只打印键名，不打印值

client = AsyncOpenAI(api_key=qd1.api_key, base_url=qd1.base_url)
model = OpenAIChatCompletionsModel(model=qd1.model, openai_client=client)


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
    now = datetime.now()
    return now.strftime("%Y-%m-%d %H:%M:%S 星期%a")


async def main():
    tr_url = tr["TAVILY_MCP_URL"]
    tr_tk = tr["TAVILY_TOKEN"]

    # params 必须是 dict：url + headers 都放这里；该类没有顶层 url=/headers= 参数
    async with MCPServerStreamableHttp(
        name="Tavily",
        params={
            "url": tr_url,
            "headers": {"Authorization": f"Bearer {tr_tk}"},
        },
        cache_tools_list=True,
        # 工具名核对无误后再放开；名字写错会导致工具被全部过滤掉
        # tool_filter=["tavily_search", "tavily_extract", "tavily_map"],
    ) as server:
        tools = await server.list_tools()
        print("MCP 工具清单:", [t.name for t in tools])

        my_agent = Agent(
            name="MyAgent",
            model=model,
            instructions="我是个幽默的智能机器人。",
            tools=[query_db, get_current_time],
            mcp_servers=[server],
        )

        # MCP 必须在已连接的 async 上下文里跑，不能用 Runner.run_sync
        result = await Runner.run(my_agent, "今天电影票房数据")
        print(result.final_output)


if __name__ == "__main__":
    asyncio.run(main())
