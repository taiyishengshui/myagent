# -*- coding: utf-8 -*-
"""ex_2.py —— 只连一个本地检索服务（web_search_server.py）。

跑法：
    cd D:/code/agents/myagent
    python ex_2.py                    # 用 prompt.txt（若存在）或内置默认问题
    python ex_2.py "今天电影票房"      # 直接把问题当参数传（中文在 cmd 里可能乱码）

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
    "你是个幽默的智能机器人，但涉及事实必须严谨。\n"
    "搜索工具怎么调、有哪些参数、失败时返回什么，都写在 web_search 的工具描述里；"
    "这里只约定回答的三条原则。\n"
    "\n"
    "【三条原则】\n"
    "1. 溯源：任何数字、金额、比例、日期、名单，以及加了引号的原文表述，"
    "都必须能在 results 的 content 里找到对应文字；answer 是二手摘要，同样要回正文核对。"
    "正文没有就如实说没查到，禁止用记忆、常识或推算补齐。\n"
    "2. 可查：回答末尾列【来源】，逐条粘贴 results 里原样出现过的 url，"
    "不拼接、不改写、不猜测；没有来源就不给结论。\n"
    "3. 诚实：工具返回 ok:false 或结果明显不相关时，把 stage 与 detail 如实说明，"
    "最多换一次关键词重试；仍然不行就停，禁止编造内容填补。"
)

# 不带参数跑时用的问题；也可把问题写进同目录 prompt.txt（UTF-8，优先于本默认值）
DEFAULT_PROMPT = "今天电影票房"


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


def _build_agent(web: MCPServerStdio) -> Agent:
    """装配 agent：模型 + 指令 + 本地工具 + 检索服务。"""
    return Agent(
        name="MyAgent",
        model=model,
        instructions=INSTRUCTIONS,
        tools=[get_current_time],
        mcp_servers=[web],
    )


def _resolve_prompt(argv: list[str]) -> str:
    """取问题：命令行参数 > prompt.txt > 默认值。

    Windows 下中文参数常按 cp936 进出，长问题容易乱码；
    稳一点就把问题写进同目录 prompt.txt（UTF-8），不带参数跑。
    """
    if len(argv) > 1:
        return " ".join(argv[1:]).strip()
    txt = HERE / "prompt.txt"
    if txt.exists():
        text = txt.read_text(encoding="utf-8").strip()
        if text:
            return text
    return DEFAULT_PROMPT


async def main(prompt: str) -> None:
    # 用 sys.executable 而非硬编码路径：父进程跑在哪个解释器，子进程就用同一个，
    # 否则子进程可能找不到 mcp / httpx2 依赖。
    started = False     # 区分「子进程没起来」和「跑起来后中途出错」，两种提示不一样
    print("问题:", prompt)          # 顺带看一眼中文有没有被命令行编码搞乱
    try:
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
            started = True
            names = [t.name for t in await web.list_tools()]
            print("检索工具:", names)
            if "web_search" not in names:          # 子进程起来了但工具没注册，通常是服务端启动报错
                print("[warn] 子进程没暴露 web_search，它可能启动时就已经报错了", file=sys.stderr)

            # MCP 必须在已连接的 async 上下文里跑，不能用 Runner.run_sync
            answer = await run_with_retry(_build_agent(web), prompt)
            print("\n===== 最终回答 =====")
            print(answer)
    except Exception as e:
        if started:
            raise SystemExit(f"[运行中断] MCP 会话已建立，执行阶段出错：{type(e).__name__}: {e}") from e
        raise SystemExit(
            f"[启动失败] 拉不起 web_search_server.py：{type(e).__name__}: {e}\n"
            f"  解释器：{sys.executable}\n"
            f"  自检：1) 该解释器是否装了 mcp 与 httpx2；2) {HERE / '.env'} 是否存在；\n"
            f"        3) 手动跑一次看 stderr：\"{sys.executable}\" \"{HERE / 'web_search_server.py'}\""
        ) from e


if __name__ == "__main__":
    asyncio.run(main(_resolve_prompt(sys.argv)))
