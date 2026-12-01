"""Checks for the clip editor's pure parts: timeline maths, captions, crops,
plan tidying and the ffmpeg command. No network, no API key, no ffmpeg run.
"""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("CLIPPZZ_DATA", tempfile.mkdtemp())
os.environ.setdefault("CLIPPZZ_WORK", tempfile.mkdtemp())

from clippzz import captions, clipper, config, emoji, planner, render, sounds  # noqa: E402

BEATS = [{"start_s": 10.0, "end_s": 12.0}, {"start_s": 20.0, "end_s": 21.5, "zoom": 1.3}]


class TimelineTest(unittest.TestCase):
    def test_beats_join_end_to_end(self):
        beats = render.build_timeline(BEATS)
        self.assertEqual([(b.out_s, round(b.dur, 3)) for b in beats], [(0.0, 2.0), (2.0, 1.5)])
        self.assertAlmostEqual(render.total(beats), 3.5)

    def test_section_time_to_output_time(self):
        beats = render.build_timeline(BEATS)
        self.assertAlmostEqual(render.to_out(11.0, beats), 1.0)
        self.assertAlmostEqual(render.to_out(20.5, beats), 2.5)
        self.assertIsNone(render.to_out(15.0, beats))              # in the cut
        self.assertAlmostEqual(render.to_out(15.0, beats, "next"), 2.0)
        self.assertAlmostEqual(render.to_out(15.0, beats, "prev"), 2.0)
        self.assertAlmostEqual(render.to_out(5.0, beats, "next"), 0.0)
        self.assertIsNone(render.to_out(5.0, beats, "prev"))

    def test_durations_are_whole_frames(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 1.017}])
        self.assertAlmostEqual(beats[0].dur * render.FPS, round(beats[0].dur * render.FPS), places=6)


class CaptionTest(unittest.TestCase):
    def test_words_pair_up_and_colours_change_by_phrase(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 10.0}])
        words = [[0.0, 0.2, "Look"], [0.25, 0.4, "at"], [0.45, 0.9, "my"], [0.95, 1.5, "stomach."],
                 [3.0, 3.3, "Chai,"], [3.35, 3.8, "fuck"], [3.85, 4.2, "you!"]]
        ev = render.speech_events(words, beats, {"Chai": "Kai"})
        self.assertEqual([e.text for e in ev], ["LOOK AT", "MY", "STOMACH", "KAI", "F*CK", "YOU!"])
        self.assertEqual(ev[0].colour, ev[2].colour)
        self.assertNotEqual(ev[2].colour, ev[3].colour)
        self.assertTrue(all(a.end <= b.start + 1e-9 for a, b in zip(ev, ev[1:])))

    def test_words_outside_beats_and_slurs_are_dropped(self):
        beats = render.build_timeline([{"start_s": 1.0, "end_s": 2.0}])
        words = [[0.2, 0.5, "before"], [1.2, 1.5, "niggas"], [1.6, 1.9, "inside"], [2.5, 2.8, "after"]]
        self.assertEqual([e.text for e in render.speech_events(words, beats)], ["INSIDE"])

    def test_phrase_fixes_replace_misheard_words(self):
        words = [[1.0, 1.2, "Bro,"], [1.3, 1.5, "you're"], [1.5, 1.7, "my"], [1.7, 1.9, "food"],
                 [1.9, 2.3, "bank!"], [3.0, 3.2, "Chai"]]
        fixed = render.apply_fixes(words, [("you're my food bank", "give me my food back"), ("chai", "Kai")])
        self.assertEqual([w[2] for w in fixed], ["Bro,", "give", "me", "my", "food", "back!", "Kai"])
        self.assertAlmostEqual(fixed[1][0], 1.3)
        self.assertAlmostEqual(fixed[5][1], 2.3)

    def test_fast_words_are_paired_so_they_stay_readable(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 5.0}])
        words = [[0.0, 0.1, "run"], [0.12, 0.3, "all"], [0.32, 0.45, "the"], [0.5, 1.2, "way"]]
        ev = render.speech_events(words, beats)
        self.assertEqual([e.text for e in ev], ["RUN ALL", "THE WAY"])

    def test_a_caption_never_lingers(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 5.0}])
        ev = render.speech_events([[0.5, 3.5, "Who?"]], beats)
        self.assertAlmostEqual(ev[0].end - ev[0].start, render.MAX_CAPTION_S)

    def test_loud_phrase_endings_get_an_exclamation(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 5.0}])
        words = [[0.0, 0.3, "give"], [0.35, 0.5, "me"], [0.55, 0.9, "food"]]
        ev = render.speech_events(words, beats, loud=lambda t: True)
        self.assertEqual(ev[-1].text, "FOOD!")

    def test_stage_direction_moves_up_over_speech(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 4.0}])
        speech = render.speech_events([[1.0, 1.4, "bro"]], beats)
        stage = render.stage_events([{"start_s": 0.8, "end_s": 2.0, "text": "steals plate", "color": "pink"},
                                     {"start_s": 3.0, "end_s": 3.9, "text": "*runs*", "color": "nope"}], beats)
        render.place(speech, stage)
        self.assertEqual([s.text for s in stage], ["*STEALS PLATE*", "*RUNS*"])
        self.assertEqual(stage[0].y, render.STAGE_Y_ABOVE)
        self.assertEqual(stage[1].y, render.CAPTION_Y)
        self.assertEqual(stage[1].colour, "white")

    def test_a_long_stage_direction_over_speech_moves_up_a_line_more(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 4.0}])
        speech = render.speech_events([[1.0, 1.4, "bro"]], beats)
        stage = render.stage_events([{"start_s": 0.8, "end_s": 2.0, "color": "white",
                                      "text": "speed trying to escape the cops again"}], beats)
        render.place(speech, stage)
        self.assertLess(stage[0].y, render.STAGE_Y_ABOVE)
        # The one that wrapped in clip 9 is now sized to stay on one line.
        text = "*CLEAN GET AWAY*"
        self.assertEqual(render._lines(text, render._size(text, render.STAGE_SIZE)), 1)

    def test_closing_stage_direction_stays_readable(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 3.0}])
        stage = render.stage_events([{"start_s": 2.8, "end_s": 3.5, "text": "plate secured", "color": "cyan"}], beats)
        self.assertAlmostEqual(stage[0].end, 3.0)
        self.assertAlmostEqual(stage[0].start, 2.4)

    def test_ass_document(self):
        doc = render.ass_document([render.Event(1.234, 2.5, "HEY {X}", "yellow")])
        self.assertIn("PlayResY: 1920", doc)
        self.assertIn("Dialogue: 0,0:00:01.23,0:00:02.50,Cap,,0,0,0,,", doc)
        self.assertIn("\\c&H1FE6FF&", doc)
        self.assertIn("HEY (X)", doc)


class CropTest(unittest.TestCase):
    def test_full_height_window_on_16_9(self):
        self.assertEqual(render.crop_box(1920, 1080, 0.5, 0.5, 1.0), (606, 1080, 657, 0))

    def test_window_stays_inside_the_frame(self):
        cw, ch, x, y = render.crop_box(1920, 1080, 0.0, 0.0, 1.5)
        self.assertEqual((x, y), (0, 0))
        cw, ch, x, y = render.crop_box(1920, 1080, 1.0, 1.0, 1.5)
        self.assertEqual((x + cw, y + ch), (1920, 1080))


class HitTest(unittest.TestCase):
    def test_flashes_are_spaced_and_mapped(self):
        beats = render.build_timeline([{"start_s": 0.0, "end_s": 5.0}])
        hits = render.hit_events([{"at_s": 1.0, "kind": "green", "length_s": 0.15},
                                  {"at_s": 1.2, "kind": "red", "length_s": 0.15},
                                  {"at_s": 2.0, "kind": "bw", "length_s": 9},
                                  {"at_s": 3.0, "kind": "purple", "length_s": 0.1}], beats)
        self.assertEqual([(h.kind, h.start, h.end) for h in hits], [("green", 1.0, 1.15), ("bw", 2.0, 4.5)])
        win = render.hit_events([{"at_s": 1.0, "kind": "green", "length_s": 0.15},
                                 {"at_s": 1.1, "kind": "win", "length_s": 1.5}], beats)
        self.assertEqual([(h.kind, h.end) for h in win], [("green", 1.15), ("win", 2.6)])


class PlanTidyTest(unittest.TestCase):
    def test_edges_leave_words_and_beats_do_not_overlap(self):
        words = [[1.0, 1.6, "hello"], [5.0, 5.2, "yo"]]
        plan = planner.tidy({"beats": [
            {"start_s": 1.1, "end_s": 3.0, "focus_x": 2, "focus_y": 0.4, "zoom": 3},
            {"start_s": 2.5, "end_s": 5.15, "focus_x": 0.5, "focus_y": 0.4, "zoom": 1},
            {"start_s": 9.0, "end_s": 99.0, "focus_x": 0.5, "focus_y": 0.4, "zoom": 1},
        ]}, words, duration=12.0)
        b = plan["beats"]
        self.assertAlmostEqual(b[0]["start_s"], 0.97)  # took the whole word "hello"
        self.assertEqual((b[0]["focus_x"], b[0]["zoom"]), (1.0, 3.0))
        self.assertEqual(b[0]["layout"], "single")      # stack needs both boxes
        self.assertEqual(b[1]["start_s"], 3.0)          # no overlap with beat 1
        self.assertAlmostEqual(b[1]["end_s"], 5.25)     # finished the word "yo"
        self.assertEqual(b[2]["end_s"], 12.0)           # inside the section

    def test_stack_needs_two_boxes_and_ending_is_clamped(self):
        plan = planner.tidy({"beats": [
            {"start_s": 0, "end_s": 2, "layout": "stack", "top_box": [0, 0, 0.2, 0.3],
             "bottom_box": [0.8, 0, 1.0, 0.3]},
            {"start_s": 2, "end_s": 4, "layout": "stack", "top_box": [0, 0, 0.2, 0.3], "bottom_box": [1, 2]},
        ], "ending": {"freeze_s": 9, "tint": "purple"}}, [], duration=10.0)
        self.assertEqual([b["layout"] for b in plan["beats"]], ["stack", "single"])
        self.assertEqual(plan["ending"]["freeze_s"], 3.5)
        self.assertEqual(plan["ending"]["tint"], "none")

    def test_schema_lists_the_library(self):
        sch = planner.schema(["vine boom"], ["goofy"])
        props = sch["properties"]
        self.assertEqual(props["sounds"]["items"]["properties"]["name"]["enum"], ["vine boom"])
        self.assertEqual(props["music"]["enum"], ["none", "goofy"])
        self.assertIn("💀", props["stickers"]["items"]["properties"]["emoji"]["enum"])
        empty = planner.schema([], [])
        self.assertEqual(empty["properties"]["sounds"]["items"]["properties"]["name"]["enum"], ["none"])
        self.assertIn("none available yet", planner.system_prompt([], []))

    def test_format_ranges(self):
        self.assertEqual(planner.format_ranges([1.0, 1.5, 2.0, 7.5]), "1.0-2.5, 7.5-8.0")
        self.assertEqual(planner.format_ranges([]), "(none stand out)")


class PauseTest(unittest.TestCase):
    """The meme pause: the picture freezes mid-clip, a sound plays on it."""

    def beats(self):
        return render.build_timeline([{"start_s": 10.0, "end_s": 12.0}, {"start_s": 20.0, "end_s": 21.0}])

    def test_a_pause_splits_its_shot_and_moves_the_rest_later(self):
        beats, paused = render.apply_pauses(self.beats(), [{"at_s": 11.0, "hold_s": 0.8, "sound": "vine boom"}])
        self.assertEqual([(b.src_s, b.src_e, b.hold) for b in beats],
                         [(10.0, 11.0, 0.8), (11.0, 12.0, 0.0), (20.0, 21.0, 0.0)])
        self.assertEqual([b.out_s for b in beats], [0.0, 1.8, 2.8])
        self.assertAlmostEqual(render.total(beats), 3.8)
        self.assertEqual(render.to_out(11.0, beats), 1.0)   # the frozen frame starts here
        self.assertAlmostEqual(render.to_out(20.5, beats), 3.3)   # later moments move 0.8 s later
        self.assertIs(paused[0][0], beats[0])

    def test_pauses_at_a_cut_and_in_a_gap(self):
        beats, paused = render.apply_pauses(self.beats(), [
            {"at_s": 15.0, "hold_s": 0.8},   # in a cut gap: dropped
            {"at_s": 12.0, "hold_s": 0.5},   # the end of the first shot: holds it
            {"at_s": 20.0, "hold_s": 3.0}])  # the start of the next shot: holds the one before; at most 1.5 s
        self.assertEqual(len(beats), 2)
        self.assertAlmostEqual(beats[0].hold, 2.0)
        self.assertEqual(len(paused), 2)

    def test_the_command_freezes_the_picture_and_silences_the_stream(self):
        beats, _ = render.apply_pauses(self.beats(), [{"at_s": 11.0, "hold_s": 0.8}])
        cmd = render.ffmpeg_command(Path("src.mp4"), beats, [], [], {}, Path("c.ass"), Path("o.mp4"), 1920, 1080)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("format=yuv420p,tpad=stop_mode=clone:stop_duration=0.8000[v0]", graph)
        self.assertIn("apad=whole_dur=1.8000", graph)
        self.assertNotIn("[v1]tpad", graph)
        self.assertEqual(cmd[cmd.index("-t", cmd.index("-filter_complex")) + 1], "3.800")

    def test_the_last_words_stay_up_through_the_pause(self):
        beats, _ = render.apply_pauses(self.beats(), [{"at_s": 11.0, "hold_s": 0.8}])
        ev = render.speech_events([[10.5, 10.9, "my"], [10.9, 11.0, "bro"]], beats)
        self.assertEqual(ev[-1].text, "MY BRO")
        self.assertAlmostEqual(ev[-1].end, 1.8)
        # Only the last caption holds; the one before it still gives way (clip 12: "GBRO?Y").
        ev = render.speech_events([[10.2, 10.4, "got"], [10.4, 10.6, "my"], [10.75, 11.0, "bro?"]], beats)
        self.assertEqual([e.text for e in ev], ["GOT MY", "BRO?"])
        self.assertLessEqual(ev[0].end, ev[1].start)
        self.assertAlmostEqual(ev[1].end, 1.8)

    def test_the_planner_keeps_pauses_inside_kept_shots(self):
        plan = planner.tidy({"beats": [{"start_s": 1.0, "end_s": 3.0}], "pauses": [
            {"at_s": 2.0, "hold_s": 0.8, "sound": "vine boom"},
            {"at_s": 2.2, "hold_s": 9, "sound": "none"},     # on top of the last one
            {"at_s": 5.0, "hold_s": 0.8, "sound": "none"}]}, [], 10.0)
        self.assertEqual(plan["pauses"], [{"at_s": 2.0, "hold_s": 0.8, "sound": "vine boom"}])


class CaptionCrossCheckTest(unittest.TestCase):
    def test_youtube_words_win_where_the_two_disagree(self):
        whisper = [[0.0, 0.3, "you're"], [0.3, 0.5, "my"], [0.5, 0.8, "food"], [0.8, 1.1, "bank,"],
                   [2.0, 2.4, "I'm"], [2.4, 2.6, "not"], [2.6, 3.0, "playin'."]]
        yt = [(0.0, "GIVE"), (0.3, "MY"), (0.5, "FOOD"), (0.8, "BACK."), (1.0, "[laughter]"),
              (2.1, "I'M"), (2.4, "NOT"), (2.7, "PLAYING,")]
        merged, diffs = captions.reconcile(whisper, captions.youtube_words(
            [(100 + t, w) for t, w in yt], 100.0, 10.0))
        self.assertEqual([w[2] for w in merged], ["GIVE", "my", "food", "BACK.", "I'm", "not", "PLAYING,"])
        self.assertEqual(merged[0][:2], [0.0, 0.3])  # whisper's timing kept
        self.assertEqual([(d[2], d[3]) for d in diffs], [("you're", "GIVE"), ("bank,", "BACK."),
                                                         ("playin'.", "PLAYING,")])

    def test_a_line_only_youtube_heard_is_added_where_whisper_heard_nothing(self):
        # Clip 12: whisper dropped "but why they got my bro?", screamed between two lines it heard.
        whisper = [[0.0, 0.4, "they"], [0.4, 0.6, "got"], [0.6, 1.0, "tigers"], [5.0, 5.3, "hell"], [5.3, 5.6, "no"]]
        yt = [(0.0, "they"), (0.4, "got"), (0.6, "tigers"), (2.0, "why"), (2.2, "they"), (2.4, "got"),
              (2.6, "my"), (2.8, "bro?"), (5.0, "hell"), (5.3, "no")]
        merged, diffs = captions.reconcile(whisper, yt)
        self.assertEqual(" ".join(w[2] for w in merged), "they got tigers why they got my bro? hell no")
        self.assertEqual(merged[3][:2], [2.0, 2.2])
        self.assertEqual(merged[7][:2], [2.8, 3.4])
        self.assertIn((2.0, 3.4, "", "why they got my bro?"), diffs)

    def test_a_youtube_only_word_over_whispers_words_is_left_out(self):
        merged, _ = captions.reconcile([[0.0, 0.4, "hey"], [0.4, 1.0, "there"]],
                                       [(0.0, "hey"), (0.5, "um"), (0.7, "there")])
        self.assertEqual([w[2] for w in merged], ["hey", "there"])

    def test_words_whisper_timed_far_off_take_youtubes_times(self):
        # Clip 12: whisper put "locked up" 1.8 s before he said it.
        whisper = [[0.0, 0.3, "they"], [0.3, 0.6, "got"], [4.0, 4.4, "locked"], [4.4, 4.8, "up"]]
        yt = [(0.0, "they"), (0.3, "got"), (5.9, "locked"), (6.2, "up")]
        merged, _ = captions.reconcile(whisper, yt)
        self.assertEqual([w[:2] for w in merged], [[0.0, 0.3], [0.3, 0.6], [5.9, 6.2], [6.2, 6.6]])

    def test_far_apart_words_are_not_swapped(self):
        merged, diffs = captions.reconcile([[0.0, 0.3, "hello"]], [(9.0, "goodbye")])
        self.assertEqual(merged, [[0.0, 0.3, "hello"]])
        self.assertEqual(diffs, [])

    def test_frames_thin_out_around_the_moment(self):
        frames = [(i / 2, b"") for i in range(20)]  # 0.0 to 9.5 s, two a second
        kept = [t for t, _ in clipper.thin_frames(frames, [(3.0, 6.0)])]
        self.assertIn(3.5, kept)                     # inside: every frame
        self.assertNotIn(1.5, kept)                  # outside: one a second
        self.assertIn(1.0, kept)


class LayoutTest(unittest.TestCase):
    def test_box_window_covers_the_box_at_the_panel_shape(self):
        w, h, x, y = render.box_window(1920, 1080, [0.0, 0.0, 0.12, 0.18], render.W / render.PANEL_H)
        self.assertAlmostEqual(w / h, 1080 / 960, places=2)
        self.assertLessEqual(x, 0.0 * 1920)
        self.assertGreaterEqual(x + w, 0.12 * 1920)

    def test_points_map_into_the_right_panel(self):
        beat = render.build_timeline([{"start_s": 0, "end_s": 2, "layout": "stack",
                                       "top_box": [0.0, 0.0, 0.2, 0.3], "bottom_box": [0.8, 0.0, 1.0, 0.3]}])[0]
        _, y_top = render.map_point(beat, 0.1, 0.15, 1920, 1080)
        _, y_bottom = render.map_point(beat, 0.9, 0.15, 1920, 1080)
        self.assertLess(y_top, render.PANEL_H)
        self.assertGreater(y_bottom, render.PANEL_H)

    def test_stickers_land_inside_the_frame(self):
        beats = render.build_timeline([{"start_s": 0, "end_s": 3, "focus_x": 0.5, "focus_y": 0.5, "zoom": 1}])
        st = render.sticker_events([{"start_s": 1, "end_s": 2, "emoji": "💀", "x": 0.99, "y": 0.99,
                                     "size": "large"}, {"start_s": 1, "end_s": 2, "emoji": "🦄",
                                                        "x": 0.5, "y": 0.5, "size": "small"}], beats, 1920, 1080)
        self.assertEqual(len(st), 1)                 # unknown emoji dropped
        self.assertTrue(0 <= st[0].x <= render.W - st[0].size and 0 <= st[0].y <= render.H - st[0].size)


class LibraryTest(unittest.TestCase):
    def test_library_names_and_descriptions(self):
        lib = Path(tempfile.mkdtemp())
        (lib / "sounds").mkdir()
        (lib / "sounds" / "vine boom.mp3").write_bytes(b"x")
        (lib / "sounds" / "vine boom.txt").write_text("Deep boom: a stare.")
        (lib / "sounds" / "._vine boom.mp3").write_bytes(b"x")  # Mac metadata file, ignored
        old = config.LIBRARY_DIR
        config.LIBRARY_DIR = lib
        try:
            self.assertEqual(sounds.choices(), ["vine boom"])
            self.assertEqual(sounds.label("vine boom"), "vine boom (Deep boom: a stare.)")
            self.assertEqual(sounds.music(), {})
        finally:
            config.LIBRARY_DIR = old

    def test_app_songs_are_read_and_offered(self):
        lib = Path(tempfile.mkdtemp())
        (lib / "music").mkdir()
        (lib / "music" / "app songs.txt").write_text(
            "# comment\nblue (slowed down) by yung kai | wholesome moments | right before the chorus\n")
        old = config.LIBRARY_DIR
        config.LIBRARY_DIR = lib
        try:
            songs = sounds.app_songs()
            self.assertEqual(songs, [{"name": "blue (slowed down) by yung kai", "when": "wholesome moments",
                                      "part": "right before the chorus"}])
            sch = planner.schema([], [], [s["name"] for s in songs])
            self.assertIn("app: blue (slowed down) by yung kai", sch["properties"]["music"]["enum"])
            self.assertIn("in-app song", planner.system_prompt([], [], songs))
        finally:
            config.LIBRARY_DIR = old

    @unittest.skipUnless(Path(config.EMOJI_FONT).exists(), "emoji font not installed here")
    def test_emoji_draws(self):
        path = emoji.png("💀", 120, Path(tempfile.mkdtemp()))
        self.assertTrue(path.exists() and path.stat().st_size > 500)


class PanAndReframeTest(unittest.TestCase):
    def test_still_and_panning_crops(self):
        still = render.build_timeline([{"start_s": 0, "end_s": 2, "focus_x": 0.5, "focus_y": 0.5, "zoom": 1}])[0]
        self.assertEqual(render.crop_filter(still, 1920, 1080), "crop=606:1080:657:0")
        pan = render.build_timeline([{"start_s": 0, "end_s": 2, "focus_x": 0.3, "focus_y": 0.5, "zoom": 1,
                                      "focus_x_end": 0.8, "focus_y_end": 0.5}])[0]
        f = render.crop_filter(pan, 1920, 1080)
        self.assertTrue(f.startswith("crop=w=606:h=1080:x='273+"))
        self.assertIn("*t/2.000'", f)
        self.assertNotIn(",", f)                      # safe inside a filter chain

    def test_framed_pieces_cover_each_beat(self):
        beats = [{"start_s": 10.0, "end_s": 14.0, "shows": "serve and miss"},
                 {"start_s": 20.0, "end_s": 22.0, "shows": "laugh"}]
        framed = [{"start_s": 10.0, "end_s": 11.5, "focus_x": 0.5, "focus_y": 0.4},
                  {"start_s": 11.5, "end_s": 14.2, "focus_x": 0.8, "focus_y": 0.6, "focus_x_end": 0.6}]
        out = planner._fit_to_beats(framed, beats)
        self.assertEqual([(b["start_s"], b["end_s"]) for b in out], [(10.0, 11.5), (11.5, 14.0), (20.0, 22.0)])
        self.assertEqual(out[1]["focus_x"], 0.8)
        self.assertEqual(out[1]["shows"], "serve and miss")
        self.assertEqual(out[2]["shows"], "laugh")    # uncovered beat kept as it was


class CommandTest(unittest.TestCase):
    def test_ffmpeg_command(self):
        beats = render.build_timeline(BEATS)
        hits = [render.Hit(1.0, 1.15, "green")]
        cues = [render.Cue(2.0, "boom")]
        cmd = render.ffmpeg_command(Path("/w/src.mp4"), beats, hits, cues, {"boom": (Path("/w/boom.wav"), 0.8)},
                                    Path("/w/captions.ass"), Path("/w/out.mp4"), 1920, 1080)
        self.assertEqual(cmd.count("-i"), 3)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("concat=n=2:v=1:a=1[vc][ac]", graph)
        self.assertIn("enable='between(t,1.000,1.150)'", graph)
        self.assertIn("ass=/w/captions.ass", graph)
        self.assertIn("adelay=delays=2000:all=1", graph)
        self.assertIn("atrim=duration=1.500", graph)  # sound cut where the clip ends
        self.assertIn("amix=inputs=2", graph)
        self.assertEqual(cmd[-1], "/w/out.mp4")

    def test_freeze_stickers_music_and_stack(self):
        beats = render.build_timeline([{"start_s": 0, "end_s": 2, "layout": "stack",
                                        "top_box": [0, 0, 0.2, 0.3], "bottom_box": [0.8, 0, 1, 0.3]},
                                       {"start_s": 5, "end_s": 7}])
        sticker = render.Sticker(4.0, 6.0, "💀", 420, 330, 610)
        cmd = render.ffmpeg_command(Path("/w/src.mp4"), beats, [], [], {}, Path("/w/c.ass"), Path("/w/o.mp4"),
                                    1920, 1080, [(sticker, Path("/w/e.png"))], freeze_s=2.0, tint="warm",
                                    music=(Path("/w/m.mp3"), 0.2))
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("vstack=inputs=2", graph)
        self.assertIn("tpad=stop_mode=clone:stop_duration=2.000", graph)
        self.assertIn("enable='gte(t,4.000)'", graph)          # tint over the freeze
        self.assertIn("overlay=x=330:y=610", graph)
        self.assertIn("apad=whole_dur=6.000", graph)
        self.assertIn("sidechaincompress", graph)
        self.assertIn("-stream_loop", cmd)
        self.assertEqual(cmd[cmd.index("-t", cmd.index("-filter_complex")) + 1], "6.000")


if __name__ == "__main__":
    unittest.main()
