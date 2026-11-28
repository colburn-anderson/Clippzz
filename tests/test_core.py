"""Fast checks for the parts that need no network and no API key.
Run with:  python -m unittest discover tests
"""
import os
import tempfile
import unittest

os.environ.setdefault("CLIPPZZ_DATA", tempfile.mkdtemp())
os.environ.setdefault("CLIPPZZ_WORK", tempfile.mkdtemp())

from clippzz import db, ranker, sources  # noqa: E402


class SourcesTest(unittest.TestCase):
    def test_video_id(self):
        for url in ("https://www.youtube.com/watch?v=o0UeucVxYCA&t=10s",
                    "https://youtu.be/o0UeucVxYCA", "https://youtube.com/shorts/o0UeucVxYCA",
                    "https://www.youtube.com/live/o0UeucVxYCA?si=x", "o0UeucVxYCA"):
            self.assertEqual(sources.video_id(url), "o0UeucVxYCA")
        self.assertIsNone(sources.video_id("https://example.com/"))

    def test_parse_json3(self):
        data = {"events": [
            {"tStartMs": 1000, "segs": [{"utf8": ">> How"}, {"utf8": " do", "tOffsetMs": 80}]},
            {"tStartMs": 2000, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 3000},
            {"tStartMs": 3500, "segs": [{"utf8": "[screaming]"}]},
        ]}
        t = sources.parse_json3(data)
        self.assertEqual(t["lines"], [[1.0, ">> How do"], [3.5, "[screaming]"]])
        self.assertEqual(t["words"], [[1.0, ">> How"], [1.08, "do"], [3.5, "[screaming]"]])


class RankerTest(unittest.TestCase):
    def test_chunks_cover_everything_with_overlap(self):
        lines = [[float(t), f"line {t}"] for t in range(0, 1500, 10)]
        chunks = list(ranker.chunk_lines(lines, 1500, size=600, overlap=45))
        self.assertEqual([c[0] for c in chunks], [0.0, 600.0, 1200.0])
        seen = {l[0] for c in chunks for l in c[2]}
        self.assertEqual(seen, {l[0] for l in lines})
        self.assertIn([610.0, "line 610"], chunks[0][2])  # overlap into the next window

    def test_loud_lines_are_marked(self):
        levels = [-40.0] * 100
        levels[12] = -5.0
        text = ranker.format_lines([[10.0, "quiet"], [12.0, "LOUD"], [15.0, "quiet"]],
                                   levels, ranker.loud_threshold(levels, 0.02))
        self.assertEqual(text, "[10] quiet\n[12] LOUD !!\n[15] quiet")

    def test_dedupe_keeps_best_of_overlapping(self):
        ms = [{"start_s": 100, "end_s": 140, "score": 60}, {"start_s": 110, "end_s": 150, "score": 80},
              {"start_s": 300, "end_s": 330, "score": 50}]
        kept = ranker.dedupe(ms)
        self.assertEqual([(m["start_s"], m["score"]) for m in kept], [(110, 80), (300, 50)])


class DbTest(unittest.TestCase):
    def test_vod_lifecycle_and_spend(self):
        conn = db.connect()
        self.assertTrue(db.add_vod(conn, "abcdefghijk", "https://www.youtube.com/watch?v=abcdefghijk"))
        self.assertFalse(db.add_vod(conn, "abcdefghijk", "x"))
        self.assertEqual(db.next_vod(conn)["id"], "abcdefghijk")
        db.set_state(conn, "abcdefghijk", "done", "ok")
        self.assertIsNone(db.next_vod(conn))
        conn.execute("INSERT INTO moments (vod_id, start_s, end_s) VALUES ('abcdefghijk', 1, 2)")
        cid = db.add_clip(conn, 1)
        self.assertEqual(db.next_clip(conn)["id"], cid)
        db.set_clip(conn, cid, "working", "made by hand")
        self.assertIsNone(db.next_clip(conn))           # the worker leaves it alone
        self.assertEqual(db.requeue_interrupted_clips(conn), 1)
        self.assertEqual(db.next_clip(conn)["id"], cid)  # until a restart requeues it
        db.set_clip(conn, cid, "done", "ok", plan="{}")
        db.queue_rerender(conn, cid)
        row = db.next_clip(conn)
        self.assertEqual((row["id"], row["rerender"]), (cid, 1))
        db.set_setting(conn, "monthly_budget_usd", 30.0)
        db.set_setting(conn, "monthly_budget_usd", 25.0)
        self.assertEqual(float(db.get_setting(conn, "monthly_budget_usd")), 25.0)
        self.assertIsNone(db.get_setting(conn, "missing"))
        cost = db.record_usage(conn, "abcdefghijk", "judge", "claude-opus-5-5", 1_000_000, 100_000)
        self.assertAlmostEqual(cost, 6.0)
        self.assertAlmostEqual(db.month_spend(conn), 6.0)


class PostTextTest(unittest.TestCase):
    def test_post_parts_credit_by_handle_without_links(self):
        from clippzz.web import post_parts
        clip = {"title": "SPEED STEALS KAI CENAT'S WHOLE PLATE!!! \U0001F62D #ishowspeed #kaicenat",
                "music_credit": "\"Monkeys Spinning Monkeys\" by Kevin MacLeod (CC BY 4.0) https://x.org/by/4.0/",
                "plan": '{"premise": "Speed takes the whole plate."}'}
        vod = {"channel": "IShowSpeed", "channel_url": "https://www.youtube.com/channel/UCxyz",
               "url": "https://www.youtube.com/watch?v=Sm9Af2DPsqs"}
        post = post_parts(clip, vod, 24734.0)
        d = post["description"]
        self.assertEqual(d, "Speed takes the whole plate.\n\nCredit: @IShowSpeed @KaiCenat\n"
                            "Music: \"Monkeys Spinning Monkeys\" by Kevin MacLeod (CC BY 4.0)\n\n"
                            "#ishowspeed #kaicenat #funny #streamer #shorts")
        self.assertNotIn("http", d)
        self.assertNotIn("caption", post)          # Instagram is gone; Facebook has its own caption
        fb = post["facebook"]
        self.assertTrue(fb.startswith("Speed steals Kai Cenat's whole plate! \U0001F62D"))  # no ig_hook: title as a sentence
        self.assertIn("Credit: IShowSpeed, Kai Cenat", fb)
        self.assertIn("Music: \"Monkeys Spinning Monkeys\" by Kevin MacLeod (CC BY 4.0)", fb)
        self.assertIn("Follow Chat Clip That for a new clip every day", fb)
        self.assertTrue(fb.endswith("#ishowspeed #kaicenat #funny #streamer"))
        self.assertNotIn("@", fb)
        self.assertNotIn("#shorts", fb)
        hooked = post_parts({**clip, "plan": '{"ig_hook": "Speed took the WHOLE plate \U0001F62D"}'}, vod)
        self.assertTrue(hooked["facebook"].startswith("Speed took the WHOLE plate"))

    def test_the_game_in_a_title_becomes_a_hashtag(self):
        from clippzz.web import post_parts
        post = post_parts({"title": "SPEED'S PS5 CRASHED IN THE GTA 6 CHALLENGE!!! \U0001F480 #ishowspeed #kaicenat",
                           "music_credit": None, "plan": None},
                          {"channel": "IShowSpeed", "channel_url": None, "url": "https://www.youtube.com/watch?v=x"})
        self.assertTrue(post["facebook"].endswith("#ishowspeed #kaicenat #gta6 #funny"))
        self.assertIn("#ishowspeed #kaicenat #gta6 #funny #streamer #shorts", post["description"])

    def test_unknown_creator_uses_their_handle_or_name(self):
        from clippzz.web import post_parts
        post = post_parts({"title": "X!!!", "music_credit": None, "plan": None},
                          {"channel": "Someone", "channel_url": "https://www.youtube.com/@someone",
                           "url": "https://www.youtube.com/watch?v=abc"})
        self.assertIn("Credit: @someone", post["description"])
        self.assertNotIn("Music:", post["description"])


if __name__ == "__main__":
    unittest.main()
