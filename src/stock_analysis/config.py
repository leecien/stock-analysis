"""讀取 config/ 底下的設定檔。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def find_root() -> Path:
    """找專案根目錄（含 config/settings.yaml）。可用環境變數 STOCK_ROOT 指定。"""
    env = os.environ.get("STOCK_ROOT")
    if env:
        return Path(env).resolve()
    for base in [Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[2]]:
        if (base / "config" / "settings.yaml").exists():
            return base
    raise FileNotFoundError("找不到 config/settings.yaml，請在專案目錄執行或設定 STOCK_ROOT")


def _load_yaml(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass
class Config:
    root: Path
    settings: dict
    watchlist: list[dict]
    themes: dict
    macro_factors: dict
    seed_events: list[dict] = field(default_factory=list)

    def get(self, dotted: str, default: Any = None) -> Any:
        """用 'ai.news_batch_size' 這種寫法取值。"""
        cur: Any = self.settings
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    @property
    def index_names(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for m in self.settings.get("markets", {}).values():
            if isinstance(m, dict) and "indices" in m:
                out.update(m["indices"])
        out.update(self.settings.get("markets", {}).get("macro", {}))
        return out

    @property
    def watchlist_symbols(self) -> list[str]:
        return [s["symbol"] for s in self.watchlist]


class ConfigError(ValueError):
    """設定檔有問題；訊息會指明檔案與鍵。"""


def validate_config(cfg: Config) -> None:
    """檢查設定結構，錯誤訊息指明檔案與鍵（不要讓 KeyError 噴到 pipeline 中段）。"""
    errs: list[str] = []
    for i, s in enumerate(cfg.watchlist):
        where = f"config/watchlist.yaml stocks[{i}]"
        if not isinstance(s, dict):
            errs.append(f"{where} 必須是物件")
            continue
        for k in ("symbol", "name"):
            if not s.get(k):
                errs.append(f"{where} 缺少必填欄位 {k}")
        if s.get("market") not in ("us", "tw"):
            errs.append(f"{where}.market 必須是 us 或 tw（現在是 {s.get('market')!r}）")
    for tid, t in cfg.themes.items():
        where = f"config/themes.yaml themes.{tid}"
        if not isinstance(t, dict):
            errs.append(f"{where} 必須是物件")
            continue
        if not t.get("name"):
            errs.append(f"{where} 缺少 name")
        if not isinstance(t.get("keywords", []), list):
            errs.append(f"{where}.keywords 必須是清單")
        if "tw" in t and not isinstance(t["tw"], dict):
            errs.append(f"{where}.tw 必須是物件（代號: 名稱）")
        if "us" in t and not isinstance(t["us"], list):
            errs.append(f"{where}.us 必須是代號清單")
    batch = cfg.get("ai.news_batch_size", 20)
    if not isinstance(batch, int) or isinstance(batch, bool) or batch < 1:
        errs.append(f"config/settings.yaml ai.news_batch_size 必須是 ≥1 的整數（現在是 {batch!r}）")
    pricing = cfg.get("ai.pricing", {}) or {}
    for name, conf in (cfg.get("ai.providers", {}) or {}).items():
        if name == "mock" or not isinstance(conf, dict):
            continue
        for tier in ("fast_model", "deep_model"):
            model = conf.get(tier)
            if model and model not in pricing:
                errs.append(
                    f"config/settings.yaml ai.providers.{name}.{tier} 的模型 {model!r} "
                    "沒有對應的 ai.pricing（花費會被保守高估，請補上價格）"
                )
    fwd = cfg.get("history.forward_days", [1, 5, 20, 60])
    if not isinstance(fwd, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in fwd):
        errs.append(f"config/settings.yaml history.forward_days 必須是整數清單（現在是 {fwd!r}）")
    if errs:
        raise ConfigError("設定有問題：\n- " + "\n- ".join(errs))


def load_config(root: Path | None = None) -> Config:
    root = Path(root) if root else find_root()
    settings = _load_yaml(root / "config" / "settings.yaml")
    watch = _load_yaml(root / "config" / "watchlist.yaml").get("stocks", [])
    themes_doc = _load_yaml(root / "config" / "themes.yaml")
    seed_path = root / "data" / "seed" / "major_events.yaml"
    seed = _load_yaml(seed_path).get("events", []) if seed_path.exists() else []
    for s in watch:
        if isinstance(s, dict) and s.get("symbol"):
            s["symbol"] = str(s["symbol"]).strip().upper()
            # market 未寫就依代號推導（.TW/.TWO 為台股，其餘美股）
            s.setdefault("market", "tw" if s["symbol"].endswith((".TW", ".TWO")) else "us")
    cfg = Config(
        root=root,
        settings=settings,
        watchlist=watch,
        themes=themes_doc.get("themes", {}),
        macro_factors=themes_doc.get("macro_factors", {}),
        seed_events=seed,
    )
    validate_config(cfg)
    return cfg
