# -*- coding: utf-8 -*-
"""
公共日志打印模块：把 SDK 每次「模型请求」和「工具调用」的入参/出参打到控制台，
并可同时存盘（默认 log/agent_YYYY-MM-DD.log，每天一个文件），便于事后直接读文件。

用法（脚本里一行开启，通常放 import 之后、agent 运行之前）：

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 找到根目录的本模块
    from trace_log import enable_trace_log

    enable_trace_log()                       # 挂载打印器：打印 + 写 log/agent_当天日期.log（每天一个文件）
    enable_trace_log(to_file=False)          # 只打印、不存盘
    enable_trace_log(log_path="log/my.log")  # 打印 + 写入指定文件（相对运行工作目录）

⚠️ 重要：本模块必须在「任何 import agents 之前」被 import 才能让脱敏开关生效。
原因见源码：agents/_debug.py 在模块加载时就执行
    DONT_LOG_MODEL_DATA = _load_dont_log_model_data()   # 默认 True（不打印）
把值读死成常量；运行时再改 os.environ 已来不及。所以顺序必须是——

    from trace_log import enable_trace_log   # ← 先 import 本模块（内里按顺序设好开关）
    from get_config import load_provider     # ← 再 import agents 相关的其他模块
    from agents import Runner ...

📁 存盘：默认写 log/agent_YYYY-MM-DD.log（按运行当天日期，每天一个文件），
   相对「运行脚本时的工作目录」；log/ 目录不存在会自动创建。想放别处传 log_path 绝对路径，
   或先 cd 到目标目录再跑。文件以追加模式(a)打开，同一天多次运行不覆盖、累积记录。

⏱ 时间戳：每条日志的首行前自动加 [YYYY-MM-DD HH:MM:SS]（控制台与文件一致），
   方便按时间检索；一条日志内的多行详情（如 indent JSON）不重复打戳，归属其首行时刻。

💰 计费行：工具返回里若带 response_time / usage.credits（典型为 Tavily 网关），
   会在「结果」后额外打印一行 `计费: credits=1, 耗时=3.55s`，可直接 grep「计费:」统计积分。
   其它工具（本地 function_tool、无计费字段的 MCP 工具）不打印该行。

🔒 安全：本模块会原样记录模型输入/输出与工具参数，里面可能是明文 API key 或敏感数据。
    日志文件仅限本地调试，已加入 .gitignore（整个 log/ 目录与 *.log 都忽略）禁止上传；
    上线前关闭：enable_trace_log(to_file=False) 或干脆不调用本模块。
"""
import os

# 必须先设开关、后 import agents —— 这两行放最前，保证早于下面 from agents ...
# 设为 "0" 表示不屏蔽（即允许打印）。源码判断逻辑：只有 "1"/"true" 才返回 True，
# 其余（含 "0"/"false"/乱写）都返回 False，即「允许打印」。用 "false" 语义更直白，此处沿用项目既有 "0"。
os.environ["OPENAI_AGENTS_DONT_LOG_MODEL_DATA"] = "0"
os.environ["OPENAI_AGENTS_DONT_LOG_TOOL_DATA"] = "0"

import json
from datetime import date, datetime
from pathlib import Path

from agents import TracingProcessor, set_trace_processors


def _billing_line(output):
    """从工具返回里抽计费摘要，返回 '计费: credits=1, 耗时=3.55s' 或 None。

    只认「JSON 文本里带 response_time / usage.credits」的返回（典型是 Tavily 网关），
    其它工具（本地 function_tool、无计费字段的 MCP 工具）一律返回 None，不打印噪音。
    """
    chunks = []
    if isinstance(output, dict):                       # MCP: {'type': 'text', 'text': '{json}'}
        if isinstance(output.get("text"), str):
            chunks.append(output["text"])
    elif isinstance(output, (list, tuple)):            # MCP: [{'type': 'text', 'text': ...}]
        for item in output:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                chunks.append(item["text"])
    elif isinstance(output, str):                      # 直接返回字符串的工具
        chunks.append(output)

    for raw in chunks:
        s = raw.strip()
        if not s.startswith("{"):
            continue
        try:
            data = json.loads(s)
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        rt = data.get("response_time")
        usage = data.get("usage")
        credits = usage.get("credits") if isinstance(usage, dict) else None
        if rt is None and credits is None:
            continue
        parts = []
        if credits is not None:
            parts.append(f"credits={credits}")
        if rt is not None:
            parts.append(f"耗时={rt}s")
        return "计费: " + ", ".join(parts)
    return None


class PrintProcessor(TracingProcessor):
    """打印每次模型请求与工具调用明细的 tracing 处理器；有 log_path 时同时写盘。"""

    def __init__(self, log_path=None):
        self.turn = 0
        # 有路径才开文件句柄；追加模式，多次运行不覆盖；utf-8 存中文
        self._fp = open(log_path, "a", encoding="utf-8") if log_path else None

    def _out(self, text=""):
        """既打印到控制台，又写进日志文件（若有）；每条日志首行前加时间戳，便于按时间检索。"""
        stamp = datetime.now().strftime("[%Y-%m-%d %H:%M:%S] ")
        stamped = []
        tagged = False
        for line in (text or "").split("\n"):
            # 只给本条日志的第一个非空行打戳；多行详情（如 indent JSON）归属该戳，不重复打
            if not tagged and line:
                line = stamp + line
                tagged = True
            stamped.append(line)
        text = "\n".join(stamped)
        print(text)
        if self._fp:
            self._fp.write(text + "\n")
            self._fp.flush()          # 实时落盘：进程被中断也不丢已产生的日志

    def on_trace_start(self, trace):
        self._out(f"\n[TRACE 开始] {trace.name}")

    def on_span_end(self, span):
        data = span.export()            # ← 关键：对象转字典
        if not data:
            return
        info = data["span_data"]
        kind = info.get("type")

        if kind == "generation":        # 模型调用
            self.turn += 1
            self._out(f"\n===== 第{self.turn}次模型请求 =====")
            self._out("发给模型(input): " + json.dumps(info.get("input"), ensure_ascii=False, default=str, indent=2))
            self._out("工具说明书(tools): " + str(info.get("tools")))
            self._out("模型返回(output): " + json.dumps(info.get("output"), ensure_ascii=False, default=str, indent=2))
            self._out("model: " + str(info.get("model")))
            self._out("usage: " + str(info.get("usage")))

        elif kind == "function":        # 工具调用
            self._out(f"\n----- 工具调用: {info.get('name')} -----")
            self._out("参数: " + str(info.get("input")))
            self._out("结果: " + str(info.get("output")))
            billing = _billing_line(info.get("output"))
            if billing:
                self._out(billing)      # 单独一行，方便直接 grep「计费:」核对积分消耗

    def on_trace_end(self, trace):
        self._out(f"\n[TRACE 结束] {trace.name}")

    def on_span_start(self, span):
        pass

    def shutdown(self):
        if self._fp:
            self._fp.close()            # run 结束时关文件，释放句柄

    def force_flush(self):
        if self._fp:
            self._fp.flush()


def enable_trace_log(log_path=None, to_file=True):
    """挂载打印器。默认打印 + 写 log/agent_YYYY-MM-DD.log（每天一个文件）。

    log_path: 指定日志文件路径（相对运行工作目录）；默认 None 表示用 log/agent_当天日期.log。
    to_file:  False 则只打印不存盘。
    """
    path = None
    if to_file:
        if log_path is None:
            log_path = str(Path("log") / f"agent_{date.today():%Y-%m-%d}.log")
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)   # 目录不存在自动建
        path = log_path
    set_trace_processors([PrintProcessor(path)])
