# -*- coding: utf-8 -*-
"""
公共日志打印模块：把 SDK 每次「模型请求」和「工具调用」的入参/出参打到控制台。

用法（脚本里一行开启，通常放 import 之后、agent 运行之前）：

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 找到根目录的本模块
    from trace_log import enable_trace_log

    enable_trace_log()      # 挂载打印器，之后 Runner.run 就会打印每次请求

⚠️ 重要：本模块必须在「任何 import agents 之前」被 import 才能让脱敏开关生效。
原因见源码：agents/_debug.py 在模块加载时就执行
    DONT_LOG_MODEL_DATA = _load_dont_log_model_data()   # 默认 True（不打印）
把值读死成常量；运行时再改 os.environ 已来不及。所以顺序必须是——

    from trace_log import enable_trace_log   # ← 先 import 本模块（内里按顺序设好开关）
    from get_config import load_provider     # ← 再 import agents 相关的其他模块
    from agents import Runner ...

🔒 安全：本打印器会原样打印模型输入/输出与工具参数，里面可能是明文 API key 或敏感数据，
    仅限本地调试，严禁把这份日志发到公开场合；上线前关闭。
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
    """打印每次模型请求与工具调用明细的 tracing 处理器。"""

    def __init__(self):
        self.turn = 0

    def on_trace_start(self, trace):
        print(f"\n[TRACE 开始] {trace.name}")

    def on_span_end(self, span):
        data = span.export()            # ← 关键：对象转字典
        if not data:
            return
        info = data["span_data"]
        kind = info.get("type")

        if kind == "generation":        # 模型调用
            self.turn += 1
            print(f"\n===== 第{self.turn}次模型请求 =====")
            print("发给模型(input):", json.dumps(info.get("input"), ensure_ascii=False, default=str, indent=2))
            print("工具说明书(tools):", info.get("tools"))
            print("模型返回(output):", json.dumps(info.get("output"), ensure_ascii=False, default=str, indent=2))
            print("model:", info.get("model"))
            print("usage:", info.get("usage"))

        elif kind == "function":        # 工具调用
            print(f"\n----- 工具调用: {info.get('name')} -----")
            print("参数:", info.get("input"))
            print("结果:", info.get("output"))

    def on_trace_end(self, trace):
        print(f"\n[TRACE 结束] {trace.name}")

    def on_span_start(self, span):
        pass

    def shutdown(self):
        pass

    def force_flush(self):
        pass


def enable_trace_log():
    """挂载打印器。之后 Runner.run / run_sync 的每次请求都会打印明细。"""
    set_trace_processors([PrintProcessor()])