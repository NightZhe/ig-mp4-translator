"""步驟 4：產生 ASS / SRT 字幕，用 ffmpeg 把字幕燒進影片，存成 work/output.mp4。"""
from __future__ import annotations

import json
import os
import subprocess

from .common import LANGS, WORK, UserError, read_json, text_width

LONG_SECONDS = int(os.environ.get("LONG_VIDEO_SECONDS", "1200"))
POSITIONS = ("lowest", "bottom", "middle", "top")


def probe(path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    data = json.loads(out)
    streams = data["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    if not video:
        raise UserError("下載到的檔案裡沒有影像。")
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    w, h = int(video["width"]), int(video["height"])
    rotation = 0
    for side in video.get("side_data_list", []):
        rotation = int(side.get("rotation", rotation) or 0)
    if abs(rotation) in (90, 270):  # ffmpeg 會自動轉正，字幕要用轉正後的尺寸排版
        w, h = h, w
    return {
        "width": w,
        "height": h,
        "audio_codec": audio["codec_name"] if audio else None,
        "video_codec": video.get("codec_name"),
        "pix_fmt": video.get("pix_fmt"),
        "duration": float(data.get("format", {}).get("duration") or 0),
    }


def wrap(text: str, max_units: int) -> list[str]:
    """依螢幕寬度斷行並盡量讓各行等長。有空白就在空白斷，沒有（中日文）就逐字斷。"""
    text = " ".join(text.split())
    total = text_width(text)
    if total <= max_units:
        return [text]
    tokens = text.split(" ") if " " in text else list(text)
    joiner = " " if " " in text else ""
    n_lines = -(-total // max_units)
    while True:
        target = total / n_lines
        lines, current = [], ""
        for token in tokens:
            candidate = current + joiner + token if current else token
            # 加上這個詞會離理想行寬更遠就換行；最後一行不再換，除非真的放不下
            farther = abs(text_width(candidate) - target) > abs(text_width(current) - target)
            if current and (text_width(candidate) > max_units or (farther and len(lines) < n_lines - 1)):
                lines.append(current)
                current = token
            else:
                current = candidate
        lines.append(current)
        # 詞的邊界湊不滿行寬時會多擠出一行孤字，改用多一行重排
        if len(lines) <= n_lines or n_lines >= len(tokens):
            return lines
        n_lines += 1


def ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def srt_time(t: float) -> str:
    ms = max(0, round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def clean(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def build_ass(cues, width, height, target, *, bilingual=False, style="outline", position="lowest") -> str:
    # libass 的 Fontsize 是整行高度；Noto Sans CJK 的行高約為字寬的 1.45 倍
    em = min(width, height) * 0.05
    em_small = em * 0.66
    size, small = round(em * 1.45), round(em_small * 1.45)
    usable = width * 0.88
    max_units = int(usable / (em / 2))
    max_units_small = int(usable / (em_small / 2))
    vertical = height > width
    # lowest：貼近畫面底部，排在影片原本燒好的字幕（通常在底部往上 13–17%）下面，不蓋住它
    margin_v = round(height * {"lowest": 0.03, "bottom": 0.13 if vertical else 0.07, "middle": 0, "top": 0.1}[position])
    alignment = {"lowest": 2, "bottom": 2, "middle": 5, "top": 8}[position]
    if style == "box":  # 半透明黑底
        border = f"3,{round(em * 0.22)},0"
        outline_colour = "&H78000000"
    else:  # 白字黑邊
        border = f"1,{max(2, round(em * 0.09))},{max(1, round(em * 0.04))}"
        outline_colour = "&H00000000"
    font = LANGS[target]["font"]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{size},&H00FFFFFF,&H00FFFFFF,{outline_colour},&H96000000,1,0,0,0,100,100,0,0,{border},{alignment},{round(width * 0.06)},{round(width * 0.06)},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for cue in cues:
        text = "\\N".join(wrap(clean(cue["translation"]), max_units))
        if bilingual and cue["text"].strip() != cue["translation"].strip():
            original = "\\N".join(wrap(clean(cue["text"]), max_units_small))
            text += f"\\N{{\\fs{small}\\fnNoto Sans CJK TC\\b0\\1c&HD8F4FF&}}{original}"
        lines.append(f"Dialogue: 0,{ass_time(cue['start'])},{ass_time(cue['end'])},Default,,0,0,0,,{text}")
    return header + "\n".join(lines) + "\n"


def build_srt(cues, text_of) -> str:
    blocks = [
        f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{text_of(c).strip()}\n"
        for i, c in enumerate(cues, 1)
    ]
    return "\n".join(blocks)


def vtt_time(t: float) -> str:
    return srt_time(t).replace(",", ".")


def build_vtt(cues, text_of) -> str:
    """觀看頁面用的 WebVTT 字幕：瀏覽器內建的字幕功能只吃這個格式。"""
    blocks = ["WEBVTT\n"]
    for c in cues:
        text = " ".join(text_of(c).split()).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        blocks.append(f"{vtt_time(c['start'])} --> {vtt_time(c['end'])}\n{text}\n")
    return "\n".join(blocks)


def encode(src, dst, crf: int, audio_codec, shrink: bool = False, subs: bool = True) -> None:
    audio = ["-c:a", "copy"] if audio_codec == "aac" else ["-c:a", "aac", "-b:a", "160k"] if audio_codec else ["-an"]
    filters = [
        "scale=if(gt(iw\\,ih)\\,-2\\,720):if(gt(iw\\,ih)\\,720\\,-2)" if shrink else "",
        "ass=subs.ass" if subs else "",
        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
    ]
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", "-i", src,
        "-vf", ",".join(f for f in filters if f),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
        *audio, "-movflags", "+faststart", dst,
    ]
    subprocess.run(cmd, check=True, cwd=WORK)  # 在 work/ 裡執行，濾鏡的字幕路徑就不必跳脫


def make_clean(info: dict, crf: int, shrink: bool) -> str:
    """觀看頁面用的無字幕影片。瀏覽器本來就能播的格式直接換個容器（幾秒鐘），其他的才重新編碼。"""
    playable = info["video_codec"] == "h264" and info["pix_fmt"] in ("yuv420p", "yuvj420p") and info["audio_codec"] in ("aac", None)
    if playable:
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error", "-i", "source.mp4",
            "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", "clean.mp4",
        ]
        if subprocess.run(cmd, cwd=WORK).returncode == 0:
            return "copied"
    encode("source.mp4", "clean.mp4", crf, info["audio_codec"], shrink, subs=False)
    return "encoded"


def main() -> None:
    data = read_json("translated.json")
    cues, target = data["cues"], data["target"]
    tracks = data.get("tracks") or [target]
    info = probe(WORK / "source.mp4")
    style = os.environ.get("SUB_STYLE", "outline")
    position = os.environ.get("SUB_POSITION", "lowest")
    ass = build_ass(
        cues, info["width"], info["height"], target,
        bilingual=os.environ.get("BILINGUAL", "false").lower() == "true",
        style=style if style in ("outline", "box") else "outline",
        position=position if position in POSITIONS else "lowest",
    )
    (WORK / "subs.ass").write_text(ass, encoding="utf-8")
    for lang in tracks:
        def text_of(c, lang=lang):
            return (c.get("translations") or {}).get(lang) or c["translation"]

        (WORK / f"subtitles.{lang}.srt").write_text(build_srt(cues, text_of), encoding="utf-8")
        (WORK / f"subtitles.{lang}.vtt").write_text(build_vtt(cues, text_of), encoding="utf-8")
    (WORK / "subtitles.original.srt").write_text(build_srt(cues, lambda c: c["text"]), encoding="utf-8")

    out = WORK / "output.mp4"
    crf = 20 if info["duration"] <= 300 else 23  # 長影片壓縮多一點，檔案才不會太大
    # 超過 20 分鐘的影片縮到 720p 再燒字幕：編碼時間和檔案大小都少一半以上
    shrink = info["duration"] > LONG_SECONDS and min(info["width"], info["height"]) > 720
    encode("source.mp4", "output.mp4", crf, info["audio_codec"], shrink)
    how = make_clean(info, crf, shrink)
    print(f"rendered {out} ({out.stat().st_size / 1e6:.1f} MB, {info['width']}x{info['height']}); clean.mp4 {how}; subtitles: {', '.join(tracks)}")
