"""步驟 1：用 yt-dlp 把 Instagram 影片抓下來，存成 work/source.mp4。"""
from __future__ import annotations

import os
import re
import tempfile
from urllib.parse import urlsplit, urlunsplit

from .common import WORK, UserError, write_json

MAX_SECONDS = int(os.environ.get("MAX_VIDEO_SECONDS", "600"))
ALLOWED_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am"}


def normalize_url(raw: str) -> str:
    """只收 Instagram 的 https 連結，並去掉 ?igsh= 之類的追蹤參數。"""
    raw = (raw or "").strip()
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise UserError("這不是 Instagram 的連結，請貼上 instagram.com 的影片（Reel / 貼文）網址。")
    if not parts.path.strip("/"):
        raise UserError("連結裡沒有影片代碼，請從 IG 的「分享 → 複製連結」取得網址。")
    return urlunsplit(("https", "www.instagram.com", parts.path, "", ""))


def explain(err: Exception) -> str:
    msg = str(err)
    low = msg.lower()
    if any(k in low for k in ("login required", "rate-limit", "rate limit", "not available", "cookies", "empty media response")):
        return (
            "Instagram 沒有給出這支影片：可能是連結有誤、影片不是公開的，或 Instagram 暫時要求登入。"
            "請先確認連結在沒登入的瀏覽器也打得開，再試一次；"
            "如果公開影片也一直失敗，請管理者在主機的環境變數設定 IG_COOKIES（見 README）。"
        )
    if "private" in low:
        return "這支影片是私人帳號的內容，無法下載。"
    if "no video" in low or "there is no video" in low:
        return "這則貼文裡沒有影片（可能是圖片貼文）。"
    if "unsupported url" in low:
        return "無法辨識這個連結，請確認是 Reel 或影片貼文的網址。"
    return f"下載失敗：{msg[:300]}"


def main() -> None:
    import yt_dlp

    url = normalize_url(os.environ.get("VIDEO_URL", ""))
    WORK.mkdir(parents=True, exist_ok=True)
    opts = {
        "format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(WORK / "source.%(ext)s"),
        "playlist_items": "1",  # 多支影片的貼文只取第一支
        "retries": 3,
        "quiet": True,
        "no_warnings": True,
    }
    cookies = os.environ.get("IG_COOKIES", "").strip()
    cookie_file = None
    if cookies:
        cookie_file = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
        cookie_file.write(cookies + "\n")
        cookie_file.close()
        opts["cookiefile"] = cookie_file.name

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("_type") == "playlist":
                entries = [e for e in (info.get("entries") or []) if e]
                if not entries:
                    raise UserError("這則貼文裡沒有影片（可能是圖片貼文）。")
                info = entries[0]
            duration = info.get("duration") or 0
            if duration > MAX_SECONDS:
                raise UserError(f"影片長度 {int(duration)} 秒，超過上限 {MAX_SECONDS} 秒。")
            ydl.process_ie_result(info, download=True)
    except UserError:
        raise
    except yt_dlp.utils.DownloadError as e:
        raise UserError(explain(e)) from e
    finally:
        if cookie_file:
            os.unlink(cookie_file.name)

    src = WORK / "source.mp4"
    if not src.exists():
        raise UserError("下載完成但找不到影片檔，這則貼文可能不是影片。")
    write_json(
        "source.json",
        {
            "url": url,
            "id": info.get("id"),
            "title": (info.get("title") or "")[:200],
            "uploader": info.get("uploader") or info.get("channel") or "",
            "duration": duration,
        },
    )
    print(f"downloaded {src} ({src.stat().st_size / 1e6:.1f} MB, {duration}s)")
