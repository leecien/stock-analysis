"""預測紀錄與準確率追蹤：每次深度分析的預測都存下來，到期後比對實際漲跌。"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

import pandas as pd

from .ai.base import coerce_int
from .timeutil import TW, NY, utcnow

FLAT_PCT = 1.0  # 漲跌在 ±1% 內算「持平」


def _market_tz(target: str):
    return TW if target == "^TWII" or target.endswith((".TW", ".TWO")) else NY


def _last_completed_pos(df: pd.DataFrame, target: str, now: datetime) -> int:
    """最後一根「已完成」K 棒的位置：若最後一根是市場時區的今天（可能盤中未完成），退一根。"""
    if len(df) == 0:
        return -1
    today = now.astimezone(_market_tz(target)).date()
    last_date = df.index[-1].date()
    return len(df) - 2 if last_date >= today else len(df) - 1


def record(state: dict, provider: str, created_at: str, preds: list[dict],
           prices: dict[str, pd.DataFrame], now: datetime | None = None) -> int:
    """記錄預測。base 用最後一根已完成收盤；同 (provider,target,horizon,base_date) 去重。"""
    now = now or utcnow()
    items = state.setdefault("items", [])
    seen = {(i.get("provider"), i.get("target"), i.get("horizon_days"), i.get("base_date")) for i in items}
    n = 0
    for p in preds:
        if not isinstance(p, dict) or not p.get("target"):
            continue
        target = str(p["target"])
        df = prices.get(target)
        if df is None or df.empty:
            continue
        pos = _last_completed_pos(df, target, now)
        if pos < 0:
            continue
        horizon = max(1, min(60, coerce_int(p.get("horizon_days"), 5)))
        direction = p.get("direction") if p.get("direction") in ("up", "down", "flat") else "flat"
        base_date = df.index[pos].strftime("%Y-%m-%d")
        key = (provider, target, horizon, base_date)
        if key in seen:
            continue
        seen.add(key)
        items.append({
            "provider": provider,
            "created_at": created_at,
            "target": target,
            "horizon_days": horizon,
            "direction": direction,
            "confidence": max(0, min(100, coerce_int(p.get("confidence"), 50))),
            "base_date": base_date,
            "base_close": float(df["Close"].iloc[pos]),
            "status": "pending",
        })
        n += 1
    return n


def _actual(ret_pct: float) -> str:
    return "up" if ret_pct > FLAT_PCT else "down" if ret_pct < -FLAT_PCT else "flat"


def evaluate(state: dict, prices: dict[str, pd.DataFrame], now: datetime | None = None) -> int:
    """把已到期的預測標成 correct / wrong。只用已完成 K 棒定案（盤中未完成的不算）。"""
    now = now or utcnow()
    n = 0
    for it in state.get("items", []):
        if it.get("status") != "pending":
            continue
        df = prices.get(it["target"])
        if df is None or df.empty:
            continue
        idx = df.index
        p = int(idx.searchsorted(pd.Timestamp(it["base_date"]), side="right"))
        q = p - 1 + it["horizon_days"]
        if q > _last_completed_pos(df, it["target"], now):
            continue
        ret = (float(df["Close"].iloc[q]) / it["base_close"] - 1) * 100
        it["actual_pct"] = round(ret, 2)
        it["actual"] = _actual(ret)
        it["eval_date"] = idx[q].strftime("%Y-%m-%d")
        it["status"] = "correct" if it["actual"] == it["direction"] else "wrong"
        n += 1
    # 只保留最近 2000 筆已評分；pending 全部保留（不能靜默丟掉還沒評分的）
    items = state.get("items", [])
    pending = [i for i in items if i.get("status") == "pending"]
    done = [i for i in items if i.get("status") != "pending"][-2000:]
    state["items"] = sorted(pending + done, key=lambda i: i.get("created_at", ""))
    return n


def summary(state: dict) -> dict:
    by = defaultdict(lambda: {"correct": 0, "wrong": 0, "pending": 0})
    for it in state.get("items", []):
        by[it["provider"]][it["status"]] += 1
    providers = {}
    for name, c in by.items():
        done = c["correct"] + c["wrong"]
        providers[name] = {**c, "accuracy": round(c["correct"] / done, 3) if done else None}
    done = [it for it in state.get("items", []) if it["status"] != "pending"]
    recent = sorted(done, key=lambda x: x.get("eval_date", ""), reverse=True)[:30]
    return {"flat_threshold_pct": FLAT_PCT, "by_provider": providers, "recent": recent}
