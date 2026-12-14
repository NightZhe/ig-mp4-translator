import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["JOBS_DIR"] = tempfile.mkdtemp(prefix="igsub-test-")

from fastapi.testclient import TestClient  # noqa: E402

import server  # noqa: E402


def fake_stage(fail_at=None, message="Instagram 拒絕了這次下載"):
    """取代真正的子程序：只寫出 server 之後會讀的檔案。"""

    def run(job, stage):
        if stage == fail_at:
            return message
        tracks = list(dict.fromkeys([job.options["target_lang"], "zh-TW", "ko"]))
        if stage == "download":
            (job.dir / "source.json").write_text(json.dumps({"title": "  咖啡廳\n開箱  "}), encoding="utf-8")
        if stage == "translate":
            data = {"language": "zh", "engine": "google", "tracks": tracks, "cues": [{"text": "你好", "translation": "안녕하세요"}]}
            (job.dir / "translated.json").write_text(json.dumps(data), encoding="utf-8")
        if stage == "render":
            (job.dir / "output.mp4").write_bytes(b"\0" * 2048)
            (job.dir / "clean.mp4").write_bytes(b"\1" * 1024)
            for lang in tracks:
                (job.dir / f"subtitles.{lang}.srt").write_text("1\n", encoding="utf-8")
                (job.dir / f"subtitles.{lang}.vtt").write_text(f"WEBVTT {lang}\n", encoding="utf-8")
        return None

    return run


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.original = (server.run_stage, server.APP_PASSWORD, server.MAX_UPLOAD_BYTES)
        server.jobs.clear()
        self.ctx = TestClient(server.app)
        self.client = self.ctx.__enter__()

    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        server.run_stage, server.APP_PASSWORD, server.MAX_UPLOAD_BYTES = self.original

    def wait(self, job_id):
        for _ in range(100):
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["state"] in ("done", "failed"):
                return job
            time.sleep(0.05)
        self.fail("job did not finish")

    def test_youtube_link_is_accepted_and_passed_on_normalized(self):
        seen = {}

        def stage(job, name):
            seen["url"] = job.url
            return "stop"

        server.run_stage = stage
        res = self.client.post("/api/jobs", json={"url": "https://youtu.be/s67KyXPtJs8?si=abc"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.json()["site"], res.json()["code"]), ("yt", "s67KyXPtJs8"))
        self.wait(res.json()["id"])
        self.assertEqual(seen["url"], "https://www.youtube.com/watch?v=s67KyXPtJs8")
        self.assertEqual(self.client.post("/api/jobs", json={"url": "https://www.youtube.com/@channel"}).status_code, 400)

    def test_uploaded_file_is_saved_and_processed(self):
        seen = {}
        inner = fake_stage()

        def stage(job, name):
            if name == "download":
                seen["bytes"] = (job.dir / "source.mp4").read_bytes()
            return inner(job, name)

        server.run_stage = stage
        payload = os.urandom(300_000)
        res = self.client.post(
            "/api/uploads",
            params={"name": "../我的影片 final.v2.MOV", "target_lang": "ja", "bilingual": "true"},
            content=payload,
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual((res.json()["site"], res.json()["code"], res.json()["target_lang"]), ("file", "我的影片 final.v2", "ja"))
        job = self.wait(res.json()["id"])
        self.assertEqual(job["state"], "done")
        self.assertEqual(seen["bytes"], payload)
        self.assertTrue(server.jobs[job["id"]].options["bilingual"])
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/video").status_code, 200)

    def test_upload_rejections_leave_nothing_behind(self):
        server.run_stage = fake_stage()
        server.MAX_UPLOAD_BYTES = 1000
        before, known = set(server.JOBS_DIR.iterdir()), set(server.jobs)
        self.assertEqual(self.client.post("/api/uploads", params={"name": "a.mp4"}, content=b"x" * 1001).status_code, 413)
        self.assertEqual(self.client.post("/api/uploads", params={"name": "a.mp4"}, content=b"").status_code, 400)
        self.assertEqual(self.client.post("/api/uploads", params={"name": "a.mp4", "target_lang": "xx"}, content=b"x").status_code, 400)
        # 沒有 Content-Length（分段傳輸）時，要在接收途中擋下來
        res = self.client.post("/api/uploads", params={"name": "a.mp4"}, content=(b"x" * 400 for _ in range(4)))
        self.assertEqual(res.status_code, 413)
        self.assertEqual(set(server.JOBS_DIR.iterdir()), before)
        self.assertEqual(set(server.jobs), known)
        server.APP_PASSWORD = "secret"
        self.assertEqual(self.client.post("/api/uploads", params={"name": "a.mp4"}, content=b"x").status_code, 401)

    def test_watch_page_gets_both_languages_and_a_clean_video(self):
        server.run_stage = fake_stage()
        job = self.wait(self.client.post("/api/jobs", json={"url": "instagram.com/reel/A1/", "target_lang": "ko"}).json()["id"])
        self.assertEqual([t["code"] for t in job["result"]["tracks"]], ["zh-TW", "ko"])
        self.assertEqual([t["native"] for t in job["result"]["tracks"]], ["中文", "한국어"])
        self.assertTrue(job["result"]["watchable"])
        self.assertEqual(job["title"], "咖啡廳 開箱")
        base = f"/api/jobs/{job['id']}"
        vtt = self.client.get(f"{base}/subtitles/zh-TW.vtt")
        self.assertEqual((vtt.status_code, vtt.text), (200, "WEBVTT zh-TW\n"))
        self.assertTrue(vtt.headers["content-type"].startswith("text/vtt"))
        self.assertEqual(self.client.get(f"{base}/subtitles/ko.srt").status_code, 200)
        self.assertEqual(self.client.get(f"{base}/clean", headers={"Range": "bytes=0-9"}).status_code, 206)
        for bad in ("ja.vtt", "xx.vtt", "ko.ass", "..%2Fjob.json"):
            self.assertEqual(self.client.get(f"{base}/subtitles/{bad}").status_code, 404, bad)
        page = self.client.get(f"/w/{job['id']}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("watch.js", page.text)

    def test_finished_jobs_survive_a_restart_but_unfinished_ones_do_not(self):
        server.run_stage = fake_stage()
        done = self.wait(self.client.post("/api/jobs", json={"url": "instagram.com/reel/KEEP/"}).json()["id"])
        server.run_stage = fake_stage(fail_at="download")
        failed = self.wait(self.client.post("/api/jobs", json={"url": "instagram.com/reel/DROP/"}).json()["id"])
        half = server.JOBS_DIR / "abcdefghijklmnop"  # 上傳或處理到一半就重啟的殘留
        half.mkdir()
        (half / "source.mp4").write_bytes(b"x")
        other = server.JOBS_DIR / "lost+found"  # 不是我們的資料夾，不能動
        other.mkdir(exist_ok=True)

        self.ctx.__exit__(None, None, None)
        server.jobs.clear()
        self.ctx = TestClient(server.app)
        self.client = self.ctx.__enter__()

        again = self.client.get(f"/api/jobs/{done['id']}").json()
        self.assertEqual((again["state"], again["title"], again["result"]), ("done", done["title"], done["result"]))
        self.assertEqual(self.client.get(f"/api/jobs/{done['id']}/video").status_code, 200)
        self.assertEqual(self.client.get(f"/api/jobs/{failed['id']}").status_code, 404)
        self.assertFalse(half.exists())
        self.assertTrue(other.exists())

    def test_job_runs_all_stages_and_serves_result(self):
        server.run_stage = fake_stage()
        res = self.client.post("/api/jobs", json={"url": "https://www.instagram.com/reel/DAbc123/?igsh=x"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["code"], "DAbc123")
        self.assertEqual(res.json()["site"], "ig")
        job = self.wait(res.json()["id"])
        self.assertEqual(job["state"], "done")
        self.assertEqual(set(job["stages"].values()), {"done"})
        self.assertEqual(job["result"]["cue_count"], 1)
        video = self.client.get(f"/api/jobs/{job['id']}/video", headers={"Range": "bytes=0-99"})
        self.assertEqual(video.status_code, 206)  # iOS Safari 播影片一定要支援 Range
        self.assertEqual(len(video.content), 100)
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/srt").status_code, 200)

    def test_failed_stage_reports_message_and_skips_the_rest(self):
        server.run_stage = fake_stage(fail_at="download")
        job = self.wait(self.client.post("/api/jobs", json={"url": "instagram.com/p/XYZ/"}).json()["id"])
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["error"], "Instagram 拒絕了這次下載")
        self.assertEqual(job["stages"], {"download": "failed", "transcribe": "pending", "translate": "pending", "render": "pending"})
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/video").status_code, 404)

    def test_rejects_bad_input(self):
        self.assertEqual(self.client.post("/api/jobs", json={"url": "https://example.com/reel/1"}).status_code, 400)
        self.assertEqual(self.client.post("/api/jobs", json={"url": "instagram.com/reel/A/", "target_lang": "xx"}).status_code, 400)
        self.assertEqual(self.client.get("/api/jobs/nope").status_code, 404)

    def test_password_is_enforced_only_when_configured(self):
        server.run_stage = fake_stage()
        server.APP_PASSWORD = "secret"
        body = {"url": "instagram.com/reel/A/"}
        self.assertTrue(self.client.get("/api/config").json()["password_required"])
        self.assertEqual(self.client.post("/api/jobs", json=body).status_code, 401)
        self.assertEqual(self.client.post("/api/jobs", json=body, headers={"X-App-Password": "secret"}).status_code, 200)

    def test_serves_frontend(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("影片字幕翻譯", res.text)


if __name__ == "__main__":
    unittest.main()
