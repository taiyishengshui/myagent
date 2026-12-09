# -*- coding: utf-8 -*-
"""
公共配置读取模块：按「平台前缀」从 .env 读取三件套，供各脚本复用。

三套平台的键名统一为：
    <前缀>_API_KEY / <前缀>_BASE_URL / <前缀>_MODEL
本机 .env 现有前缀：OOIOO / LLM / YD。

用法（脚本里）：

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 让脚本能找到根目录的本模块
    from get_config import load_provider

    c = load_provider("YD")     # 不传 env_path：用本模块同级的默认 .env
    api_key, base_url, model = c.api_key, c.base_url, c.model

    c2 = load_provider("OOIOO", env_path="D:/other/.env")        # 传 .env 文件路径
    c3 = load_provider("LLM",   env_path="D:/other/config_dir")  # 传目录，自动拼 .env

设计要点：
- 前缀大小写不敏感，load_provider("yd") 与 "YD" 等价。
- env_path 可传 .env 文件路径、或目录（自动补 .env 后缀）；不传则回退到本模块同级默认 .env。
- 缺文件 / 缺任一键，立即报错并列出缺项，杜绝带空 key 发请求。
"""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# 默认 .env：与本模块同级（D:\code\agents\.env），用 parent 而非 parents[1]
_DEFAULT_ENV_PATH = Path(__file__).resolve().parent / ".env"
# 已加载过的路径缓存，避免同一路径重复 load
_loaded_paths: set[str] = set()


@dataclass
class ProviderConfig:
    """一套平台的三件套配置。"""
    api_key: str
    base_url: str
    model: str
    prefix: str = ""   # 记录前缀，便于日志/排查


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
    """按前缀读取三件套。

    prefix:   "OOIOO" / "LLM" / "YD"（大小写不敏感）。
    env_path: 可选，.env 文件路径或所在目录；省略则用本模块同级的默认 .env。
    返回 ProviderConfig，用 .api_key / .base_url / .model 取值。
    缺文件抛 FileNotFoundError；缺任一键抛 RuntimeError 并列出缺的键名。
    """
    env = _resolve_env_path(env_path)
    _ensure_env(env)
    p = prefix.upper()
    api_key = os.getenv(f"{p}_API_KEY")
    base_url = os.getenv(f"{p}_BASE_URL")
    model = os.getenv(f"{p}_MODEL")

    missing = [k for k, v in
               ((f"{p}_API_KEY", api_key), (f"{p}_BASE_URL", base_url), (f"{p}_MODEL", model))
               if not v]
    if missing:
        raise RuntimeError(f"[{p}] 配置缺失：{', '.join(missing)}，请在 {env} 补齐")

    return ProviderConfig(api_key=api_key, base_url=base_url, model=model, prefix=p)