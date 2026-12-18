"""後端強化測試：AI 異常回傳、預測已完成 K 棒、state 隔離、預算保守計費等。"""

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from stock_analysis import predictions
from stock_analysis.ai.base import AIError, AIProvider, Usage
from stock_analysis.alerts import build_alerts, merge_alerts
from stock_analysis.analysis import _validate_report, make_report
from stock_analysis.backtest import sma_crossover
from stock_analysis.budget import Budget
from stock_analysis.config import Config, ConfigError, validate_config
from stock_analysis.data import load_prices
from stock_analysis.extract import _count_hits, extract, rule_extract
from stock_analysis.history import find_analogs
from stock_analysis.indicators import rsi
from stock_analysis.news import NewsItem, dedupe
from stock_analysis.store import Store
from stock_analysis.themes import ThemeIndex


class _BadProvider(AIProvider):
    """回傳形狀異常的 AI 回應（型別錯誤、缺欄位、白名單外的值）。"""

    name = "badai"

    def model_for(self, tier):
        return "bad-model"

    def generate_json(self, **kw):
        schema = kw["schema"]
        if "items" in schema.get("properties", {}):
            return {"items": {"not": "a list"}}, Usage(provider=self.name, model="bad-model", input_tokens=10)
        return (
            {"tw": {"stance": "positive", "confidence": "high"}, "predictions": [{"target": "^GSPC", "confidence": "x"}]},
            Usage(provider=self.name, model="bad-model", input_tokens=10),
        )


def _news(n=3):
    now = datetime(2026, 12, 18, 9, tzinfo=timezone.utc)
    return [
        NewsItem(title=f"台積電新聞 {i}", url="https://example.com", source="測試",
                 published=now.isoformat().replace("+00:00", "Z"))
        for i in range(n)
    ]


def test_ai_bad_payload_extract_does_not_crash(cfg):
    index = ThemeIndex(cfg)
    results, usages, ai_used = extract(_BadProvider(), _news(), index, 20)
    assert len(results) == 3  # items 是 dict → 整批降級規則式，不崩潰
    assert ai_used is True  # 呼叫本身成功（回傳形狀壞但有降級路徑）


def test_ai_bad_payload_report_validated(cfg):
    index = ThemeIndex(cfg)
    out = _validate_report(
        {"tw": {"stance": "positive", "confidence": "high"}, "predictions": [{"target": "^GSPC", "confidence": "x"}]},
        index, "badai", "bad-model",
    )
    assert out["us"]["stance"] == "neutral"  # 缺 us → 預設中性
    assert out["tw"]["stance"] == "neutral"  # "positive" 不在白名單
    assert out["tw"]["confidence"] == 50  # "high" 轉換失敗 → 預設
    assert out["predictions"][0]["confidence"] == 50


def test_make_report_fallback_attributed_to_provider(cfg):
    index = ThemeIndex(cfg)
    ctx_raw = {"indices": [], "watchlist": [], "events": [], "themes": {}, "analogs": []}

    class _Fail(AIProvider):
        name = "claude"

        def model_for(self, tier):
            return "m1"

        def generate_json(self, **kw):
            raise AIError("boom", usage=Usage(provider="claude", model="m1", input_tokens=5))

    r, u = make_report(_Fail(), {}, ctx_raw, index, deep=True)
    assert r["by"] == "claude" and r["fallback"] is True  # 不記到 mock 頭上
    assert len(u) == 1  # 失敗但已產生的用量照樣回傳入帳


def test_extract_budget_ok_stops_ai(cfg):
    index = ThemeIndex(cfg)
    calls = []

    class _Counting(AIProvider):
        name = "counter"

        def model_for(self, tier):
            return "m"

        def generate_json(self, **kw):
            calls.append(1)
            return {"items": []}, Usage(provider=self.name, model="m")

    results, _, ai_used = extract(_Counting(), _news(5), index, 2, budget_ok=lambda: False)
    assert calls == [] and ai_used is False and len(results) == 5


def _df(vals, start="2026-12-14"):
    return pd.DataFrame({"Close": vals}, index=pd.bdate_range(start, periods=len(vals)))


def test_predictions_not_finalized_on_partial_bar():
    # 6 根 K 棒、最後一根是「今天」（美股時區），horizon 5 在最後一根到期也不應定案
    df = _df([100, 101, 102, 103, 104, 110])
    last = df.index[-1]
    now = datetime(last.year, last.month, last.day, 15, 0, tzinfo=timezone.utc)  # 美東上午盤中
    state = {"items": []}
    predictions.record(state, "claude", "2026-12-14T00:00:00Z",
                       [{"target": "^GSPC", "horizon_days": 1, "direction": "up", "confidence": 60}],
                       {"^GSPC": df}, now=now)
    # base 用最後一根已完成（倒數第二根）而非盤中價
    assert state["items"][0]["base_close"] == 104
    n = predictions.evaluate(state, {"^GSPC": df}, now=now)
    assert n == 0 and state["items"][0]["status"] == "pending"
    # 隔天（最後一根已完成）才定案
    n = predictions.evaluate(state, {"^GSPC": df}, now=now + timedelta(days=1))
    assert n == 1 and state["items"][0]["status"] in ("correct", "wrong")


def test_predictions_dedupe_and_keep_pending():
    df = _df([100, 101, 102, 103, 104, 105, 106])
    state = {"items": []}
    pred = [{"target": "^GSPC", "horizon_days": 5, "direction": "up", "confidence": 60}]
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert predictions.record(state, "claude", "t", pred, {"^GSPC": df}, now=now) == 1
    assert predictions.record(state, "claude", "t", pred, {"^GSPC": df}, now=now) == 0  # 去重
    # 截斷保留 pending
    state["items"] += [{"provider": "x", "target": "^GSPC", "horizon_days": 5, "base_date": "2020-01-01",
                         "status": "correct", "created_at": "2020"} for _ in range(2100)]
    predictions.evaluate(state, {"^GSPC": df}, now=now)
    assert any(i["status"] == "pending" for i in state["items"]) or len(state["items"]) <= 2001


def test_store_quarantines_corrupt_state(tmp_path):
    store = Store(tmp_path / "state", tmp_path / "out")
    (tmp_path / "state" / "budget.json").write_text("{not json", encoding="utf-8")
    data = store.load_state("budget", {"months": {}})
    assert data == {"months": {}}
    assert list((tmp_path / "state").glob("budget.corrupt-*.json"))
    # 形狀錯誤也隔離
    (tmp_path / "state" / "predictions.json").write_text('{"items": "nope"}', encoding="utf-8")
    assert store.load_state("predictions", {"items": []}) == {"items": []}
    assert list((tmp_path / "state").glob("predictions.corrupt-*.json"))


def test_budget_missing_pricing_conservative(cfg):
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    b = Budget(cfg, {"months": []}, now)  # months 型別錯誤不崩潰
    u = Usage(provider="claude", model="unknown-model", input_tokens=1_000_000, output_tokens=1_000_000)
    cost = b.cost_usd(u)
    assert cost > 0  # 用最高價保守計費，不是 0
    # 最高價是 claude-opus-5-5: input 4 + output 20 = 24
    assert cost == pytest.approx(24.0)
    assert b.cost_usd(Usage(provider="mock", model="rule-based", input_tokens=999)) == 0.0
    # cache_write_mult 可設定
    b.pricing["m"] = {"input": 1.0, "output": 0, "cache_write_mult": 2.0}
    assert b.cost_usd(Usage(provider="x", model="m", cache_write_tokens=1_000_000)) == pytest.approx(2.0)


def test_alerts_tw_day_dedupe(cfg):
    # 台灣 2026-12-19 00:30（UTC 12-18 16:30）與台灣 12-18 23:30（UTC 15:30）是不同台灣日
    kw = [{"keyword": "HBM", "ratio": 5.0, "count_24h": 10}]
    a1 = build_alerts(cfg, datetime(2026, 12, 18, 15, 30, tzinfo=timezone.utc),
                      events=[], watchlist=[], indices=[], keywords=kw, reports={})
    a2 = build_alerts(cfg, datetime(2026, 12, 18, 16, 30, tzinfo=timezone.utc),
                      events=[], watchlist=[], indices=[], keywords=kw, reports={})
    assert a1[0]["id"] != a2[0]["id"]  # 跨台灣午夜 → 不同日
    a3 = build_alerts(cfg, datetime(2026, 12, 18, 16, 45, tzinfo=timezone.utc),
                      events=[], watchlist=[], indices=[], keywords=kw, reports={})
    assert a2[0]["id"] == a3[0]["id"]  # 同台灣日 → 去重
    # merge 對缺 created_at 的舊警示防禦
    state = {"items": [{"id": "bad"}, {"id": "ok", "created_at": "2026-12-18T16:00:00Z"}]}
    items, fresh = merge_alerts(state, a2, datetime(2026, 12, 18, 17, tzinfo=timezone.utc))
    assert all("created_at" in i for i in items)


def test_sentiment_word_boundary(cfg):
    index = ThemeIndex(cfg)
    n = NewsItem(title="Warning: executive says toward growth", url="", source="t",
                 published="2026-12-18T00:00:00Z")
    out = rule_extract([n], index)[0]
    assert out["sentiment"] >= 0  # war⊂warning、cut⊂executive 不應誤判為負
    assert _count_hits("大漲", ["漲", "大漲"]) == 1  # 中文巢狀不重複計


def test_analogs_require_overlap():
    hist = {"events": [
        {"id": "same-cat", "date": "2020-01-01", "title": "某戰爭事件", "category": "war",
         "themes": [], "confidence": "high", "reactions": {}},
        {"id": "kw-hit", "date": "2021-01-01", "title": "AI 晶片大漲", "category": "technology",
         "themes": [], "confidence": "high", "reactions": {}},
        {"id": "said", "date": "2022-01-01", "title": "He said markets rose", "category": "market",
         "themes": [], "confidence": "high", "reactions": {}},
    ]}
    res = find_analogs(hist, {"event_type": "war", "themes": [], "keywords": ["AI"]})
    ids = [r["id"] for r in res]
    assert "same-cat" not in ids  # 同類別單獨不夠
    assert "kw-hit" in ids
    assert "said" not in ids  # "ai" 不命中 "said"


def test_config_validation_messages(cfg):
    bad = Config(root=cfg.root, settings={**cfg.settings, "ai": {**cfg.settings["ai"], "news_batch_size": 0}},
                 watchlist=[{"symbol": "2330.TW"}], themes=cfg.themes, macro_factors=cfg.macro_factors)
    with pytest.raises(ConfigError) as e:
        validate_config(bad)
    msg = str(e.value)
    assert "watchlist.yaml" in msg and "news_batch_size" in msg


def test_backtest_sell_tax_and_short_series():
    s = pd.Series([100.0] * 30 + [110.0] * 40, index=pd.bdate_range("2024-01-01", periods=70))
    no_tax = sma_crossover(s, tax=0.0)
    with_tax = sma_crossover(s, tax=0.003)
    assert with_tax.total_return <= no_tax.total_return
    assert "買入與賣出各算一次" in no_tax.summary()
    with pytest.raises(ValueError):
        sma_crossover(s.iloc[:10])


def test_news_dedupe_keeps_longest_summary():
    a = NewsItem(title="台積電法說會", url="1", source="A", published="2026-12-18T01:00:00Z", summary="短")
    b = NewsItem(title="台積電法說會", url="2", source="B", published="2026-12-18T02:00:00Z", summary="比較長的摘要內容")
    out = dedupe([a, b])
    assert len(out) == 1 and out[0].summary == "比較長的摘要內容"


def test_rsi_flat_is_50():
    s = pd.Series([100.0] * 40)
    assert rsi(s).iloc[-1] == 50.0


def test_price_cache_incremental(tmp_path):
    store = Store(tmp_path / "state", tmp_path / "out")
    calls = []

    def fake_fetch(symbols, period=None, start=None):
        calls.append((list(symbols), start))
        idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=300)
        return {s: pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 100.0, "Volume": 1}, index=idx)
                for s in symbols}

    data, is_demo = load_prices(["2330.TW"], store=store, fetcher=fake_fetch)
    assert not is_demo and len(data["2330.TW"]) == 260  # 快取截斷 260 根
    assert calls[0][1] is not None  # 用 start 日期抓
    assert (tmp_path / "state" / "prices_cache" / "2330.TW.json").exists()  # 每檔一個快取檔
    data2, _ = load_prices(["2330.TW"], store=store, fetcher=fake_fetch)
    # 第二次只抓最近 7 天（start 較新）
    assert calls[1][1] > calls[0][1]
    assert len(data2["2330.TW"]) == 260


def test_predictions_base_uses_today_close_after_market_close():
    from zoneinfo import ZoneInfo

    df = _df([100, 101, 102, 103, 104, 110])
    last = df.index[-1]
    pred = [{"target": "2330.TW", "horizon_days": 5, "direction": "up", "confidence": 60}]
    # 台股收盤後（台北 22:00）：當天 K 棒已完成，base 用當天收盤
    state = {"items": []}
    now_tw = datetime(last.year, last.month, last.day, 22, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    predictions.record(state, "claude", "t", pred, {"2330.TW": df}, now=now_tw)
    assert state["items"][0]["base_close"] == 110
    assert state["items"][0]["base_date"] == last.strftime("%Y-%m-%d")
    # 台股盤中（台北 11:00）：仍退一根
    state2 = {"items": []}
    now_mid = datetime(last.year, last.month, last.day, 11, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    predictions.record(state2, "claude", "t", pred, {"2330.TW": df}, now=now_mid)
    assert state2["items"][0]["base_close"] == 104


def test_predictions_base_uses_today_close_after_us_close():
    from zoneinfo import ZoneInfo

    df = _df([100, 101, 102, 103, 104, 110])
    last = df.index[-1]
    pred = [{"target": "^GSPC", "horizon_days": 5, "direction": "up", "confidence": 60}]
    state = {"items": []}
    now_ny = datetime(last.year, last.month, last.day, 19, 0, tzinfo=ZoneInfo("America/New_York"))
    predictions.record(state, "claude", "t", pred, {"^GSPC": df}, now=now_ny)
    assert state["items"][0]["base_close"] == 110
    assert state["items"][0]["base_date"] == last.strftime("%Y-%m-%d")


def _bars(idx, closes):
    return pd.DataFrame(
        {"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": 1}, index=idx
    )


def test_price_cache_split_triggers_full_refetch(tmp_path):
    store = Store(tmp_path / "state", tmp_path / "out")
    calls = []
    full_calls = {"n": 0}

    def fake_fetch(symbols, period=None, start=None):
        calls.append(start)
        today = pd.Timestamp.today().normalize()
        is_full = (today - pd.Timestamp(start)).days > 30
        if is_full:
            full_calls["n"] += 1
            close = 100.0 if full_calls["n"] == 1 else 50.0  # 第二次完整重抓已是調整後基準
            idx = pd.bdate_range(end=today, periods=300)
            return {s: _bars(idx, close) for s in symbols}
        # 7 天增量：1 拆 2 後整段調整為 50
        idx = pd.bdate_range(end=today, periods=5)
        return {s: _bars(idx, 50.0) for s in symbols}

    data, _ = load_prices(["2330.TW"], store=store, fetcher=fake_fetch)
    assert set(data["2330.TW"]["Close"]) == {100.0}
    data2, _ = load_prices(["2330.TW"], store=store, fetcher=fake_fetch)
    # 觸發 280 天重抓：共 3 次呼叫（280 → 7 → 280）
    assert len(calls) == 3 and calls[2] == calls[0] and calls[1] > calls[0]
    closes = data2["2330.TW"]["Close"]
    assert set(closes) == {50.0}  # 基準一致
    assert closes.pct_change().min() > -0.01  # 無 -50% 假跌幅


def test_price_cache_intraday_last_bar_no_refetch(tmp_path):
    store = Store(tmp_path / "state", tmp_path / "out")
    calls = []

    def fake_fetch(symbols, period=None, start=None):
        calls.append(start)
        today = pd.Timestamp.today().normalize()
        if (today - pd.Timestamp(start)).days > 30:
            idx = pd.bdate_range(end=today, periods=300)
            return {s: _bars(idx, 100.0) for s in symbols}
        # 盤中：重疊舊日期相同，只有最後一根（今天未完成）價格不同
        idx = pd.bdate_range(end=today, periods=5)
        return {s: _bars(idx, [100.0, 100.0, 100.0, 100.0, 90.0]) for s in symbols}

    load_prices(["2330.TW"], store=store, fetcher=fake_fetch)
    data2, _ = load_prices(["2330.TW"], store=store, fetcher=fake_fetch)
    assert len(calls) == 2  # 只抓 7 天增量，沒有完整重抓
    closes = data2["2330.TW"]["Close"]
    assert closes.iloc[-1] == 90.0 and closes.iloc[-2] == 100.0
