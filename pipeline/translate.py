"""步驟 3：把字幕翻成目標語言，存成 work/translated.json。

有設定 ANTHROPIC_API_KEY 就用 Claude（看得到整支影片的上下文，口語比較自然）；
沒設定或呼叫失敗時退回免金鑰的 Google 翻譯端點，逐句翻。
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request

from .common import LANGS, track_langs, UserError, read_json, write_json

CLAUDE_MODEL = "claude-opus-5-5"
CHUNK = 200
GOOGLE_BATCH_CHARS = 1200

SYSTEM = """You translate subtitles for short social-media videos (Instagram Reels).

You receive a JSON array of subtitle cues in the order they are spoken. Each cue has an id and \
the text recognised by speech-to-text, so it may contain recognition mistakes, and one spoken \
sentence is often split across several consecutive cues.

Translate every cue into {target}. The result is burned onto the video and read at speaking \
pace, so write the way a native speaker would caption this video: natural, colloquial and \
concise, matching the speaker's tone. Read the whole list first so you can use context to fix \
obvious recognition mistakes and keep names and terms consistent.

Return exactly one translation per cue, with the same ids. Never merge, drop or reorder cues: \
each translation is shown during its own cue's time span, so when a sentence spans several \
cues, spread its translation across them in the order the content is spoken. Keep brand names, \
product names and @handles as they are. Return only the translated text for each cue, without \
notes or the original text."""

SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["id", "text"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["translations"],
    "additionalProperties": False,
}


def translate_claude(texts: list[str], target: str) -> list[str | None]:
    """回傳與 texts 等長的清單；模型漏掉的句子是 None，由呼叫端補翻。"""
    import anthropic

    client = anthropic.Anthropic()
    out: list[str | None] = [None] * len(texts)
    for offset in range(0, len(texts), CHUNK):
        cues = [{"id": offset + i, "text": t} for i, t in enumerate(texts[offset : offset + CHUNK])]
        # Opus 5.5 的安全分類器偶爾會誤擋；fallbacks 讓 API 自動改用備援模型重跑同一個請求
        response = client.beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM.format(target=LANGS[target]["name"]),
            messages=[{"role": "user", "content": json.dumps(cues, ensure_ascii=False)}],
            output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
        )
        if response.stop_reason in ("refusal", "max_tokens"):
            raise RuntimeError(f"Claude stopped early: {response.stop_reason}")
        text = next(b.text for b in response.content if b.type == "text")
        for item in json.loads(text)["translations"]:
            if 0 <= item["id"] < len(out) and item["text"].strip():
                out[item["id"]] = item["text"].strip()
    return out


def google_request(text: str, target: str) -> str:
    query = urllib.parse.urlencode({"client": "gtx", "sl": "auto", "tl": target, "dt": "t", "q": text})
    url = "https://translate.googleapis.com/translate_a/single?" + query
    last = None
    for delay in (2, 5, 15, 30, 0):  # 被限流通常幾十秒內會解除，等久一點再放棄
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
            return "".join(part[0] for part in data[0] if part and part[0])
        except Exception as e:  # 429 或暫時性網路錯誤：退避後重試
            last = e
            print(f"google translate: {type(e).__name__} {getattr(e, 'code', '')} {str(e)[:120]}", flush=True)
            time.sleep(delay)
    raise UserError(f"翻譯服務暫時無法使用，請稍後再試。（{type(last).__name__} {getattr(last, 'code', '')}）".replace(" ）", "）"))


def translate_google(texts: list[str], target: str) -> list[str]:
    """多句用換行串成一個請求（請求太多會被限流）；回來的行數對不上時才逐句重翻。"""
    out: list[str] = []
    batch: list[str] = []

    def flush() -> None:
        if not batch:
            return
        lines = [l.strip() for l in google_request("\n".join(batch), target).split("\n")]
        if len(lines) != len(batch) or not all(lines):
            lines = [google_request(t, target).strip() for t in batch]
        out.extend(lines)
        batch.clear()

    for text in texts:
        text = " ".join(text.split())
        if batch and sum(len(t) + 1 for t in batch) + len(text) > GOOGLE_BATCH_CHARS:
            flush()
        batch.append(text)
    flush()
    return out


def to_traditional(text: str) -> str:
    """簡體轉台灣用的繁體字（只換字，不改用詞）；「臺」照台灣一般寫法用「台」。"""
    global _converter
    if _converter is None:
        from opencc import OpenCC

        _converter = OpenCC("s2tw")
    return _converter.convert(text).replace("臺", "台")


_converter = None


def translate_to(texts: list[str], source: str, target: str) -> tuple[list[str], str]:
    """把整支影片的句子翻成 target，回傳（譯文, 用了哪個翻譯引擎）。"""
    if source == target.split("-")[0]:
        # 原文就是目標語言，直接上字幕。中文要另外轉成繁體：語音辨識有時會寫出簡體，而翻譯服務不會幫忙轉。
        return [to_traditional(t) for t in texts] if target == "zh-TW" else texts, "none"
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            partial = translate_claude(texts, target)
            missing = [i for i, t in enumerate(partial) if t is None]
            for i, t in zip(missing, translate_google([texts[i] for i in missing], target)):
                partial[i] = t
            return partial, "claude"
        except UserError:
            raise
        except Exception as e:
            print(f"Claude 翻譯失敗，改用 Google 翻譯：{type(e).__name__}: {e}")
    return translate_google(texts, target), "google"


def main() -> None:
    target = os.environ.get("TARGET_LANG", "ko")
    if target not in LANGS:
        raise UserError(f"不支援的字幕語言：{target}")
    data = read_json("segments.json")
    cues = data["cues"]
    texts = [c["text"] for c in cues]
    source = data.get("language", "")

    # 燒進影片的語言一定要翻成功；觀看頁面多出來的語言翻不成就略過，不讓整支影片失敗
    done: dict[str, list[str]] = {}
    engines: dict[str, str] = {}
    for lang in track_langs(target):
        try:
            done[lang], engines[lang] = translate_to(texts, source, lang)
        except UserError as e:
            if lang == target:
                raise
            print(f"skipped {lang} subtitles: {e}", flush=True)

    for i, cue in enumerate(cues):
        cue["translations"] = {lang: lines[i] or cue["text"] for lang, lines in done.items()}
        cue["translation"] = cue["translations"][target]
    write_json("translated.json", {**data, "target": target, "engine": engines[target], "tracks": list(done), "cues": cues})
    print(f"translated {len(cues)} cues into {', '.join(f'{lang} ({engines[lang]})' for lang in done)}")
