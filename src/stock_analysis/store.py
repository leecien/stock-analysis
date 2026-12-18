"""狀態（state）與輸出（public）JSON 檔案存取。

state/   ：每次執行之間要保留的資料（看過的新聞、關鍵字統計、預測紀錄、花費）
public/  ：給手機 App 讀取的結果（latest.json、history.json）
"""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def _shape_ok(data: Any, default: Any) -> bool:
    """形狀驗證：頂層型別要與 default 一致；dict 的每個鍵型別要與 default 對應鍵一致。"""
    if isinstance(default, dict):
        if not isinstance(data, dict):
            return False
        for k, dv in default.items():
            if k in data and not isinstance(data[k], type(dv)):
                # int/float 互通
                if isinstance(dv, (int, float)) and isinstance(data[k], (int, float)):
                    continue
                return False
        return True
    if isinstance(default, list):
        return isinstance(data, list)
    return isinstance(data, type(default))


class Store:
    def __init__(self, state_dir: Path, out_dir: Path):
        self.state_dir = Path(state_dir)
        self.out_dir = Path(out_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _read(path: Path, default: Any) -> Any:
        if not path.exists():
            return copy.deepcopy(default)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            Store._quarantine(path, f"JSON 損壞（{e}）")
            return copy.deepcopy(default)
        if not _shape_ok(data, default):
            Store._quarantine(path, "形狀與預期不符")
            return copy.deepcopy(default)
        return data

    @staticmethod
    def _quarantine(path: Path, reason: str) -> None:
        """壞檔改名隔離（保留證據、不讓它每小時重複崩潰或靜默重置預算）。"""
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        dest = path.with_name(f"{path.stem}.corrupt-{ts}.json")
        try:
            os.replace(path, dest)
            log.warning("state 檔案 %s %s，已隔離為 %s 並以預設值啟動", path.name, reason, dest.name)
        except OSError as e:
            log.warning("state 檔案 %s %s，但隔離失敗：%s", path.name, reason, e)

    @staticmethod
    def _write(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"), default=str)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)

    def load_state(self, name: str, default: Any = None) -> Any:
        return self._read(self.state_dir / f"{name}.json", {} if default is None else default)

    def save_state(self, name: str, data: Any) -> None:
        self._write(self.state_dir / f"{name}.json", data)

    def load_output(self, name: str, default: Any = None) -> Any:
        return self._read(self.out_dir / f"{name}.json", {} if default is None else default)

    def save_output(self, name: str, data: Any) -> None:
        self._write(self.out_dir / f"{name}.json", data)
