"""最後一步（成功或失敗都會跑）：把要交給前端的檔案集中到 out/，並寫出 meta.json。"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .common import WORK

OUT = Path(os.environ.get("OUT_DIR", "out"))


def load(name: str) -> dict:
    path = WORK / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    error = load("error.json")
    translated = load("translated.json")
    source = load("source.json")
    output = WORK / "output.mp4"
    ok = output.exists() and not error

    files = {}
    if ok:
        shutil.copy(output, OUT / "output.mp4")
        files["video"] = "output.mp4"
        for srt in sorted(WORK.glob("subtitles.*.srt")):
            shutil.copy(srt, OUT / srt.name)
            files["original_srt" if srt.name == "subtitles.original.srt" else "srt"] = srt.name

    meta = {
        "job_id": os.environ.get("JOB_ID", ""),
        "status": "ok" if ok else "failed",
        "error": None if ok else (error or {"stage": "unknown", "message": "處理失敗，請到 Actions 記錄查看原因。"}),
        "source": source,
        "source_language": translated.get("language"),
        "target_language": translated.get("target") or os.environ.get("TARGET_LANG"),
        "engine": translated.get("engine"),
        "cue_count": len(translated.get("cues", [])),
        "files": files,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in meta.items() if k != "source"}, ensure_ascii=False))
