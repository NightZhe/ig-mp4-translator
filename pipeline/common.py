"""各步驟共用的小工具：工作目錄、狀態檔、對使用者顯示的錯誤。"""
from __future__ import annotations

import json
import os
import sys
import unicodedata
from pathlib import Path

WORK = Path(os.environ.get("WORK_DIR", "work"))

# 前端的字幕語言選單由 /api/config 從這裡帶出
# native 是觀看頁面上給觀眾看的語言名稱（用該語言自己的寫法）
LANGS = {
    "ko": {"name": "Korean", "label": "韓文", "native": "한국어", "font": "Noto Sans CJK KR"},
    "ja": {"name": "Japanese", "label": "日文", "native": "日本語", "font": "Noto Sans CJK JP"},
    "en": {"name": "English", "label": "英文", "native": "English", "font": "Noto Sans CJK TC"},
    "zh-TW": {"name": "Traditional Chinese (Taiwan)", "label": "繁體中文", "native": "中文", "font": "Noto Sans CJK TC"},
}

# 觀看頁面一律提供這幾種字幕讓觀眾切換（另外加上使用者選來燒進影片的那一種）
WATCH_LANGS = ("zh-TW", "ko")


def track_langs(target: str) -> list[str]:
    """這支影片要準備哪些語言的字幕：燒進影片的那一種排第一，其餘是觀看頁面用的。"""
    return [target, *(lang for lang in WATCH_LANGS if lang != target)]


class UserError(Exception):
    """要原樣顯示給使用者看的錯誤（繁體中文訊息）。"""


def read_json(name: str):
    return json.loads((WORK / name).read_text(encoding="utf-8"))


def write_json(name: str, data) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def fail(stage: str, message: str) -> None:
    """記下錯誤（server.py 會讀出來顯示給使用者），然後讓這個步驟失敗。"""
    write_json("error.json", {"stage": stage, "message": message})
    print(f"[{stage}] failed: {message}", file=sys.stderr)
    sys.exit(1)


def run_stage(stage: str, fn) -> None:
    try:
        fn()
    except UserError as e:
        fail(stage, str(e))
    except Exception as e:  # 非預期錯誤：訊息留給前端，完整 traceback 留在服務記錄
        import traceback

        traceback.print_exc()
        fail(stage, f"處理時發生未預期的錯誤：{type(e).__name__}: {e}"[:500])


def text_width(s: str) -> int:
    """螢幕寬度估算：全形（中日韓）算 2，其他算 1。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)
