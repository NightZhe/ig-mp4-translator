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
        if stage == "translate":
            data = {"language": "zh", "engine": "google", "cues": [{"text": "你好", "translation": "안녕하세요"}]}
            (job.dir / "translated.json").write_text(json.dumps(data), encoding="utf-8")
        if stage == "render":
            (job.dir / "output.mp4").write_bytes(b"\0" * 2048)
            (job.dir / f"subtitles.{job.options['target_lang']}.srt").write_text("1\n", encoding="utf-8")
        return None

    return run


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.original = (server.run_stage, server.APP_PASSWORD)
        server.jobs.clear()
        self.ctx = TestClient(server.app)
        self.client = self.ctx.__enter__()

    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        server.run_stage, server.APP_PASSWORD = self.original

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
