# ex_1.py —— 最小可跑示例：第三方渠道 + 同步运行
# 完整链路：读配置 → 挂日志 → 客户端 → 模型 → Agent → 同步运行 → 取答案

# ① import 顺序有硬约束：
#    trace_log 必须排在 agents 之前——它内部在 import agents 之前设置
#    OPENAI_AGENTS_DONT_LOG_MODEL_DATA / _TOOL_DATA 两个开关（源码 _debug.py
#    在模块加载时就把开关读死成常量，运行时再改 os.environ 无效）。
#    get_config 不依赖 agents，放这里只是让两个公共模块排在一起。
from get_config import load_provider
from trace_log import enable_trace_log
from agents import (Agent,Runner,AsyncOpenAI,
                    OpenAIChatCompletionsModel)


# ② 加载配置：按前缀从 .env 读三件套（_API_KEY / _BASE_URL / _MODEL）
qd1 = load_provider("OOIOO")
qd2 = load_provider("LLM")   # 第二套已加载但下面没用到；想切平台就把下面 client/model 改用 qd2

# ③ 挂载全链路日志打印器：之后 Runner.run 会打印每次模型请求的
#    input / tools / output / model / usage，以及工具调用的 name / input / output。
#    ⚠️ 打印内容含明文 key 和用户输入，仅限本地调试；上线前删掉这一行。
enable_trace_log()  

# ④ 三段式调用链（对应文档第 1 章）：客户端 → 模型 → Agent
# client：传输层，负责发 HTTP 请求；key 和 base_url 都来自 qd1
client = AsyncOpenAI(api_key = qd1.api_key, base_url = qd1.base_url)
# model：把 API 封装成 SDK 的 Model 接口；ChatCompletions 走 /v1/chat/completions
model = OpenAIChatCompletionsModel(model=qd1.model,openai_client=client)
# agent：携带指令和模型，定义「大脑」；instructions 相当于 system prompt
agent_query = Agent(
    name = "QueryBot",
    model = model,
    instructions = "我是幽默的机器人助手。"
)

# ⑤ 同步运行：run_sync 顶层直接调、不加 await，阻塞直到拿到完整答案
#    要并发（gather）或边生成边显示（run_streamed）才需要换 await Runner.run
result = Runner.run_sync(agent_query,"北京有多少人")

# ⑥ final_output 是最后一个 Agent 的输出；没设 output_type 时就是纯字符串
print(result.final_output)
