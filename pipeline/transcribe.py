"""步驟 2：語音辨識（faster-whisper），切成適合當字幕的短句，存成 work/segments.json。"""
from __future__ import annotations

import os
import subprocess

from .common import WORK, UserError, text_width, write_json

MAX_WIDTH = 56  # 一句原文字幕的寬度上限（全形字算 2）
MAX_SECONDS = 6.5
MIN_SECONDS = 1.0
SAMPLE_RATE = 16000
BREAK_CHARS = "。！？!?…，,、；;：:"
SENTENCE_END = "。！？!?."
LONG_PAUSE = 1.0

# Whisper 對中文會隨機輸出簡體或繁體，用提示詞把它拉到繁體
PROMPTS = {"zh": "以下是繁體中文的句子。"}


def split_cue(words: list[dict]) -> list[list[dict]]:
    """一句太長就在標點或最大的停頓處切開，遞迴到每段都夠短。"""
    text = "".join(w["text"] for w in words).strip()
    duration = words[-1]["end"] - words[0]["start"]
    if len(words) < 2 or (text_width(text) <= MAX_WIDTH and duration <= MAX_SECONDS):
        return [words]
    mid = (len(words) - 1) / 2
    best, best_score = 1, float("-inf")
    for i in range(1, len(words)):
        prev = words[i - 1]
        gap = words[i]["start"] - prev["end"]
        score = min(gap, 1.0) * 2 - abs(i - 1 - mid) / len(words) * 3
        last = prev["text"].strip()[-1:]
        if last and last in BREAK_CHARS:
            score += 2
        if score > best_score:
            best, best_score = i, score
    return split_cue(words[:best]) + split_cue(words[best:])


def sentences(segments: list[dict]) -> list[list[dict]]:
    """把辨識出的詞重新分句。

    Whisper 自己的分段常常斷在句子中間（"Today I want to" / "show you…"），逐句翻譯就會翻壞，
    所以有標點時改以句尾標點和長停頓為界；整段都沒有標點時才沿用 Whisper 的分段。
    """
    per_segment = [
        seg.get("words") or [{"start": seg["start"], "end": seg["end"], "text": seg["text"]}] for seg in segments
    ]
    words = [w for group in per_segment for w in group]
    if not any(w["text"].strip()[-1:] in SENTENCE_END for w in words if w["text"].strip()):
        return per_segment
    out, current = [], []
    for i, word in enumerate(words):
        current.append(word)
        last = word["text"].strip()[-1:]
        pause = words[i + 1]["start"] - word["end"] if i + 1 < len(words) else 0
        if (last and last in SENTENCE_END) or pause > LONG_PAUSE:
            out.append(current)
            current = []
    if current:
        out.append(current)
    return out


def build_cues(segments: list[dict]) -> list[dict]:
    cues = []
    for words in sentences(segments):
        for group in split_cue(words):
            text = "".join(w["text"] for w in group).strip()
            if text:
                cues.append({"start": group[0]["start"], "end": group[-1]["end"], "text": text})
    # 太短的字幕來不及看：在不撞到下一句的前提下延長
    for i, cue in enumerate(cues):
        limit = cues[i + 1]["start"] - 0.05 if i + 1 < len(cues) else cue["end"] + 2
        wanted = max(cue["end"] + 0.25, cue["start"] + MIN_SECONDS)
        cue["end"] = round(max(cue["end"], min(wanted, limit)), 3)
        cue["start"] = round(cue["start"], 3)
    return cues


def load_audio(path):
    """用 ffmpeg 解出 16 kHz 單聲道音訊。沒有音軌時回傳空陣列。"""
    import numpy as np

    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"],
        capture_output=True,
    )
    if proc.returncode != 0 and not proc.stdout:
        print(proc.stderr.decode("utf-8", "replace")[-500:])
    return np.frombuffer(proc.stdout, dtype=np.float32)


def main() -> None:
    from faster_whisper import WhisperModel

    model_name = os.environ.get("WHISPER_MODEL") or "large-v3-turbo"
    language = os.environ.get("SOURCE_LANG", "auto").strip() or "auto"

    audio = load_audio(WORK / "source.mp4")
    if len(audio) < SAMPLE_RATE * 0.5:
        raise UserError("這支影片沒有音軌或聲音太短，無法產生字幕。")

    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    probability = 1.0
    if language == "auto":
        language, probability, _ = model.detect_language(audio, vad_filter=True, language_detection_segments=3)
    print(f"language={language} p={probability:.2f} model={model_name}")

    result, info = model.transcribe(
        audio,
        language=language,
        beam_size=5,
        vad_filter=True,
        word_timestamps=True,
        condition_on_previous_text=False,
        initial_prompt=PROMPTS.get(language),
    )
    segments = [
        {
            "start": s.start,
            "end": s.end,
            "text": s.text,
            "words": [{"start": w.start, "end": w.end, "text": w.word} for w in (s.words or [])],
        }
        for s in result
    ]
    cues = build_cues(segments)
    if not cues:
        raise UserError("偵測不到說話的聲音（可能只有音樂），沒有內容可以翻譯。")
    write_json(
        "segments.json",
        {"language": language, "language_probability": probability, "duration": info.duration, "cues": cues},
    )
    print(f"{len(cues)} cues")
