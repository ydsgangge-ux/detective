from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=None)
def load_yaml(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    with p.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@lru_cache(maxsize=1)
def app_config() -> dict:
    return load_yaml("config/app.yaml")


@lru_cache(maxsize=1)
def seats_config() -> dict:
    return load_yaml("config/seats.yaml")


@lru_cache(maxsize=1)
def provider_catalog() -> list[dict]:
    return load_yaml("config/providers.yaml").get("providers", [])


def project_root() -> Path:
    return ROOT
