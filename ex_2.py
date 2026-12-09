# -*- coding: utf-8 -*-
"""ex_2.py —— Tavily 网关 + 本地工具的「票房查询」示例。

跑法：
    cd D:/code/agents/myagent
    python ex_2.py

本次改动（对照 17:47 那轮日志复盘）：
1) 搜索参数在 instructions 里写死：不传 topic（禁 news 软文源）、必开 include_answer、
   票房类限定权威域名；—— 上轮就是 topic="news" 搜回一堆镜像软文 + facebook 帖，
   模型因此编出了「复联4 累计44亿」这类查无出处的数字。
2) 三条硬约束：数字必须有工具正文原文 / 禁 oid·cyou·镜像·社媒 / 必须列来源链接。
3) 工具面收窄到 tavily_search 一个：crawl、map、research、extract 全摘（贵且易踩坑），
   query_db 与影视数据无关也不再挂载（函数保留，需要时加回 tools=[...]）。
4) final_output 为空自动重跑一次 —— 上游偶发返回 null，不能静默收尾。
"""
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

# 只保留 search；extract 需要时再放开（注意其 urls 是 oneOf[string,array]，
# 模型容易把数组塞成字符串，会报 All URLs failed validation）。
# ⚠️ tool_filter 的静态形式必须是 dict：{"allowed_tool_names": [...]} / {"blocked_tool_names": [...]}。
#    直接传 list 会被当成「动态过滤器（callable）」，在 list_tools() 时报
#    UserError: run_context and agent are required for dynamic tool filtering。
TOOL_ALLOW = ["tavily_search"]
TOOL_FILTER = {"allowed_tool_names": TOOL_ALLOW}

# 票房类查询的权威源：猫眼（含移动端/分账页）、电影界、艺恩、票房榜聚合站
BOX_OFFICE_DOMAINS = [
    "maoyan.com",
    "piaofang.maoyan.com",
    "dianyingjie.com.cn",
    "endata.com.cn",
    "58921.com",
]

INSTRUCTIONS = (
    "你是个幽默的智能机器人，但涉及数据必须严谨。\n"
    "\n"
    "【搜索参数约定】调用 tavily_search 时逐条遵守：\n"
    "1) 不要传 topic（或只传 \"general\"）；禁止 topic=\"news\"——新闻源多为自媒体软文与镜像站；\n"
    "2) 必须传 include_answer=\"basic\"，让网关先给一段提炼答案；\n"
    "3) 票房/排片/累计票房类查询，必须传 "
    f"include_domains={BOX_OFFICE_DOMAINS}；\n"
    "4) max_results 取 5，chunks_per_source 取 1，避免正文过长撑爆上下文；\n"
    "5) 若返回正文里的数字被网页结构剥离（只剩“万”“亿”字样、没有具体数字），"
    "用 include_raw_content=\"markdown\" 再搜一次（仅一次）；\n"
    "6) 搜不到就换关键词再搜一次，最多两次，不要无限重试。\n"
    "\n"
    "【三条硬约束】\n"
    "A. 票房、排片、累计票房等任何数字，必须能在工具返回的正文里找到原文；"
    "include_answer 里给出的金额同样要回正文核对，正文没有就不许写，"
    "找不到就直说“没查到”，禁止用记忆、常识或推算补齐。\n"
    "B. 禁止引用含 oid= / cyou / 镜像域名 / facebook、微博、小红书帖子的结果；"
    "这类页面一律当噪音丢弃。\n"
    "C. 回答末尾必须有【来源】小节，逐条粘贴工具结果里**原样出现过**的 URL；"
    "禁止自行拼接、猜测或改写域名（例如把 www.maoyan.com 写成 piaofang.maoyan.com）；"
    "没有来源就不许给结论。"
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
    now = datetime.now()
    return now.strftime("%Y-%m-%d %H:%M:%S 星期%a")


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
        tool_filter=TOOL_FILTER,    # 静态白名单（dict），名字取自 list_tools() 实测结果
    ) as server:
        tools = await server.list_tools()
        print("MCP 工具清单:", [t.name for t in tools])

        my_agent = Agent(
            name="MyAgent",
            model=model,
            instructions=INSTRUCTIONS,
            # query_db 与影视数据无关（3 轮全「未找到」），本场景不挂；需要时加回列表即可
            tools=[get_current_time],
            mcp_servers=[server],
        )

        # MCP 必须在已连接的 async 上下文里跑，不能用 Runner.run_sync
        answer = await run_with_retry(my_agent, "今天经济要闻")
        print("\n===== 最终回答 =====")
        print(answer)


if __name__ == "__main__":
    asyncio.run(main())
