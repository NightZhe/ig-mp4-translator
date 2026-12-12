import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.common import UserError, text_width
from pipeline.download import blocked, cookie_text, explain, normalize_url, parse_url
from pipeline.render import ass_time, build_ass, build_srt, srt_time, wrap
from pipeline.transcribe import MAX_WIDTH, build_cues


class UrlTest(unittest.TestCase):
    def test_strips_tracking_and_normalizes_host(self):
        self.assertEqual(
            normalize_url("https://instagram.com/reel/ABC123/?igsh=xyz&utm=1"),
            "https://www.instagram.com/reel/ABC123/",
        )
        self.assertEqual(normalize_url("www.instagram.com/p/XYZ/"), "https://www.instagram.com/p/XYZ/")

    def test_rejects_other_sites_and_lookalikes(self):
        for bad in ("https://example.com/reel/1", "https://instagram.com.evil.io/reel/1", "https://www.instagram.com/", ""):
            with self.assertRaises(UserError):
                normalize_url(bad)


    def test_youtube_links_are_recognized_in_every_common_form(self):
        expected = {"site": "yt", "code": "s67KyXPtJs8", "url": "https://www.youtube.com/watch?v=s67KyXPtJs8"}
        for raw in (
            "https://www.youtube.com/watch?v=s67KyXPtJs8",
            "https://www.youtube.com/watch?v=s67KyXPtJs8&list=PLabc&index=3&t=42s",
            "https://youtu.be/s67KyXPtJs8?si=tracking",
            "m.youtube.com/watch?v=s67KyXPtJs8",
            "https://www.youtube.com/shorts/s67KyXPtJs8?feature=share",
            "https://www.youtube.com/live/s67KyXPtJs8",
            "https://www.youtube.com/embed/s67KyXPtJs8",
        ):
            self.assertEqual(parse_url(raw), expected, raw)

    def test_instagram_link_reports_site_and_code(self):
        self.assertEqual(
            parse_url("https://www.instagram.com/someone/reel/DAbc_12-x/?igsh=1"),
            {"site": "ig", "code": "DAbc_12-x", "url": "https://www.instagram.com/someone/reel/DAbc_12-x/"},
        )

    def test_rejects_youtube_links_without_a_video(self):
        for bad in (
            "https://www.youtube.com/",
            "https://www.youtube.com/@somechannel",
            "https://www.youtube.com/playlist?list=PLabc",
            "https://www.youtube.com/watch?v=short",
            "https://youtu.be/",
            "https://youtube.com.evil.io/watch?v=s67KyXPtJs8",
        ):
            with self.assertRaises(UserError, msg=bad):
                parse_url(bad)


    def test_youtube_refusals_point_to_cookies(self):
        for msg in (
            "ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies",
            "ERROR: [youtube] abc: Video unavailable. This content isn’t available.",
        ):
            self.assertIn("YT_COOKIES", explain("yt", Exception(msg)), msg)
        self.assertNotIn("COOKIES", explain("yt", Exception("ERROR: [youtube] abc: Private video. Sign in if you've been granted access")))


    def test_only_ip_refusals_trigger_the_fallback_clients(self):
        self.assertTrue(blocked(Exception("Sign in to confirm you’re not a bot")))
        self.assertTrue(blocked(Exception("Video unavailable. This content isn’t available.")))
        self.assertFalse(blocked(Exception("Private video. Sign in if you've been granted access")))
        self.assertFalse(blocked(Exception("This video has been removed by the uploader")))

    def test_cookies_pasted_into_a_web_form_are_repaired(self):
        good = "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t1800000000\tSID\tabc=def\n#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN\tx y\n"
        self.assertEqual(cookie_text(good), good)
        self.assertEqual(cookie_text(good.replace("\t", "    ")), good)  # Tab 被換成空白
        self.assertEqual(cookie_text(good.strip().replace("\n", "\\n").replace("\t", "\\t")), good)  # 換行變成字面的 \n
        self.assertEqual(cookie_text("# comment\n\n.youtube.com\tTRUE\t/\tFALSE\t0\tEMPTY\n").splitlines()[1].count("\t"), 6)


class CueTest(unittest.TestCase):
    def test_long_segment_is_split_at_punctuation(self):
        words = [{"start": i * 0.3, "end": i * 0.3 + 0.25, "text": ch} for i, ch in enumerate("今天天氣很好，我們一起去公園散步吧然後再去喝一杯咖啡聊聊天好不好呀")]
        cues = build_cues([{"start": 0, "end": 10, "text": "", "words": words}])
        self.assertGreater(len(cues), 1)
        self.assertTrue(cues[0]["text"].endswith("，"))
        self.assertEqual("".join(c["text"] for c in cues), "".join(w["text"] for w in words))
        for c in cues:
            self.assertLessEqual(text_width(c["text"]), MAX_WIDTH)

    def test_sentence_split_across_segments_is_rejoined(self):
        def seg(start, text):
            parts = text.split(" ")
            words = [{"start": start + i * 0.3, "end": start + i * 0.3 + 0.25, "text": " " + w} for i, w in enumerate(parts)]
            return {"start": start, "end": words[-1]["end"], "text": " " + text, "words": words}

        cues = build_cues([seg(0, "Hello everyone. Today I want to"), seg(1.8, "show you my favorite coffee shop.")])
        self.assertEqual([c["text"] for c in cues], ["Hello everyone.", "Today I want to show you my favorite coffee shop."])

    def test_short_cue_is_extended_without_overlap(self):
        cues = build_cues([
            {"start": 0.0, "end": 0.3, "text": "嗨", "words": []},
            {"start": 0.6, "end": 2.0, "text": "你好嗎", "words": []},
        ])
        self.assertGreater(cues[0]["end"], 0.3)
        self.assertLess(cues[0]["end"], cues[1]["start"])


class RenderTest(unittest.TestCase):
    def test_wrap_balances_lines_and_respects_width(self):
        lines = wrap("매장 분위기가 매우 편안해서 오후 내내 컴퓨터를 가지고 일하기 딱 좋아요", 35)
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(text_width(l) <= 35 for l in lines))
        self.assertGreater(text_width(lines[-1]), 10)  # 最後一行不是孤字
        self.assertEqual(wrap("짧은 문장", 35), ["짧은 문장"])

    def test_default_position_sits_below_burned_in_captions(self):
        cues = [{"start": 0, "end": 2, "text": "原文", "translation": "번역"}]

        def margin_v(**kw):
            style = [l for l in build_ass(cues, 1080, 1920, "ko", **kw).splitlines() if l.startswith("Style:")][0]
            return int(style.split(",")[21])

        self.assertLess(margin_v(), 1920 * 0.05)  # 預設貼近底部
        self.assertGreater(margin_v(position="bottom"), 1920 * 0.1)

    def test_timestamps(self):
        self.assertEqual(ass_time(3723.456), "1:02:03.46")
        self.assertEqual(srt_time(3723.456), "01:02:03,456")

    def test_ass_escapes_override_braces_and_adds_original_line(self):
        cues = [{"start": 0, "end": 2, "text": "原文 {\\an8}", "translation": "번역 {\\b1}"}]
        ass = build_ass(cues, 1080, 1920, "ko", bilingual=True, position="bottom")
        dialogue = [l for l in ass.splitlines() if l.startswith("Dialogue")][0]
        self.assertIn("번역 (b1)", dialogue)
        self.assertIn("原文 (an8)", dialogue)
        self.assertIn("Noto Sans CJK KR", ass)
        self.assertIn("1\n00:00:00,000 --> 00:00:02,000\n번역 {\\b1}\n", build_srt(cues, "translation"))


if __name__ == "__main__":
    unittest.main()
