"""步驟 1：用 yt-dlp 把 Instagram 或 YouTube 影片抓下來，存成 work/source.mp4。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from urllib.parse import parse_qs, urlsplit, urlunsplit

from .common import WORK, UserError, write_json

MAX_SECONDS = int(os.environ.get("MAX_VIDEO_SECONDS", "3600"))
IG_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am"}
YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def parse_url(raw: str) -> dict:
    """辨認連結屬於哪個網站，回傳 {site, code, url}。

    url 是整理過的標準網址（去掉追蹤參數、播放清單等），code 是影片代碼，用來命名下載的檔案。
    """
    raw = (raw or "").strip()
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    segments = [s for s in parts.path.split("/") if s]

    if host in IG_HOSTS:
        if not segments:
            raise UserError("連結裡沒有影片代碼，請從 IG 的「分享 → 複製連結」取得網址。")
        marker = next((i for i, s in enumerate(segments) if s in ("reel", "reels", "p", "tv")), -1)
        code = segments[marker + 1] if 0 <= marker < len(segments) - 1 else segments[-1]
        code = re.sub(r"[^A-Za-z0-9_-]", "", code)[:40] or "video"
        return {"site": "ig", "code": code, "url": urlunsplit(("https", "www.instagram.com", parts.path, "", ""))}

    if host in YT_HOSTS:
        if host == "youtu.be":
            video_id = segments[0] if segments else ""
        elif segments[:1] == ["watch"]:
            video_id = (parse_qs(parts.query).get("v") or [""])[0]
        elif len(segments) >= 2 and segments[0] in ("shorts", "live", "embed", "v"):
            video_id = segments[1]
        else:
            video_id = ""
        if not YT_ID.match(video_id):
            raise UserError("這個 YouTube 連結裡找不到影片代碼，請貼上單支影片的網址（不是頻道或播放清單）。")
        return {"site": "yt", "code": video_id, "url": f"https://www.youtube.com/watch?v={video_id}"}

    raise UserError("目前只支援 Instagram 和 YouTube 的影片連結。")


def normalize_url(raw: str) -> str:
    return parse_url(raw)["url"]


def explain(site: str, err: Exception) -> str:
    msg = str(err)
    low = msg.lower()
    if "private" in low:
        return "這支影片是私人的，無法下載。"
    if site == "yt":
        if "sign in to confirm" in low or "not a bot" in low:
            return (
                "YouTube 要求登入驗證，拒絕了這次下載（它常會擋雲端主機）。"
                "請管理者在主機的環境變數設定 YT_COOKIES（見 README）後再試。"
            )
        if "age" in low and ("restrict" in low or "confirm your age" in low):
            return "這支影片有年齡限制，需要登入才能看。請管理者設定 YT_COOKIES（見 README）。"
        if "members-only" in low or "join this channel" in low:
            return "這支影片是頻道會員限定，無法下載。"
        if "unavailable" in low or "removed" in low or "does not exist" in low or "isn't available" in low or "isn’t available" in low:
            # YouTube 擋雲端主機的 IP 時，也常只回「Video unavailable」，從訊息分不出來
            return (
                "YouTube 沒有給出這支影片：可能是連結有誤、影片已移除或有地區限制，也可能是 YouTube 擋了主機的 IP。"
                "請先確認連結在瀏覽器打得開；打得開卻一直失敗，請管理者在主機的環境變數設定 YT_COOKIES（見 README）。"
            )
        if "live" in low and ("not started" in low or "premiere" in low or "begin" in low):
            return "這支影片還沒開始播出，無法處理。"
        return f"下載失敗：{msg[:300]}"
    if any(k in low for k in ("login required", "rate-limit", "rate limit", "not available", "cookies", "empty media response")):
        return (
            "Instagram 沒有給出這支影片：可能是連結有誤、影片不是公開的，或 Instagram 暫時要求登入。"
            "請先確認連結在沒登入的瀏覽器也打得開，再試一次；"
            "如果公開影片也一直失敗，請管理者在主機的環境變數設定 IG_COOKIES（見 README）。"
        )
    if "no video" in low or "there is no video" in low:
        return "這則貼文裡沒有影片（可能是圖片貼文）。"
    if "unsupported url" in low:
        return "無法辨識這個連結，請確認是 Reel 或影片貼文的網址。"
    return f"下載失敗：{msg[:300]}"


# YouTube 用預設方式被擋時，改用其他播放端再試一次（不同播放端被擋的程度不一樣）
YT_FALLBACK_CLIENTS = ["android_vr", "ios", "web_embedded", "mweb"]


def blocked(err: Exception) -> bool:
    """YouTube 因為主機 IP 而拒絕（不是影片本身的問題）。"""
    low = str(err).lower()
    return any(k in low for k in ("sign in to confirm", "not a bot", "content isn't available", "content isn’t available"))


def cookie_text(raw: str) -> str:
    """把貼進環境變數的 cookies.txt 整理回 yt-dlp 讀得懂的格式。

    貼進網頁表單時，換行可能變成字面的 \\n、欄位間的 Tab 可能變成空白，這裡一併修正。
    """
    raw = raw.strip()
    if "\n" not in raw and "\\n" in raw:
        raw = raw.replace("\\r", "").replace("\\n", "\n").replace("\\t", "\t")
    lines = ["# Netscape HTTP Cookie File"]
    for line in raw.splitlines():
        line = line.strip()
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        fields = line.split(None, 6)
        if len(fields) == 6:
            fields.append("")  # 值是空的 cookie
        if len(fields) == 7:
            lines.append("\t".join(fields))
    return "\n".join(lines) + "\n"


def options(site: str) -> dict:
    opts = {
        "merge_output_format": "mp4",
        "outtmpl": str(WORK / "source.%(ext)s"),
        "retries": 3,
        "quiet": True,
        "no_warnings": True,
    }
    if site == "yt":
        # res 是畫面較短的那一邊，所以直式的 Shorts 也適用；最高取 1080p，同畫質時優先 H.264
        opts |= {"format": "bv*+ba/b", "format_sort": ["res:1080", "vcodec:h264", "ext:mp4:m4a"], "noplaylist": True}
    else:
        opts |= {"format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b", "playlist_items": "1"}  # 多支影片的貼文只取第一支
    return opts


def check_upload() -> None:
    """使用者上傳的檔案已經放在 work/source.mp4（不論原本副檔名，ffmpeg 會看內容判斷格式），這裡只檢查能不能用。"""
    src = WORK / "source.mp4"
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(src)],
            capture_output=True, text=True, check=True, timeout=120,
        ).stdout
        data = json.loads(out)
    except (subprocess.SubprocessError, ValueError, OSError) as e:
        raise UserError("這個檔案不是看得懂的影片格式，請上傳 MP4 或 MOV 影片。") from e
    kinds = {s.get("codec_type") for s in data.get("streams", [])}
    if "video" not in kinds:
        raise UserError("這個檔案裡沒有影像，請上傳影片檔。")
    if "audio" not in kinds:
        raise UserError("這支影片沒有聲音，沒有內容可以翻譯。")
    duration = float(data.get("format", {}).get("duration") or 0)
    if duration > MAX_SECONDS:
        raise UserError(f"影片長度約 {round(duration / 60)} 分鐘，超過上限 {MAX_SECONDS // 60} 分鐘。")
    write_json("source.json", {"url": "", "site": "file", "duration": duration})
    print(f"upload ok {src} ({src.stat().st_size / 1e6:.1f} MB, {duration:.0f}s)")


def main() -> None:
    if os.environ.get("VIDEO_SOURCE") == "upload":
        return check_upload()
    import yt_dlp

    target = parse_url(os.environ.get("VIDEO_URL", ""))
    site, url = target["site"], target["url"]
    WORK.mkdir(parents=True, exist_ok=True)
    opts = options(site)
    cookies = os.environ.get("YT_COOKIES" if site == "yt" else "IG_COOKIES", "").strip()
    cookie_file = None
    if cookies:
        cookie_file = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
        cookie_file.write(cookie_text(cookies))
        cookie_file.close()
        opts["cookiefile"] = cookie_file.name

    def fetch(opts: dict) -> dict:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info.get("_type") == "playlist":
                entries = [e for e in (info.get("entries") or []) if e]
                if not entries:
                    raise UserError("這則貼文裡沒有影片（可能是圖片貼文）。")
                info = entries[0]
            if info.get("is_live"):
                raise UserError("直播中的影片無法處理，請等直播結束、有存檔後再試。")
            duration = info.get("duration") or 0
            if duration > MAX_SECONDS:
                raise UserError(f"影片長度約 {round(duration / 60)} 分鐘，超過上限 {MAX_SECONDS // 60} 分鐘。")
            ydl.process_ie_result(info, download=True)
            return info

    try:
        try:
            info = fetch(opts)
        except yt_dlp.utils.DownloadError as e:
            if site != "yt" or not blocked(e):
                raise
            print(f"default clients refused ({str(e)[:120]}); retrying with {YT_FALLBACK_CLIENTS}", flush=True)
            info = fetch(opts | {"extractor_args": {"youtube": {"player_client": YT_FALLBACK_CLIENTS}}})
            print("fallback clients worked", flush=True)
    except yt_dlp.utils.DownloadError as e:
        raise UserError(explain(site, e)) from e
    finally:
        if cookie_file:
            os.unlink(cookie_file.name)
    duration = info.get("duration") or 0

    src = WORK / "source.mp4"
    if not src.exists():
        raise UserError("下載完成但找不到影片檔，這個連結可能不是影片。")
    write_json(
        "source.json",
        {
            "url": url,
            "site": site,
            "id": info.get("id"),
            "title": (info.get("title") or "")[:200],
            "uploader": info.get("uploader") or info.get("channel") or "",
            "duration": duration,
        },
    )
    print(f"downloaded {src} ({src.stat().st_size / 1e6:.1f} MB, {duration}s)")
