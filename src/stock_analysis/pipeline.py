"""主流程：每小時分析、建立歷史事件庫。"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

from . import alerts as alerts_mod
from . import predictions
from .ai import build_providers
from .ai.base import MockProvider
from .analysis import STANCE_ZH, build_context, consensus, make_report
from .budget import Budget
from .config import Config
from .data import load_prices
from .extract import EVENT_TYPES, extract, relevance
from .history import build_history, find_analogs
from .keywords import keyword_heat, theme_sentiment, update_keyword_state, update_theme_state
from .market import snapshots
from .news import NewsItem, collect_news, demo_news
from .store import Store
from .themes import ThemeIndex
from .timeutil import hour_key, iso, parse_iso, session_label, to_tw, tw_market_open, utcnow

log = logging.getLogger(__name__)
SCHEMA_VERSION = 1


def _providers(cfg: Config, budget: Budget, tier: str, mock_ai: bool):
    if mock_ai or not budget.allow(tier):
        if not mock_ai:
            log.warning("本月 AI 花費已達上限（%.0f%%），%s 改用模擬 AI", budget.ratio * 100, tier)
        return [MockProvider()]
    return build_providers(cfg, tier)


def _filter_new(items: list[NewsItem], seen: dict, now: datetime) -> list[NewsItem]:
    cutoff = now - timedelta(days=7)
    for k, v in list(seen.items()):
        try:
            if parse_iso(v) < cutoff:
                del seen[k]
        except (TypeError, ValueError):
            del seen[k]  # 壞日期值直接清掉，不讓過濾崩潰
    return [i for i in items if i.id not in seen]


def _session(now: datetime, prices: dict, tw_idx: list[str]) -> str:
    """時段標籤：台股盤中時段但 TW 指數日期不是今天 → 國定假日休市。"""
    if tw_market_open(now):
        today = to_tw(now).strftime("%Y-%m-%d")
        tw_dates = [prices[s].index[-1].strftime("%Y-%m-%d") for s in tw_idx if s in prices and len(prices[s])]
        if tw_dates and max(tw_dates) < today:
            return "台股休市"
        return "台股盤中"
    return session_label(now)


def _freshness(symbols: list[str], prices: dict, us_idx: list[str], tw_idx: list[str]) -> tuple[list[str], list[str]]:
    """缺失與過期代號：最後 K 棒比該市場最新指數日期舊超過 4 天視為過期。"""
    missing = sorted(set(symbols) - set(prices))
    def _latest(idxs):
        ds = [prices[s].index[-1] for s in idxs if s in prices and len(prices[s])]
        return max(ds) if ds else None
    ref = {"tw": _latest(tw_idx), "us": _latest(us_idx)}
    stale = []
    for s, df in prices.items():
        if not len(df):
            continue
        market = "tw" if s in tw_idx or s.endswith((".TW", ".TWO")) else "us"
        r = ref[market]
        if r is not None and (r - df.index[-1]).days > 4:
            stale.append(f"{s}（{df.index[-1].strftime('%Y-%m-%d')}）")
    return missing, sorted(stale)


def run_hourly(cfg: Config, store: Store, *, now: datetime | None = None, demo: bool = False,
               force_deep: bool = False, mock_ai: bool = False) -> dict:
    now = now or utcnow()
    now_tw = to_tw(now)
    index = ThemeIndex(cfg)
    budget = Budget(cfg, store.load_state("budget", {"months": {}}), now)

    def on_usage(u) -> None:
        """用量即時入帳並落盤：中途崩潰也不會少算花費或重複付費。"""
        budget.add(u)
        store.save_state("budget", budget.state())

    # 狀態先全部載入，finally 保證落盤（崩潰時已付費的用量與 seen 不遺失）
    seen = store.load_state("news_seen")
    recent = store.load_state("events_recent", {"items": []})["items"]
    kw_state = store.load_state("keywords", {"hourly": {}, "themes_of": {}})
    th_state = store.load_state("themes", {"hourly": {}})
    deep_state = store.load_state("deep")
    pred_state = store.load_state("predictions", {"items": []})
    alert_state = store.load_state("alerts", {"items": []})
    fresh: list = []
    do_deep = False
    price_demo = news_demo = False
    fast = MockProvider()

    def persist() -> None:
        store.save_state("news_seen", seen)
        store.save_state("events_recent", {"items": recent})
        store.save_state("keywords", kw_state)
        store.save_state("themes", th_state)
        store.save_state("deep", deep_state)
        store.save_state("predictions", pred_state)
        store.save_state("alerts", alert_state)
        store.save_state("budget", budget.state())

    try:
        # ---------- 1. 股價 ----------
        names = {**index.symbol_names, **cfg.index_names}
        us_idx = list(cfg.get("markets.us.indices", {}))
        tw_idx = list(cfg.get("markets.tw.indices", {}))
        macro_syms = list(cfg.get("markets.macro", {}))
        symbols = us_idx + tw_idx + macro_syms + cfg.watchlist_symbols + index.all_symbols()
        prices, price_demo = load_prices(symbols, demo=demo, store=store)
        missing_symbols, stale_symbols = _freshness(symbols, prices, us_idx, tw_idx)
        session = _session(now, prices, tw_idx)

        # ---------- 2. 新聞 ----------
        sources: dict[str, str] = {}
        if demo:
            raw_news, news_demo = demo_news(now), True
        else:
            raw_news, sources = collect_news(cfg, now)
            news_demo = False
            if not raw_news and sources and all(v.startswith("error") for v in sources.values()):
                log.warning("所有新聞來源都失敗，改用示範新聞")
                raw_news, news_demo = demo_news(now), True
        new_items = _filter_new(raw_news, seen, now)
        new_items.sort(key=lambda n: relevance(n, index), reverse=True)
        new_items = new_items[: int(cfg.get("ai.max_news_per_hour", 120))]

        # ---------- 3. AI 抽取（fast provider failover） ----------
        batch_size = int(cfg.get("ai.news_batch_size", 20))
        events_new: list = []
        for p in _providers(cfg, budget, "fast", mock_ai):
            events_new, _u, ai_used = extract(
                p, new_items, index, batch_size,
                on_usage=on_usage, budget_ok=lambda: budget.allow("fast"),
            )
            fast = p
            if ai_used or p.is_mock:
                break
            log.warning("%s 抽取全數失敗，改試下一家 fast provider", p.name)
        for n in new_items:
            seen[n.id] = iso(now)

        cutoff = iso(now - timedelta(hours=48))
        new_ids = {x["id"] for x in events_new}
        recent = [e for e in recent if e.get("published", "") >= cutoff and e["id"] not in new_ids]
        recent = sorted(events_new + recent, key=lambda e: e.get("published", ""), reverse=True)[:500]
        events_24h = [e for e in recent if e.get("published", "") >= iso(now - timedelta(hours=24))]

        # ---------- 4. 關鍵字與主題情緒 ----------
        kw_state = update_keyword_state(kw_state, now, events_new)
        th_state = update_theme_state(th_state, now, events_new)
        keywords = keyword_heat(kw_state, now)
        theme_stats = theme_sentiment(th_state, now)
        for t_ in index.themes:
            theme_stats.setdefault(t_, {"news_24h": 0, "sentiment": 0.0, "daily": [None] * 7})

        # ---------- 5. 技術面（快照算一次共用） ----------
        snap_cache: dict[str, dict] = {}

        def get_snaps(syms: list[str]) -> list[dict]:
            todo = [s for s in syms if s not in snap_cache]
            for s in snapshots(prices, names, todo):
                snap_cache[s["symbol"]] = s
            return [snap_cache[s] for s in syms if s in snap_cache]

        idx_snaps = get_snaps(us_idx + tw_idx)
        macro_snaps = get_snaps(macro_syms)
        watch_snaps = get_snaps(cfg.watchlist_symbols)
        theme_snaps = {s["symbol"]: s for s in get_snaps(index.all_symbols())}

        # ---------- 6. 歷史類比 ----------
        history = store.load_output("history")
        analogs = []
        if history.get("events"):
            for e in sorted(events_24h, key=lambda e: -e.get("importance", 0))[:8]:
                if e.get("importance", 0) >= 3:
                    m = find_analogs(history, e)
                    if m:
                        analogs.append({"news_id": e["id"], "title": e.get("ai_summary") or e["title"], "matches": m})

        # ---------- 7. 每小時報告（failover） ----------
        ctx_raw = {"indices": idx_snaps, "watchlist": watch_snaps, "events": events_24h, "themes": theme_stats, "analogs": analogs}
        ctx_ai = build_context(
            now_tw=now_tw.strftime("%Y-%m-%d %H:%M"), session=session, indices=idx_snaps,
            macro=macro_snaps, watchlist=watch_snaps, themes=theme_stats, index=index, keywords=keywords,
            events=events_24h, analogs=analogs, category_stats=history.get("category_stats", []),
        )
        report = None
        for p in _providers(cfg, budget, "fast", mock_ai):
            r, u = make_report(p, ctx_ai, ctx_raw, index, deep=False)
            for x in u:
                on_usage(x)
            report = r
            fast = p
            if not r.get("fallback"):
                break
            log.warning("%s 每小時報告降級，改試下一家 fast provider", p.name)

        # ---------- 8. 深度分析（三家平行，主執行緒入帳） ----------
        deep_hours = [int(h) for h in cfg.get("schedule.deep_analysis_hours", [8, 22])]
        hk_tw = now_tw.strftime("%Y-%m-%dT%H")
        do_deep = force_deep or (now_tw.hour in deep_hours and deep_state.get("last_hour") != hk_tw)
        if do_deep:
            reports: dict = {}
            providers = []
            for p in _providers(cfg, budget, "deep", mock_ai):
                if budget.allow("deep"):
                    providers.append(p)
                else:
                    log.warning("預算達深度分析上限，略過 %s", p.name)
            with ThreadPoolExecutor(max_workers=max(1, len(providers))) as ex:
                futures = {ex.submit(make_report, p, ctx_ai, ctx_raw, index, True): p for p in providers}
                for fut in as_completed(futures):
                    p = futures[fut]
                    r, u = fut.result()
                    for x in u:
                        on_usage(x)
                    reports[p.name] = r
            # 依 provider 原順序記錄預測（歸屬用 p.name，不用降級報告的 by）
            for p in providers:
                predictions.record(pred_state, p.name, iso(now), reports[p.name].get("predictions", []), prices, now=now)
            deep_state = {"last_hour": hk_tw, "generated_at": iso(now), "reports": reports, "consensus": consensus(reports)}

        # ---------- 9. 準確率 ----------
        predictions.evaluate(pred_state, prices, now=now)
        accuracy = predictions.summary(pred_state)

        # ---------- 10. 警示 ----------
        new_alerts = alerts_mod.build_alerts(
            cfg, now, events=events_new, watchlist=watch_snaps, indices=idx_snaps, keywords=keywords,
            reports={"hourly": report, **(deep_state.get("reports", {}) if do_deep else {})},
        )
        all_alerts, fresh = alerts_mod.merge_alerts(alert_state, new_alerts, now)

        # ---------- 11. 先存 state、再寫 latest（崩潰時 App 讀到的是上一份完整資料） ----------
        latest = assemble_latest(
            cfg, index, now=now, report=report, deep_state=deep_state, idx_snaps=idx_snaps, macro_snaps=macro_snaps,
            watch_snaps=watch_snaps, theme_snaps=theme_snaps, theme_stats=theme_stats, keywords=keywords,
            events=recent, analogs=analogs, alerts=all_alerts, accuracy=accuracy, budget=budget.summary(),
            session=session,
            mode={
                "demo_prices": price_demo, "demo_news": news_demo, "fast_ai": fast.name,
                "deep_ai": list(deep_state.get("reports", {}).keys()), "deep_ran": do_deep, "sources": sources,
                "missing_symbols": missing_symbols, "stale_symbols": stale_symbols,
            },
        )
        persist()
        store.save_output("latest", latest)
        return {
            "news_new": len(new_items), "events_24h": len(events_24h), "deep_ran": do_deep,
            "fresh_alerts": len(fresh), "ai": fast.name, "spent_twd": round(budget.spent_twd, 2),
            "demo_prices": price_demo, "demo_news": news_demo,
            "missing_symbols": missing_symbols, "stale_symbols": stale_symbols,
        }
    finally:
        persist()


def assemble_latest(cfg, index: ThemeIndex, *, now, report, deep_state, idx_snaps, macro_snaps, watch_snaps,
                    theme_snaps, theme_stats, keywords, events, analogs, alerts, accuracy, budget, mode,
                    session: str | None = None) -> dict:
    now_tw = to_tw(now)
    rep_theme = {t["id"]: t for t in report.get("themes", [])}
    rep_stock = {s["symbol"]: s for s in report.get("stocks", [])}
    cons = deep_state.get("consensus", {})

    generated_at = iso(now)
    generated_at_tw = now_tw.strftime("%Y-%m-%d %H:%M")

    def market(key: str, label: str, syms: list[str]) -> dict:
        v = report.get(key, {})
        indices = [s for s in idx_snaps if s["symbol"] in syms]
        # 大盤卡片的最後更新時間 = 該市場最新一筆指數的交易日期
        price_dates = [s.get("updated_at") or s.get("date", "") for s in indices]
        return {
            "name": label, "stance": v.get("stance", "neutral"), "stance_zh": STANCE_ZH.get(v.get("stance"), "中性"),
            "confidence": v.get("confidence", 0), "summary": v.get("summary", ""),
            "drivers": v.get("drivers", []), "risks": v.get("risks", []),
            "indices": indices,
            "updated_at": max(price_dates) if price_dates else generated_at,
            "consensus": cons.get(key),
        }

    # 每個主題的最後更新時間 = 最新一則相關新聞的發布時間（沒有新聞時用本次產生時間）
    theme_updated: dict[str, str] = {}
    for e in events:
        for tid in e.get("themes", []):
            pub = e.get("published", "")
            if pub and pub > theme_updated.get(tid, ""):
                theme_updated[tid] = pub

    themes = []
    for tid, t in index.themes.items():
        st = theme_stats.get(tid, {})
        r = rep_theme.get(tid, {})
        stance = r.get("stance") or ("bullish" if st.get("sentiment", 0) > 0.25 else "bearish" if st.get("sentiment", 0) < -0.25 else "neutral")
        if stance not in STANCE_ZH:
            stance = "neutral"
        themes.append({
            "id": tid, "name": t.get("name", tid), "stance": stance, "stance_zh": STANCE_ZH[stance],
            "reason": r.get("reason", "近 24 小時沒有相關新聞" if not st.get("news_24h") else ""),
            "news_24h": st.get("news_24h", 0), "sentiment": st.get("sentiment", 0.0),
            "sentiment_daily": st.get("daily", []), "drivers": t.get("drivers", []),
            "keywords": t.get("keywords", [])[:12],
            "updated_at": theme_updated.get(tid, generated_at),
            "stocks": [
                {k: theme_snaps[s].get(k) for k in ("symbol", "name", "close", "change_pct", "change_5d_pct", "trend", "date", "updated_at")}
                for s in index.theme_symbols(tid) if s in theme_snaps
            ],
        })
    themes.sort(key=lambda x: (x["news_24h"], abs(x["sentiment"])), reverse=True)

    watch = []
    theme_of: dict[str, list[str]] = {}
    for tid in index.themes:
        for s in index.theme_symbols(tid):
            theme_of.setdefault(s, []).append(tid)
    for s in watch_snaps:
        r = rep_stock.get(s["symbol"], {})
        stance = r.get("stance", "neutral")
        if stance not in STANCE_ZH:
            stance = "neutral"
        rel_themes = theme_of.get(s["symbol"], [])
        rel_news = [e["id"] for e in events if s["symbol"] in e.get("tickers", [])][:5]
        if len(rel_news) < 5:
            rel_news += [e["id"] for e in events if set(rel_themes) & set(e.get("themes", [])) and e["id"] not in rel_news][: 5 - len(rel_news)]
        watch.append({**s, "stance": stance, "stance_zh": STANCE_ZH[stance], "reason": r.get("reason", ""),
                      "themes": rel_themes, "news": rel_news, "consensus": cons.get(s["symbol"])})

    news = []
    for e in events[:80]:
        news.append({k: e.get(k) for k in (
            "id", "title", "ai_summary", "url", "source", "published", "sentiment", "importance",
            "event_type", "themes", "macro_factors", "tickers", "keywords", "region", "analyzed_by")})
        news[-1]["event_type_zh"] = EVENT_TYPES.get(e.get("event_type"), "其他")

    deep = None
    if deep_state.get("reports"):
        deep = {
            "generated_at": deep_state["generated_at"],
            "updated_at": deep_state["generated_at"],
            "providers": {
                name: {k: r.get(k) for k in ("headline", "us", "tw", "outlook", "historical_view", "predictions", "model", "by", "fallback")}
                for name, r in deep_state["reports"].items()
            },
            "consensus": cons,
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at,
        "generated_at_tw": generated_at_tw,
        # 最後更新時間（與 generated_at 同一時刻；新欄位，舊欄位保留相容）
        "updated_at": generated_at,
        "updated_at_tw": generated_at_tw,
        "session": session or session_label(now),
        "mode": mode,
        "headline": report.get("headline", ""),
        "report_by": report.get("by"),
        "markets": {
            "us": market("us", "美股", list(cfg.get("markets.us.indices", {}))),
            "tw": market("tw", "台股", list(cfg.get("markets.tw.indices", {}))),
        },
        "macro": macro_snaps,
        "keywords": [{**k, "updated_at": generated_at} for k in keywords],
        "themes": themes,
        "watchlist": watch,
        "news": news,
        "analogs": analogs,
        "deep": deep,
        "alerts": alerts[:50],
        "accuracy": accuracy,
        "budget": budget,
        "disclaimer": "本內容由程式與 AI 自動產生，僅供研究參考，不構成任何投資建議。",
    }


def run_build_history(cfg: Config, store: Store, *, demo: bool = False, mock_ai: bool = False) -> dict:
    now = utcnow()
    budget = Budget(cfg, store.load_state("budget"), now)
    provider = _providers(cfg, budget, "deep", mock_ai)[0]
    syms = list(dict.fromkeys(cfg.get("history.indices", []) + cfg.get("history.context", []) + cfg.watchlist_symbols))
    prices, is_demo = load_prices(syms, start=cfg.get("history.start", "2006-01-01"), demo=demo)
    cache = store.load_state("history_annotations")
    history, usages = build_history(cfg, prices, provider, cache, is_demo)
    for u in usages:
        budget.add(u)
    history["generated_at"] = iso(now)
    history["updated_at"] = history["generated_at"]
    history["annotated_by"] = provider.name
    store.save_output("history", history)
    store.save_state("history_annotations", cache)
    store.save_state("budget", budget.state())
    return {
        "events": len(history["events"]),
        "detected": sum(1 for e in history["events"] if e["source"] == "detected"),
        "annotated": len(cache), "demo": is_demo, "ai": provider.name, "spent_twd": round(budget.spent_twd, 2),
    }
