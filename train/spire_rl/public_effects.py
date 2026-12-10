"""结构化效果表 public_effects.json 的读取入口（DEVLOG 73–83）。

只依赖标准库：训练端与原生端共用。事件 / 先古选项按原生选项文字键（optionKey）查表；
文字键里带具体物品的（先古遗物、玩偶房遗物、药水未来的槽位与药水）先归一到同一个条目，
物品本身由选项的公开提示（public_obs._resolve_event_options）挂上。
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_PATH = Path(__file__).with_name("public_effects.json")
ANCIENT_EVENTS = frozenset({"NEOW", "DARV", "OROBAS", "PAEL", "TEZCATARA", "NONUPEIPE", "TANX", "VAKUU"})


@lru_cache(maxsize=1)
def catalog() -> dict[str, Any]:
    with _PATH.open(encoding="utf-8") as f:
        return json.load(f)


def option_effect_key(opt_key: str) -> str:
    """把一个选项文字键归一成 options 表的键。"""
    if opt_key.startswith("RELIC."):                       # 先古选项（neow_relic 动作）
        return "ANCIENT.RELIC"
    event, _, rest = opt_key.partition(".pages.")
    if event in ANCIENT_EVENTS and rest.startswith("INITIAL.options."):
        return "ANCIENT.RELIC"
    if opt_key.startswith("DOLL_ROOM.choice.RELIC."):
        return "DOLL_ROOM.choice.RELIC"
    if "@" in opt_key:                                     # THE_FUTURE_OF_POTIONS ...POTION@槽位:药水:类型
        return opt_key.split("@", 1)[0]
    return opt_key


def option_effects(opt_key: str) -> dict[str, Any] | None:
    """选项的效果条目 {source, clauses}；表里没有时返回 None（调用方决定是否报错）。"""
    return catalog()["options"].get(option_effect_key(opt_key))
