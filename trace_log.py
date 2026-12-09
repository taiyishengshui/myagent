# -*- coding: utf-8 -*-
"""
公共日志打印模块：把 SDK 每次「模型请求」和「工具调用」的入参/出参打到控制台，
并可同时存盘到日志文件（默认 agent.log），便于事后直接读文件、不用复制终端输出。

用法（脚本里一行开启，通常放 import 之后、agent 运行之前）：

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 找到根目录的本模块
    from trace_log import enable_trace_log

    enable_trace_log()                       # 挂载打印器：既打印，也写 agent.log
    enable_trace_log(log_path=None)          # 只打印、不存盘
    enable_trace_log(log_path="my.log")      # 打印 + 写入指定文件

⚠️ 重要：本模块必须在「任何 import agents 之前」被 import 才能让脱敏开关生效。
原因见源码：agents/_debug.py 在模块加载时就执行
    DONT_LOG_MODEL_DATA = _load_dont_log_model_data()   # 默认 True（不打印）
把值读死成常量；运行时再改 os.environ 已来不及。所以顺序必须是——

    from trace_log import enable_trace_log   # ← 先 import 本模块（内里按顺序设好开关）
    from get_config import load_provider     # ← 再 import agents 相关的其他模块
    from agents import Runner ...

📁 存盘：默认写 agent.log 到「运行脚本时的工作目录」。想放别处就传绝对路径，
   或先 cd 到目标目录再跑。文件以追加模式(a)打开，多次运行不覆盖、累积记录。

🔒 安全：本模块会原样记录模型输入/输出与工具参数，里面可能是明文 API key 或敏感数据。
    日志文件仅限本地调试，已加入 .gitignore 禁止上传；上线前关闭（log_path=None 且不挂打印器）。
"""
import os

# 必须先设开关、后 import agents —— 这两行放最前，保证早于下面 from agents ...
# 设为 "0" 表示不屏蔽（即允许打印）。源码判断逻辑：只有 "1"/"true" 才返回 True，
# 其余（含 "0"/"false"/乱写）都返回 False，即「允许打印」。用 "false" 语义更直白，此处沿用项目既有 "0"。
os.environ["OPENAI_AGENTS_DONT_LOG_MODEL_DATA"] = "0"
os.environ["OPENAI_AGENTS_DONT_LOG_TOOL_DATA"] = "0"

import json

from agents import TracingProcessor, set_trace_processors


class PrintProcessor(TracingProcessor):
    """打印每次模型请求与工具调用明细的 tracing 处理器；有 log_path 时同时写盘。"""

    def __init__(self, log_path=None):
        self.turn = 0
        # 有路径才开文件句柄；追加模式，多次运行不覆盖；utf-8 存中文
        self._fp = open(log_path, "a", encoding="utf-8") if log_path else None

    def _out(self, text=""):
        """既打印到控制台，又写进日志文件（若有）。"""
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


def enable_trace_log(log_path="agent.log"):
    """挂载打印器。默认打印 + 写 agent.log；传 None 则只打印不存盘。"""
    set_trace_processors([PrintProcessor(log_path)])
