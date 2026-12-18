import json
from types import SimpleNamespace

from stock_analysis.ai.claude import ClaudeProvider
from stock_analysis.analysis import consensus, report_schema
from stock_analysis.pipeline import run_build_history, run_hourly
from stock_analysis.store import Store


def test_end_to_end_demo(cfg, tmp_path):
    st = Store(tmp_path / "state", tmp_path / "public")
    h = run_build_history(cfg, st, demo=True)
    assert h["events"] > 50 and h["ai"] == "mock"
    res = run_hourly(cfg, st, demo=True, force_deep=True)
    assert res["news_new"] > 0 and res["deep_ran"]
    latest = json.loads((tmp_path / "public" / "latest.json").read_text())
    assert latest["schema_version"] == 1
    assert latest["markets"]["us"]["indices"] and latest["markets"]["tw"]["indices"]
    assert len(latest["themes"]) == len(cfg.themes)
    assert len(latest["watchlist"]) == len(cfg.watchlist)
    assert latest["deep"]["providers"]["mock"]["predictions"]
    # 最後更新時間：頂層與各區塊都要有，且與 generated_at 一致 / 有來源
    assert latest["updated_at"] == latest["generated_at"]
    assert latest["updated_at_tw"] == latest["generated_at_tw"]
    assert latest["deep"]["updated_at"] == latest["deep"]["generated_at"]
    for mkt in latest["markets"].values():
        assert mkt["updated_at"] == max(s["date"] for s in mkt["indices"])
        assert all(s["updated_at"] == s["date"] for s in mkt["indices"])
    assert all(s["updated_at"] == s["date"] for s in latest["watchlist"])
    assert all(s["updated_at"] == s["date"] for s in latest["macro"])
    # 主題 updated_at = 最新一則相關新聞時間；沒有相關新聞時為 None（不可退回產生時間）
    for t in latest["themes"]:
        assert t["updated_at"] is None or isinstance(t["updated_at"], str)
        if t["news_24h"] > 0:
            assert t["updated_at"], t["id"]
        if t["updated_at"] is None:
            assert t["news_24h"] == 0, t["id"]
    assert all(s["updated_at"] == s["date"] for t in latest["themes"] for s in t["stocks"])
    assert all(k["updated_at"] == latest["updated_at"] for k in latest["keywords"])
    history = json.loads((tmp_path / "public" / "history.json").read_text())
    assert history["updated_at"] == history["generated_at"]
    # 第二次執行：同樣的新聞不會重複分析
    res2 = run_hourly(cfg, st, demo=True)
    assert res2["news_new"] == 0 and res2["events_24h"] == res["events_24h"]


def test_consensus():
    c = consensus({
        "claude": {"us": {"stance": "bullish"}, "tw": {"stance": "neutral"}, "stocks": [{"symbol": "NVDA", "stance": "bullish"}]},
        "gemini": {"us": {"stance": "bullish"}, "tw": {"stance": "bearish"}, "stocks": [{"symbol": "NVDA", "stance": "bearish"}]},
    })
    assert c["us"] == {"stance": "bullish", "agreement": 1.0, "votes": {"claude": "bullish", "gemini": "bullish"}, "tie": False}
    assert c["NVDA"]["agreement"] == 0.5
    # 平手時 stance 降為 neutral 並標記 tie，不能假裝是第一家的立場
    assert c["NVDA"]["stance"] == "neutral" and c["NVDA"]["tie"] is True


class _FakeMessages:
    def __init__(self, sink):
        self.sink = sink

    def create(self, **kw):
        self.sink.append(kw)
        usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=100, cache_creation_input_tokens=0)
        return SimpleNamespace(stop_reason="end_turn", usage=usage,
                               content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text='{"ok": true}')])


def test_claude_provider_request_shape(monkeypatch):
    import anthropic

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    calls = []
    p = ClaudeProvider({"env_key": "ANTHROPIC_API_KEY", "fast_model": "claude-haiku-5-5", "deep_model": "claude-sonnet-5-5"})
    p.client = SimpleNamespace(messages=_FakeMessages(calls), beta=SimpleNamespace(messages=_FakeMessages(calls)))
    schema = report_schema(False)
    data, u = p.generate_json(tier="fast", system="s", user="u", schema=schema)
    assert data == {"ok": True} and u.cache_read_tokens == 100
    assert calls[0]["model"] == "claude-haiku-5-5"
    assert calls[0]["output_config"]["format"]["schema"] == schema
    assert calls[0]["output_config"]["effort"] == "low"
    assert "betas" not in calls[0]
    p.generate_json(tier="deep", system="s", user="u", schema=schema)
    assert calls[1]["model"] == "claude-sonnet-5-5" and calls[1]["fallbacks"] == "default"
    assert anthropic  # SDK 已安裝


def test_openai_provider_request_shape(monkeypatch):
    from stock_analysis.ai.openai_provider import OpenAIProvider

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    calls = []

    class _Completions:
        def create(self, **kw):
            calls.append(kw)
            usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, prompt_tokens_details=SimpleNamespace(cached_tokens=40))
            msg = SimpleNamespace(content='{"ok": true}')
            return SimpleNamespace(usage=usage, choices=[SimpleNamespace(finish_reason="stop", message=msg)])

    p = OpenAIProvider({"env_key": "OPENAI_API_KEY", "deep_model": "gpt-5-mini", "deep_effort": "low"})
    p.client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions()))
    data, u = p.generate_json(tier="deep", system="s", user="u", schema=report_schema(True))
    assert data == {"ok": True}
    assert calls[0]["model"] == "gpt-5-mini" and calls[0]["reasoning_effort"] == "low"
    rf = calls[0]["response_format"]
    assert rf["type"] == "json_schema" and rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["schema"]["additionalProperties"] is False
    assert u.input_tokens == 60 and u.cache_read_tokens == 40 and u.output_tokens == 20


def test_deep_providers_skip_missing_keys(cfg, monkeypatch):
    from stock_analysis.ai import build_providers

    assert [p.name for p in build_providers(cfg, "deep")] == ["mock"]
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    assert [p.name for p in build_providers(cfg, "deep")] == ["openai"]
