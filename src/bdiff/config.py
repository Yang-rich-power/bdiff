"""配置加载：~/.bdiff/config.toml + 环境变量覆盖（BDIFF_API_BASE/BDIFF_API_KEY/BDIFF_MODEL）。

Python 3.10 无 tomllib，这里内置一个只覆盖本工具所需的 TOML 子集解析器；
3.11+ 优先用标准库 tomllib，解析失败再退回子集解析。
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
DEFAULT_MODEL = "glm-4.5-air"


@dataclass
class Config:
    api_base: str
    api_key: str | None
    model: str
    timeout: int = 120
    max_retries: int = 2

    @property
    def llm_ready(self) -> bool:
        return bool(self.api_key)


def config_path() -> Path:
    return Path(os.environ.get("BDIFF_CONFIG", str(Path.home() / ".bdiff" / "config.toml")))


def _parse_toml_subset(text: str) -> dict:
    data: dict = {}
    cur: dict = data
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = data.setdefault(line[1:-1].strip(), {})
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if "#" in val and not val.startswith(("'", '"')):
            val = val.split("#", 1)[0].strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        else:
            try:
                val = int(val)
            except ValueError:
                pass
        cur[key] = val
    return data


def _load_toml(text: str) -> dict:
    if sys.version_info >= (3, 11):
        try:
            import tomllib

            return tomllib.loads(text)
        except Exception:
            pass
    return _parse_toml_subset(text)


def load_config() -> Config:
    base, key, model = DEFAULT_BASE_URL, None, DEFAULT_MODEL
    timeout, retries = 120, 2

    p = config_path()
    if p.exists():
        data = _load_toml(p.read_text(encoding="utf-8"))
        llm = data.get("llm", {}) or {}
        sync = data.get("sync", {}) or {}
        base = llm.get("base_url", base)
        key = llm.get("api_key")
        model = llm.get("model", model)
        timeout = int(sync.get("timeout", timeout))
        retries = int(sync.get("max_retries", retries))

    env_base = os.environ.get("BDIFF_API_BASE")
    env_key = os.environ.get("BDIFF_API_KEY")
    env_model = os.environ.get("BDIFF_MODEL")
    if env_base:
        base = env_base
    if env_key:
        key = env_key
    if env_model:
        model = env_model

    return Config(api_base=base, api_key=key, model=model, timeout=timeout, max_retries=retries)
