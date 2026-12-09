from get_config import load_provider
from trace_log import  enable_trace_log
from agents import (OpenAIChatCompletionsModel,Agent,Runner,
                    AsyncOpenAI,
                    )
enable_trace_log()

qd1 = load_provider("OOIOO")

client = AsyncOpenAI(api_key=qd1.api_key,base_url=qd1.base_url)
