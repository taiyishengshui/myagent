# -*- coding: utf-8 -*-
"""
公共配置读取模块：按「平台前缀」收集 .env 中全部 <前缀>_* 变量，后缀不限。

约定：前缀由调用方指定（你一定知道），后缀（API_KEY / BASE_URL / MODEL / TOKEN / MCP_URL …）
     由各平台自己决定，模块不限制、不强制三件套齐全。

本机 .env 现有前缀：
    OOIOO  → _API_KEY / _BASE_URL / _MODEL
    LLM    → _API_KEY / _BASE_URL / _MODEL
    YD     → _API_KEY / _BASE_URL / _MODEL
    TAVILY → _TOKEN / _BASE_URL / _MCP_URL

用法（脚本里）：

    from get_config import load_provider

    c = load_provider("OOIOO")            # 不传 env_path：用本模块同级的默认 .env
    c.api_key, c.base_url, c.model        # 三件套便捷属性

    t = load_provider("TAVILY")
    t["TOKEN"], t["BASE_URL"], t["MCP_URL"]   # 任意后缀，键名统一大写
    t.get("TOKEN")                            # 取不到时返回 None

    c2 = load_provider("OOIOO", env_path="D:/other/.env")        # 传 .env 文件路径
    c3 = load_provider("LLM",   env_path="D:/other/config_dir")  # 传目录，自动拼 .env

设计要点：
- 只认前缀，后缀不管：匹配 f"{前缀}_" 开头的全部环境变量，去掉前缀后作为键（统一大写）。
- 前缀大小写不敏感，load_provider("yd") 与 "YD" 等价。
- api_key / base_url / model 是便捷属性，对应后缀不存在时返回 None；其它后缀用 cfg["XXX"] 取。
- 一个 <前缀>_* 都没匹配到才报错；匹配到就算成功，避免强绑三件套。
- env_path 可传 .env 文件路径、或目录（自动补 .env 后缀）；不传则回退到本模块同级默认 .env。
- __repr__ 只打印后缀名不打印值，防止 print(cfg) 把密钥带进日志。
"""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# 默认 .env：与本模块同级（D:\code\agents\.env），用 parent 而非 parents[1]
_DEFAULT_ENV_PATH = Path(__file__).resolve().parent / ".env"
# 已加载过的路径缓存，避免同一路径重复 load
_loaded_paths: set[str] = set()


@dataclass(repr=False)
class ProviderConfig:
    """一套平台的配置：按前缀收集的全部 <前缀>_* 变量。

    values: 去掉前缀后的后缀（大写）→ 值，如 {"API_KEY": "...", "BASE_URL": "..."}
    prefix: 记录前缀，便于日志/排查
    """
    prefix: str
    values: dict

    # —— 三件套便捷属性：后缀不存在时返回 None，不抛错 ——
    @property
    def api_key(self):
        return self.values.get("API_KEY")

    @property
    def base_url(self):
        return self.values.get("BASE_URL")

    @property
    def model(self):
        return self.values.get("MODEL")

    # —— 任意后缀：短名(TOKEN) 与完整名(TAVILY_TOKEN) 都认 ——
    def _suffix(self, name: str) -> str:
        """把 TOKEN / TAVILY_TOKEN 统一成内部短键 TOKEN。"""
        s = name.upper()
        head = f"{self.prefix}_"
        return s[len(head):] if s.startswith(head) else s

    def get(self, name: str, default=None):
        """取任意后缀的值：cfg.get("TOKEN") 与 cfg.get("TAVILY_TOKEN") 等价。"""
        return self.values.get(self._suffix(name), default)

    def __getitem__(self, name: str):
        return self.values[self._suffix(name)]

    def env_names(self) -> list[str]:
        """完整的 .env 变量名列表（带前缀），方便与 .env 对照。"""
        return [f"{self.prefix}_{k}" for k in sorted(self.values)]

    def __repr__(self):
        # 显示完整变量名便于对照 .env；只给键、绝不打印值，防止 print(cfg) 泄露密钥
        return f"ProviderConfig(prefix={self.prefix!r}, keys={self.env_names()})"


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
    """按前缀收集全部 <前缀>_* 变量，后缀不限。

    prefix:   "OOIOO" / "LLM" / "YD" / "TAVILY"（大小写不敏感）。
    env_path: 可选，.env 文件路径或所在目录；省略则用本模块同级的默认 .env。
    返回 ProviderConfig：三件套用 .api_key / .base_url / .model，其它后缀用 cfg["TOKEN"]。
    缺文件抛 FileNotFoundError；一个该前缀的变量都没找到才抛 RuntimeError。
    """
    env = _resolve_env_path(env_path)
    _ensure_env(env)
    p = prefix.upper()
    head = f"{p}_"
    values = {}
    for k, v in os.environ.items():
        if k.upper().startswith(head) and v:      # 只认前缀；空值跳过
            values[k[len(head):].upper()] = v
    if not values:
        raise RuntimeError(f"[{p}] 配置缺失：找不到任何 {head}* 变量，请在 {env} 补齐")

    return ProviderConfig(prefix=p, values=values)
