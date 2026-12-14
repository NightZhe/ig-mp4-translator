"""影片字幕翻譯的網站服務：提供前端頁面與 API，並在背景依序處理影片。

每支影片的四個步驟（下載、語音辨識、翻譯、燒字幕）各自用子程序跑 `python -m pipeline <步驟>`，
步驟結束記憶體就還給系統，服務閒置時只佔很少資源。
"""
from __future__ import annotations

import hmac
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from pipeline.common import LANGS, WATCH_LANGS, UserError
from pipeline.download import parse_url
from pipeline.render import POSITIONS

ROOT = Path(__file__).resolve().parent
JOBS_DIR = Path(os.environ.get("JOBS_DIR", "/tmp/ig-subtitle-jobs"))
RETENTION_HOURS = float(os.environ.get("RETENTION_HOURS", "24"))
MAX_WAITING = int(os.environ.get("MAX_WAITING", "10"))
STAGE_TIMEOUT = int(os.environ.get("STAGE_TIMEOUT_SECONDS", "5400"))
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "1024")) * 1024 * 1024
STAGES = ("download", "transcribe", "translate", "render")
SOURCE_LANGS = {"auto", "zh", "en", "ja", "ko"}


def pick_model() -> str:
    """沒有指定 WHISPER_MODEL 時，依容器的記憶體上限挑模型，避免小方案跑大模型被系統砍掉。"""
    chosen = os.environ.get("WHISPER_MODEL", "").strip()
    if chosen:
        return chosen
    limit = None
    try:
        raw = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        limit = None if raw == "max" else int(raw)
    except (OSError, ValueError):
        pass
    if limit is None:
        limit = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    gb = limit / 1024**3
    return "large-v3-turbo" if gb >= 3.5 else "small" if gb >= 1.5 else "base"


@dataclass
class Job:
    id: str
    url: str
    site: str  # ig | yt | file（使用者上傳的檔案）
    code: str
    options: dict
    state: str = "queued"  # queued | running | done | failed
    stages: dict = field(default_factory=lambda: {s: "pending" for s in STAGES})
    error: str | None = None
    result: dict | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    title: str = ""

    @property
    def dir(self) -> Path:
        return JOBS_DIR / self.id


jobs: dict[str, Job] = {}
waiting: "queue.Queue[str]" = queue.Queue()
lock = threading.Lock()


def run_stage(job: Job, stage: str) -> str | None:
    """跑一個步驟；成功回傳 None，失敗回傳要給使用者看的訊息。"""
    env = {
        **os.environ,
        "WORK_DIR": str(job.dir),
        "VIDEO_URL": job.url,
        "VIDEO_SOURCE": "upload" if job.site == "file" else "url",
        "TARGET_LANG": job.options["target_lang"],
        "SOURCE_LANG": job.options["source_lang"],
        "BILINGUAL": "true" if job.options["bilingual"] else "false",
        "SUB_STYLE": job.options["style"],
        "SUB_POSITION": job.options["position"],
        "WHISPER_MODEL": pick_model(),
    }
    try:
        proc = subprocess.run([sys.executable, "-m", "pipeline", stage], cwd=ROOT, env=env, timeout=STAGE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "處理時間過長，已中止。請改用較短的影片再試。"
    if proc.returncode == 0:
        return None
    try:
        return json.loads((job.dir / "error.json").read_text(encoding="utf-8"))["message"]
    except (OSError, ValueError, KeyError):
        # 沒留下錯誤訊息就結束，通常是記憶體不足被系統強制終止
        return "處理程序意外中止（可能是主機記憶體不足）。請稍後再試，或請管理者查看服務記錄。"


def process(job: Job) -> None:
    job.state = "running"
    job.dir.mkdir(parents=True, exist_ok=True)
    for stage in STAGES:
        job.stages[stage] = "active"
        error = run_stage(job, stage)
        if error:
            job.stages[stage] = "failed"
            job.error, job.state = error, "failed"
            break
        job.stages[stage] = "done"
    else:
        translated = json.loads((job.dir / "translated.json").read_text(encoding="utf-8"))
        tracks = [t for t in translated.get("tracks") or [job.options["target_lang"]] if (job.dir / f"subtitles.{t}.vtt").exists()]
        tracks.sort(key=lambda t: WATCH_LANGS.index(t) if t in WATCH_LANGS else len(WATCH_LANGS))  # 觀看頁面的按鈕順序：中文、韓文、其他
        job.result = {
            "cue_count": len(translated["cues"]),
            "engine": translated["engine"],
            "source_language": translated["language"],
            "size": (job.dir / "output.mp4").stat().st_size,
            # 觀看頁面可以切換的字幕；有無字幕版影片才開放觀看頁面
            "tracks": [{"code": t, "label": LANGS[t]["label"], "native": LANGS[t]["native"]} for t in tracks if t in LANGS],
            "watchable": (job.dir / "clean.mp4").exists(),
        }
        job.title = read_title(job)
        job.state = "done"
    job.finished_at = time.time()
    (job.dir / "source.mp4").unlink(missing_ok=True)  # 原始影片用完就刪，省磁碟
    save_job(job)


def read_title(job: Job) -> str:
    """影片標題（YouTube 的片名、IG 的貼文說明）；上傳的檔案用檔名。"""
    try:
        title = json.loads((job.dir / "source.json").read_text(encoding="utf-8")).get("title") or ""
    except (OSError, ValueError):
        title = ""
    return " ".join(title.split())[:120] or job.code


def save_job(job: Job) -> None:
    """把做完的工作記在磁碟上。JOBS_DIR 放在不會隨重新部署消失的磁碟（例如 Railway Volume）時，重啟後連結仍然有效。"""
    if job.dir.exists():
        (job.dir / "job.json").write_text(json.dumps(asdict(job), ensure_ascii=False), encoding="utf-8")


def load_jobs() -> None:
    """啟動時找回磁碟上已完成、還沒過期的工作；做到一半的沒辦法接續，直接清掉。"""
    cutoff = time.time() - RETENTION_HOURS * 3600
    for path in JOBS_DIR.iterdir():
        if not path.is_dir() or not re.fullmatch(r"[A-Za-z0-9_-]{16}", path.name):
            continue  # 不是這個服務建立的資料夾（例如磁碟自帶的 lost+found），不要動
        try:
            job = Job(**json.loads((path / "job.json").read_text(encoding="utf-8")))
            if job.id != path.name or job.state != "done" or (job.finished_at or 0) < cutoff:
                raise ValueError("stale")
            jobs[job.id] = job
        except (OSError, ValueError, TypeError):
            shutil.rmtree(path, ignore_errors=True)


def cleanup() -> None:
    cutoff = time.time() - RETENTION_HOURS * 3600
    with lock:
        expired = [j for j in jobs.values() if j.finished_at and j.finished_at < cutoff]
        for job in expired:
            del jobs[job.id]
    for job in expired:
        shutil.rmtree(job.dir, ignore_errors=True)


def worker() -> None:
    while True:
        try:
            job_id = waiting.get(timeout=600)
        except queue.Empty:
            cleanup()
            continue
        job = jobs.get(job_id)
        if job:
            try:
                process(job)
            except Exception as e:  # 單一工作出錯不能讓整個背景執行緒停掉
                job.state, job.error, job.finished_at = "failed", f"處理時發生未預期的錯誤：{type(e).__name__}", time.time()
                print(f"job {job_id} crashed: {e!r}", file=sys.stderr)
        cleanup()


def queue_position(job: Job) -> int:
    if job.state != "queued":
        return 0
    ahead = [j for j in list(jobs.values()) if j.state in ("queued", "running") and j.created_at < job.created_at]
    return len(ahead)


def describe(job: Job) -> dict:
    return {
        "id": job.id,
        "state": job.state,
        "stages": job.stages,
        "queue_position": queue_position(job),
        "error": job.error,
        "result": job.result,
        "site": job.site,
        "code": job.code,
        "title": job.title or job.code,
        "target_lang": job.options["target_lang"],
        "created_at": job.created_at,
        "finished_at": job.finished_at,
        "expires_at": job.finished_at + RETENTION_HOURS * 3600 if job.finished_at else None,
    }


class JobRequest(BaseModel):
    url: str
    target_lang: str = "ko"
    source_lang: str = "auto"
    bilingual: bool = False
    style: str = "outline"
    position: str = "lowest"


@asynccontextmanager
async def lifespan(_: FastAPI):
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    load_jobs()
    threading.Thread(target=worker, daemon=True).start()
    print(f"whisper model: {pick_model()}, retention: {RETENTION_HOURS}h, password: {'on' if APP_PASSWORD else 'off'}")
    yield


app = FastAPI(title="影片字幕翻譯", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/config")
def config() -> dict:
    return {
        "password_required": bool(APP_PASSWORD),
        "retention_hours": RETENTION_HOURS,
        "max_upload_mb": MAX_UPLOAD_BYTES // 1024 // 1024,
        "watch_langs": list(WATCH_LANGS),
        "languages": [{"code": code, "label": lang["label"]} for code, lang in LANGS.items()],
    }


def check_request(password: str, options: dict) -> None:
    if APP_PASSWORD and not hmac.compare_digest(password.encode(), APP_PASSWORD.encode()):
        raise HTTPException(401, "通行碼不正確。")
    if options["target_lang"] not in LANGS:
        raise HTTPException(400, "不支援的字幕語言。")
    if options["source_lang"] not in SOURCE_LANGS or options["style"] not in ("outline", "box") or options["position"] not in POSITIONS:
        raise HTTPException(400, "設定值不正確。")


def queue_is_full() -> bool:
    return sum(1 for j in jobs.values() if j.state == "queued") >= MAX_WAITING


def enqueue(job: Job) -> dict:
    with lock:
        if queue_is_full():
            raise HTTPException(429, "目前排隊的影片太多，請過幾分鐘再試。")
        jobs[job.id] = job
    waiting.put(job.id)
    return describe(job)


@app.post("/api/jobs")
def create_job(body: JobRequest, x_app_password: str = Header(default="")) -> dict:
    options = body.model_dump(exclude={"url"})
    check_request(x_app_password, options)
    try:
        target = parse_url(body.url)
    except UserError as e:
        raise HTTPException(400, str(e)) from e
    return enqueue(Job(id=secrets.token_urlsafe(12), options=options, **target))


def file_label(name: str) -> str:
    """把上傳檔名整理成可以顯示、也可以當下載檔名的短名稱（去掉路徑、副檔名與不能用在檔名的字元）。"""
    base = re.split(r"[\\/]", name)[-1]
    stem = base.rsplit(".", 1)[0] if "." in base.strip(".") else base
    stem = re.sub(r'[\x00-\x1f<>:"|?*]', "", stem).strip(" .")
    return stem[:60] or "video"


@app.post("/api/uploads")
async def upload_job(
    request: Request,
    name: str = "",
    target_lang: str = "ko",
    source_lang: str = "auto",
    bilingual: bool = False,
    style: str = "outline",
    position: str = "lowest",
    x_app_password: str = Header(default=""),
) -> dict:
    """上傳影片檔：請求本體就是檔案內容，邊收邊寫進磁碟，不會整個讀進記憶體。"""
    options = {"target_lang": target_lang, "source_lang": source_lang, "bilingual": bilingual, "style": style, "position": position}
    check_request(x_app_password, options)
    too_big = HTTPException(413, f"檔案太大，上限是 {MAX_UPLOAD_BYTES // 1024 // 1024} MB。")
    if int(request.headers.get("content-length") or 0) > MAX_UPLOAD_BYTES:
        raise too_big
    if queue_is_full():  # 先擋一次，免得傳了半天才被拒絕
        raise HTTPException(429, "目前排隊的影片太多，請過幾分鐘再試。")

    job = Job(id=secrets.token_urlsafe(12), url="", site="file", code=file_label(name), options=options)
    job.dir.mkdir(parents=True, exist_ok=True)
    size = 0
    try:
        with open(job.dir / "source.mp4", "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise too_big
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "沒有收到檔案內容，請重新選擇檔案。")
        return enqueue(job)
    except BaseException:  # 包含上傳到一半斷線：半個檔案不留
        shutil.rmtree(job.dir, ignore_errors=True)
        raise


def find_job(job_id: str) -> Job:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "找不到這支影片的工作，可能已過期或服務重新啟動過，請重新送出。")
    return job


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    return describe(find_job(job_id))


def result_file(job_id: str, name: str) -> Path:
    job = find_job(job_id)
    path = job.dir / name.format(lang=job.options["target_lang"])
    if job.state != "done" or not path.exists():
        raise HTTPException(404, "成品還沒準備好。")
    return path


@app.get("/api/jobs/{job_id}/video")
def get_video(job_id: str) -> FileResponse:
    return FileResponse(result_file(job_id, "output.mp4"), media_type="video/mp4")


@app.get("/api/jobs/{job_id}/srt")
def get_srt(job_id: str) -> FileResponse:
    return FileResponse(result_file(job_id, "subtitles.{lang}.srt"), media_type="application/x-subrip")


@app.get("/api/jobs/{job_id}/clean")
def get_clean_video(job_id: str) -> FileResponse:
    """沒有燒字幕的影片，觀看頁面用它搭配可切換的字幕。"""
    return FileResponse(result_file(job_id, "clean.mp4"), media_type="video/mp4")


SUBTITLE_TYPES = {"vtt": "text/vtt; charset=utf-8", "srt": "application/x-subrip"}


@app.get("/api/jobs/{job_id}/subtitles/{lang}.{ext}")
def get_subtitles(job_id: str, lang: str, ext: str) -> FileResponse:
    if lang not in LANGS or ext not in SUBTITLE_TYPES:  # lang 會拿去組檔名，只接受已知的語言代碼
        raise HTTPException(404, "沒有這種字幕。")
    return FileResponse(result_file(job_id, f"subtitles.{lang}.{ext}"), media_type=SUBTITLE_TYPES[ext])


@app.get("/w/{job_id}")
def watch_page(job_id: str) -> FileResponse:
    """觀看頁面：觀眾自己選字幕語言。影片存不存在由頁面向 API 查詢後顯示。"""
    return FileResponse(ROOT / "web" / "watch.html", media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
