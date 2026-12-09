# -*- coding: utf-8 -*-
"""
公共配置读取模块：按「平台前缀」收集 .env 中全部 <前缀>_* 变量，键名保持原样。

约定：前缀由调用方指定（你一定知道）；后缀（API_KEY / BASE_URL / MODEL / TOKEN / MCP_URL …）
     由各平台自己决定，模块不限制、不强制三件套齐全。
     存进 values 的键就是 .env 里的原始变量名（含前缀），不剥前缀、不造别名。

本机 .env 现有前缀：
    OOIOO  → _API_KEY / _BASE_URL / _MODEL
    LLM    → _API_KEY / _BASE_URL / _MODEL
    YD     → _API_KEY / _BASE_URL / _MODEL
    TAVILY → _TOKEN / _BASE_URL / _MCP_URL

用法（脚本里）：

    from get_config import load_provider

    c = load_provider("OOIOO")            # 不传 env_path：用本模块同级的默认 .env
    c.api_key, c.base_url, c.model        # 三件套便捷属性（内部按 {前缀}_API_KEY 取）

    t = load_provider("TAVILY")
    t["TAVILY_TOKEN"], t["TAVILY_MCP_URL"]  # 键就是 .env 里的原名
    t.get("TAVILY_TOKEN")                   # 取不到时返回 None
    list(t.values)                          # ['TAVILY_BASE_URL', 'TAVILY_MCP_URL', 'TAVILY_TOKEN']

    c2 = load_provider("OOIOO", env_path="D:/other/.env")        # 传 .env 文件路径
    c3 = load_provider("LLM",   env_path="D:/other/config_dir")  # 传目录，自动拼 .env

设计要点：
- 只认前缀，后缀不管：匹配 f"{前缀}_" 开头的全部环境变量，键名原样保留（统一大写）。
- 前缀大小写不敏感，load_provider("yd") 与 "YD" 等价；取值同样不区分大小写。
- cfg.key 自动找密钥（API_KEY→TOKEN→KEY→SECRET→ACCESS_TOKEN），不用记各家后缀；
- api_key / base_url / model 是严格属性，只认对应后缀，不存在时返回 None；其它项用 cfg["原变量名"] 取。
- 一个 <前缀>_* 都没匹配到才报错；匹配到就算成功，避免强绑三件套。
- env_path 可传 .env 文件路径、或目录（自动补 .env 后缀）；不传则回退到本模块同级默认 .env。
- __repr__ 只打印键名不打印值，防止 print(cfg) 把密钥带进日志。
"""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# 默认 .env：与本模块同级（D:\code\agents\myagent\.env），用 parent 而非 parents[1]
_DEFAULT_ENV_PATH = Path(__file__).resolve().parent / ".env"
# 已加载过的路径缓存，避免同一路径重复 load
_loaded_paths: set[str] = set()

# 密钥后缀的搜索顺序：各平台取名不同，按这个顺序取第一个非空
_KEY_SUFFIXES = ("API_KEY", "TOKEN", "KEY", "SECRET", "ACCESS_TOKEN")


@dataclass(repr=False)
class ProviderConfig:
    """一套平台的全部配置：values 的键就是 .env 里的原始变量名（含前缀）。

    values: {"TAVILY_TOKEN": "...", "TAVILY_BASE_URL": "..."}
    prefix: 记录前缀，便于日志/排查与便捷属性拼名
    """
    prefix: str
    values: dict

    # —— 三件套便捷属性：按 {前缀}_API_KEY 等取，不存在返回 None ——
    @property
    def api_key(self):
        return self.values.get(f"{self.prefix}_API_KEY")

    @property
    def base_url(self):
        return self.values.get(f"{self.prefix}_BASE_URL")

    @property
    def model(self):
        return self.values.get(f"{self.prefix}_MODEL")

    # —— 密钥自动兜底：不同平台叫 API_KEY / TOKEN / KEY…，不用记名字 ——
    @property
    def key(self):
        """自动找密钥：按 API_KEY → TOKEN → KEY → SECRET → ACCESS_TOKEN 取第一个非空。"""
        for suffix in _KEY_SUFFIXES:
            value = self.values.get(f"{self.prefix}_{suffix}")
            if value:
                return value
        return None

    # —— 任意变量：直接用原名取，大小写不敏感 ——
    def get(self, name: str, default=None):
        """按完整变量名取，如 cfg.get("TAVILY_TOKEN")。"""
        return self.values.get(name.upper(), default)

    def __getitem__(self, name: str):
        return self.values[name.upper()]

    def __repr__(self):
        # 只给键名、不给值 —— 防止 print(cfg) 泄露密钥
        return f"ProviderConfig(prefix={self.prefix!r}, keys={sorted(self.values)})"


def _resolve_env_path(env_path) -> Path:
    """把 env_path 归一化成 .env 文件的 Path。

    - None → 默认同级 .env
    - 目录 → 目录 / ".env"
    - 文件 → 原样
    """
    if env_path is None:
        return _DEFAULT_ENV_PATH
    p = Path(env_path)
    if p.is_dir():
        return p / ".env"
    return p


def _ensure_env(env_path: Path):
    """该路径首次出现才 load_dotenv，缺失则显式报错。"""
    key = str(env_path.resolve())
    if key in _loaded_paths:
        return
    if not env_path.exists():
        raise FileNotFoundError(f"未找到密钥配置：{env_path}，请先从 .env.example 复制")
    load_dotenv(env_path)          # 默认 override=False，不覆盖系统已有环境变量
    _loaded_paths.add(key)


def load_provider(prefix: str, env_path=None) -> ProviderConfig:
    """按前缀收集全部 <前缀>_* 变量，键名保持原样。

    prefix:   "OOIOO" / "LLM" / "YD" / "TAVILY"（大小写不敏感）。
    env_path: 可选，.env 文件路径或所在目录；省略则用本模块同级的默认 .env。
    返回 ProviderConfig：三件套用 .api_key / .base_url / .model，其它项用 cfg["TAVILY_TOKEN"]。
    缺文件抛 FileNotFoundError；一个该前缀的变量都没找到才抛 RuntimeError。
    """
    env = _resolve_env_path(env_path)
    _ensure_env(env)
    p = prefix.upper()
    head = f"{p}_"
    values = {}
    for k, v in os.environ.items():
        if k.upper().startswith(head) and v:      # 只认前缀；空值跳过
            values[k.upper()] = v                # 键原样保留（统一大写），不剥前缀
    if not values:
        raise RuntimeError(f"[{p}] 配置缺失：找不到任何 {head}* 变量，请在 {env} 补齐")

    return ProviderConfig(prefix=p, values=values)
