"""AI 花費追蹤：依每月台幣預算自動降級。"""

from __future__ import annotations

import logging
from datetime import datetime

from .ai.base import Usage
from .timeutil import to_tw

log = logging.getLogger(__name__)


class Budget:
    def __init__(self, cfg, state: dict, now: datetime):
        self.cfg = cfg
        self.month = to_tw(now).strftime("%Y-%m")
        self.limit_twd = float(cfg.get("budget.monthly_twd", 600))
        self.rate = float(cfg.get("budget.usd_to_twd", 32))
        self.pricing = cfg.get("ai.pricing", {}) or {}
        months = state.get("months", {}) if isinstance(state, dict) else {}
        if not isinstance(months, dict):
            log.warning("budget state 的 months 型別錯誤（%s），重置為空", type(months).__name__)
            months = {}
        self.months = months
        cur = months.get(self.month)
        if not isinstance(cur, dict) or not isinstance(cur.get("by_model"), dict):
            cur = {"usd": 0.0, "calls": 0, "by_model": {}}
            months[self.month] = cur
        self.cur = cur

    def _fallback_price(self) -> dict | None:
        """pricing 缺失時的保守價：取現有定價中 input+output 最高者。"""
        best = None
        for p in self.pricing.values():
            if isinstance(p, dict) and (best is None or float(p.get("input", 0)) + float(p.get("output", 0))
                                         > float(best.get("input", 0)) + float(best.get("output", 0))):
                best = p
        return best

    def cost_usd(self, u: Usage) -> float:
        if u.provider == "mock" or u.model in ("rule-based", ""):
            return 0.0
        p = self.pricing.get(u.model)
        if not p:
            p = self._fallback_price()
            if not p:
                log.warning("模型 %s 沒有設定價格且 ai.pricing 為空，花費以 0 計算", u.model)
                return 0.0
            log.warning("模型 %s 沒有設定價格（config/settings.yaml 的 ai.pricing），改用最高價保守計費", u.model)
        inp, out = float(p.get("input", 0)), float(p.get("output", 0))
        cr = float(p.get("cache_read", inp * 0.1))
        cw_mult = float(p.get("cache_write_mult", 1.25))
        return (
            u.input_tokens * inp
            + u.cache_write_tokens * inp * cw_mult
            + u.cache_read_tokens * cr
            + u.output_tokens * out
        ) / 1_000_000

    def add(self, u: Usage) -> float:
        c = self.cost_usd(u)
        self.cur["usd"] = round(self.cur["usd"] + c, 6)
        self.cur["calls"] += 1
        m = self.cur["by_model"].setdefault(u.model, {"usd": 0.0, "calls": 0, "input": 0, "output": 0})
        m["usd"] = round(m["usd"] + c, 6)
        m["calls"] += 1
        m["input"] += u.input_tokens + u.cache_read_tokens + u.cache_write_tokens
        m["output"] += u.output_tokens
        return c

    @property
    def spent_twd(self) -> float:
        return self.cur["usd"] * self.rate

    @property
    def ratio(self) -> float:
        return self.spent_twd / self.limit_twd if self.limit_twd else 0.0

    def allow(self, tier: str) -> bool:
        if self.ratio >= float(self.cfg.get("budget.hard_stop_ratio", 1.0)):
            return False
        if tier == "deep" and self.ratio >= float(self.cfg.get("budget.deep_stop_ratio", 0.85)):
            return False
        return True

    def state(self) -> dict:
        # 只保留最近 12 個月
        keep = sorted(self.months)[-12:]
        return {"months": {k: self.months[k] for k in keep}}

    def summary(self) -> dict:
        return {
            "month": self.month,
            "spent_twd": round(self.spent_twd, 1),
            "limit_twd": self.limit_twd,
            "ratio": round(self.ratio, 3),
            "calls": self.cur["calls"],
            "by_model": self.cur["by_model"],
        }
