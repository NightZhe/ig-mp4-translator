"""各步驟共用的小工具：工作目錄、狀態檔、對使用者顯示的錯誤。"""
from __future__ import annotations

import json
import os
import sys
import unicodedata
from pathlib import Path

WORK = Path(os.environ.get("WORK_DIR", "work"))

# 前端下拉選單與這裡要一致（docs/app.js 的 TARGET_LANGS）
LANGS = {
    "ko": {"name": "Korean", "label": "韓文", "font": "Noto Sans CJK KR"},
    "ja": {"name": "Japanese", "label": "日文", "font": "Noto Sans CJK JP"},
    "en": {"name": "English", "label": "英文", "font": "Noto Sans CJK TC"},
    "zh-TW": {"name": "Traditional Chinese (Taiwan)", "label": "繁體中文", "font": "Noto Sans CJK TC"},
}


class UserError(Exception):
    """要原樣顯示給使用者看的錯誤（繁體中文訊息）。"""


def read_json(name: str):
    return json.loads((WORK / name).read_text(encoding="utf-8"))


def write_json(name: str, data) -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def fail(stage: str, message: str) -> None:
    """記下錯誤（publish 步驟會放進 meta.json 給前端），然後讓這個步驟失敗。"""
    write_json("error.json", {"stage": stage, "message": message})
    print(f"::error title={stage}::{message}", file=sys.stderr)
    sys.exit(1)


def run_stage(stage: str, fn) -> None:
    try:
        fn()
    except UserError as e:
        fail(stage, str(e))
    except Exception as e:  # 非預期錯誤：訊息留給前端，完整 traceback 留在 Actions log
        import traceback

        traceback.print_exc()
        fail(stage, f"處理時發生未預期的錯誤：{type(e).__name__}: {e}"[:500])


def text_width(s: str) -> int:
    """螢幕寬度估算：全形（中日韓）算 2，其他算 1。"""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)
