"""Picking the few moments per video that get the close look, and Find 3 more."""
import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("CLIPPZZ_DATA", tempfile.mkdtemp())
os.environ.setdefault("CLIPPZZ_WORK", tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

from clippzz import db, ranker, web, worker  # noqa: E402


def fake_response(payload):
    return SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="thinking", thinking="..."),
                 SimpleNamespace(type="text", text=json.dumps(payload))],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=100,
                              cache_read_input_tokens=0, cache_creation_input_tokens=0))


class PickTest(unittest.TestCase):
    def test_keeps_known_ids_best_first_without_repeats(self):
        proposals = [{"id": i, "start_s": 1000.0 - 100 * i, "end_s": 1030.0 - 100 * i, "scout_kind": "fail",
                      "scout_score": 50 + i, "scout_summary": f"thing {i}", "scout_why": "funny"}
                     for i in range(1, 6)]
        fake = mock.Mock()
        fake.messages.create.return_value = fake_response({"picks": [
            {"id": 4, "why": "a"}, {"id": 99, "why": "made up"}, {"id": 4, "why": "again"},
            {"id": 2, "why": "b"}, {"id": 5, "why": "c"}]})
        levels = [-40.0] * 1000
        levels[905:912] = [-5.0] * 7        # moment 1 (900 to 930 s) holds the loudest seconds
        with mock.patch.object(ranker, "client", return_value=fake):
            picks, tin, tout = ranker.pick_moments({"channel": "IShowSpeed", "title": "GTA 6"},
                                                   proposals, 2, levels)
        self.assertEqual(picks, [(4, "a"), (2, "b")])
        self.assertEqual((tin, tout), (1000, 100))
        kw = fake.messages.create.call_args.kwargs
        self.assertIn("come mostly for IShowSpeed", kw["system"])
        listed = kw["messages"][0]["content"]
        self.assertLess(listed.index("[5]"), listed.index("[1]"))  # in the order they happen
        self.assertIn("[1] at 0:15:00, 30s, loud 7s,", listed)
        self.assertIn("[2] at 0:13:20, 30s, loud 0s,", listed)


class PickAndJudgeTest(unittest.TestCase):
    RANKING = (3, 1, 6, 0, 2)   # the picker's order, as indexes into self.ids

    def setUp(self):
        self.vid = f"p{int(time.time() * 1e6) % 10**10:010d}"
        with db.session() as conn:
            db.add_vod(conn, self.vid, f"https://www.youtube.com/watch?v={self.vid}")
            self.ids = [conn.execute(
                "INSERT INTO moments (vod_id, start_s, end_s, scout_score, scout_kind, scout_summary, scout_why)"
                " VALUES (?,?,?,?,?,?,?)", (self.vid, 100.0 * i, 100.0 * i + 30, 60 + i, "fail", f"m{i}", "why")
            ).lastrowid for i in range(8)]

    def run_worker(self, verdicts=None):
        """Runs pick and judge once. The judge gives each moment its verdict in
        verdicts (default "maybe"). Returns (ids in judging order, the pick mock)."""
        verdicts = verdicts or {}
        judged = []

        def judge(meta, m, text, frames):
            judged.append(m["id"])
            return ({"score": 70, "verdict": verdicts.get(m["id"], "maybe"), "joke": "j", "title": "t",
                     "mood": "fail", "visual": "v", "edit_ideas": [], "flags": [],
                     "start_s": m["start_s"], "end_s": m["end_s"]}, 10, 10)

        ranking = [(self.ids[k], "why") for k in self.RANKING]
        # The budget check is off: other tests record spending in this shared scratch database.
        with db.session() as conn, mock.patch.object(worker, "check_budget"), \
                mock.patch.object(ranker, "pick_moments", return_value=(ranking, 10, 10)) as pick, \
                mock.patch.object(ranker, "judge_moment", side_effect=judge), \
                mock.patch.object(worker.sources, "frames", return_value=[]):
            vod = conn.execute("SELECT * FROM vods WHERE id=?", (self.vid,)).fetchone()
            worker.pick_and_judge(conn, vod, {"channel": "IShowSpeed", "title": "GTA 6"}, {"lines": []}, [])
        return judged, pick

    def ids_at(self, *indexes):
        return [self.ids[k] for k in indexes]

    def test_judges_the_picks_in_order_and_stops_at_three(self):
        judged, pick = self.run_worker()
        self.assertEqual(judged, self.ids_at(3, 1, 6))
        pick.assert_called_once()
        with db.session() as conn:
            ranks = dict(conn.execute("SELECT id, pick_rank FROM moments WHERE vod_id=?", (self.vid,)).fetchall())
        self.assertEqual([ranks[i] for i in self.ids_at(*self.RANKING)], [1, 2, 3, 4, 5])

    def test_a_skipped_pick_is_replaced_by_the_next(self):
        judged, _ = self.run_worker({self.ids[1]: "skip"})
        self.assertEqual(judged, self.ids_at(3, 1, 6, 0))

    def test_gives_up_after_two_spares(self):
        judged, _ = self.run_worker({i: "skip" for i in self.ids})
        self.assertEqual(judged, self.ids_at(3, 1, 6, 0, 2))

    def test_find_more_carries_on_down_the_ranking(self):
        self.run_worker()
        client = TestClient(web.app)
        with db.session() as conn:
            db.set_state(conn, self.vid, "done", "3 worth a look")
        self.assertIn(f'action="/vod/{self.vid}/more"', client.get(f"/vod/{self.vid}").text)
        client.post(f"/vod/{self.vid}/more")
        with db.session() as conn:
            vod = conn.execute("SELECT * FROM vods WHERE id=?", (self.vid,)).fetchone()
        self.assertEqual((vod["state"], db.wanted(vod)), ("queued", 6))

        judged, pick = self.run_worker()
        # Two ranked moments were left, so no new pick: those first, then the scout's best.
        self.assertEqual(judged, self.ids_at(0, 2, 7))
        pick.assert_not_called()

    def test_find_more_waits_for_a_finished_video(self):
        TestClient(web.app).post(f"/vod/{self.vid}/more")   # still queued, never scanned
        with db.session() as conn:
            vod = conn.execute("SELECT * FROM vods WHERE id=?", (self.vid,)).fetchone()
        self.assertIsNone(vod["want_moments"])


class JudgePromptTest(unittest.TestCase):
    def test_judge_hears_when_and_where_the_video_came_out(self):
        fake = mock.Mock()
        fake.beta.messages.create.return_value = fake_response({
            "joke": "j", "visual": "v", "verdict": "maybe", "score": 60, "start_s": 100.0, "end_s": 130.0,
            "title": "t", "mood": "fail", "edit_ideas": [], "flags": ["none"]})
        moment = {"start_s": 100.0, "end_s": 130.0, "scout_kind": "fail", "scout_summary": "s", "scout_why": "w"}
        with mock.patch.object(ranker, "client", return_value=fake):
            j, _, _ = ranker.judge_moment({"channel": "IShowSpeed", "title": "GTA 6", "published": "20261120"},
                                          moment, "[100.0] hi", [])
        kw = fake.beta.messages.create.call_args.kwargs
        self.assertIn("Published on 2026-11-20 on IShowSpeed's own YouTube channel.",
                      kw["messages"][0]["content"][0]["text"])
        self.assertIn("own published stream is never leaked", kw["system"])
        self.assertEqual(j["flags"], [])


class WorkerOrderTest(unittest.TestCase):
    def test_an_approved_clip_goes_before_a_scan(self):
        with db.session() as conn:
            vid = f"q{int(time.time() * 1e6) % 10**10:010d}"
            db.add_vod(conn, vid, f"https://www.youtube.com/watch?v={vid}")     # a scan waiting
            mid = conn.execute("INSERT INTO moments (vod_id, start_s, end_s) VALUES (?, 1, 30)", (vid,)).lastrowid
            db.add_clip(conn, mid)                                               # and an approved clip
            with mock.patch.object(worker, "run_clip") as run_clip, \
                    mock.patch.object(worker, "process") as process:
                self.assertTrue(worker.run_once(conn))
        run_clip.assert_called_once()
        process.assert_not_called()


class ReviewOrderTest(unittest.TestCase):
    def test_newest_video_first(self):
        soon = time.time() + 1000   # newer than every other test's video, so both make the top 20
        with db.session() as conn:
            for vid, created, score, title in (("oldvideo001", soon, 90, "Old but strong"),
                                               ("newvideo001", soon + 1000, 60, "New but weaker")):
                db.add_vod(conn, vid, f"https://www.youtube.com/watch?v={vid}")
                conn.execute("UPDATE vods SET created_at=?, state='done' WHERE id=?", (created, vid))
                conn.execute("INSERT INTO moments (vod_id, start_s, end_s, judged, judge_score, verdict, title, flags)"
                             " VALUES (?, 10, 40, 1, ?, 'maybe', ?, '[]')", (vid, score, title))
        home = TestClient(web.app).get("/").text
        self.assertLess(home.index("New but weaker"), home.index("Old but strong"))


if __name__ == "__main__":
    unittest.main()
