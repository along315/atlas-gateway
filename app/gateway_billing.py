"""按部署维护的物理模型价目计量，供应商未确认用量时保留未知状态。"""

import json
import os
import re

from .gateway_models import unique_fields


def tariff(shop: str, ref: str, physical: str) -> dict | None:
    """按 shop 店铺、ref 引用、physical 物理模型（均 str）读取价目，返回字典或空值，配置缺失或异常时不估价。"""
    try:
        config = json.loads(os.getenv("ATLAS_GATEWAY_PRICING_JSON", "{}"), object_pairs_hook=unique_fields)[shop][ref]
        rates = config["models"][physical]
        if config["currency"] != "USD" or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", config["version"]):
            return None
        fields = ("input_per_million_cents", "output_per_million_cents")
        if not all(type(rates[k]) is int and 0 <= rates[k] <= 100000000 for k in fields):
            return None
        return {"version": config["version"], **{k: rates[k] for k in fields}}
    except (KeyError, TypeError, ValueError, RecursionError):
        return None


def estimate(price: dict | None, usage: dict) -> int | None:
    """按 price（可空价目字典）和 usage（已验证用量字典）返回整数美分或未知，未先校验的输入可能抛 KeyError。"""
    if not price or not usage:
        return None
    # 两种单价先按百万分之一美分合计再向上取整，禁止浮点舍入或逐项进位造成重复计费。
    units = (price["input_per_million_cents"] * usage["prompt_tokens"]
             + price["output_per_million_cents"] * usage["completion_tokens"])
    return (units + 999999) // 1000000
