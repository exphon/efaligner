import hashlib
import tempfile
import unittest
from pathlib import Path

import numpy as np
import parselmouth

from webapp.review import grid_for_review
from webapp.partial_alignment import PAD, EditConflict, edit_state, merge_region, outside, realign_region, revision, undo_region


class PartialAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="efaligner-partial-test-")
        self.root = Path(self.tmp.name)
        self.original = self.root / "original.TextGrid"
        self.patch = self.root / "patch.TextGrid"
        self.output = self.root / "merged.TextGrid"
        self.wav = self.root / "original.wav"
        call = parselmouth.praat.call
        original = parselmouth.TextGrid(0, 4, "phone word comments markers", "markers")
        for tier in (1, 2):
            for time in (.1234567890123456, 1.5, 2.876543210987654):
                call(original, "Insert boundary", tier, time)
            for index, label in enumerate(['앞 "인용"\n라벨', '앞부분', '수정 전', '뒷부분'], 1):
                call(original, "Set interval text", tier, index, label)
        call(original, "Set interval text", 3, 1, "주석은 전체 그대로")
        for time in (.5, 1.5, 3.5):
            call(original, "Insert point", 4, time, "표식")
        original.save_as_short_text_file(str(self.original))
        patch = parselmouth.TextGrid(0, 1, "phone word syllable utterance", "")
        for tier in range(1, 5):
            call(patch, "Insert boundary", tier, .25)
            call(patch, "Set interval text", tier, 2, "수정")
        patch.save_as_text_file(str(self.patch))
        parselmouth.Sound(np.zeros(4 * 22050), sampling_frequency=22050).save(str(self.wav), "WAV")

    def tearDown(self):
        self.tmp.cleanup()

    def test_crossing_intervals_preserve_exact_outside_times_labels_and_custom_tiers(self):
        original = grid_for_review(self.original)
        merge_region(self.original, self.patch, self.output, 1, 2, grid_for_review)
        merged = grid_for_review(self.output)
        self.assertEqual((original["xmin"], original["xmax"]), (merged["xmin"], merged["xmax"]))
        for old, new in zip(original["tiers"][:2], merged["tiers"][:2]):
            self.assertEqual(outside(old["intervals"], 1, 2), outside(new["intervals"], 1, 2))
            self.assertIn({"start": 1.25, "end": 2, "text": "수정"}, new["intervals"])
        self.assertEqual(original["tiers"][2:], merged["tiers"][2:])

    def test_extra_syllable_and_utterance_annotations_are_preserved(self):
        grid = parselmouth.read(str(self.original))
        for number, name in ((5, "syllable"), (6, "utterance")):
            parselmouth.praat.call(grid, "Insert interval tier", number, name)
            parselmouth.praat.call(grid, "Set interval text", number, 1, "Keep this annotation")
        grid.save_as_text_file(str(self.original))
        before = grid_for_review(self.original)
        merge_region(self.original, self.patch, self.output, 1, 2, grid_for_review)
        self.assertEqual(before["tiers"][2:], grid_for_review(self.output)["tiers"][2:])

    def test_only_crop_is_aligned_and_undo_restores_original_bytes(self):
        previous = self.original.read_bytes()
        audio_hash = revision(self.wav)
        seen = []
        def align(wav, text, out):
            sound = parselmouth.Sound(str(wav))
            self.assertEqual(sound.sampling_frequency, 16000)
            self.assertAlmostEqual(sound.xmax, 1 + 2 * PAD)
            # The selection sits between the two pads; here the source audio is digital silence.
            self.assertLess(np.abs(sound.values[0]).max(), 1e-3)
            self.assertEqual(sound.n_channels, 1)
            self.assertEqual(text.read_text(), "수정")
            seen.append(wav)
            out.write_bytes(self.patch.read_bytes())
            return True, "OK"
        realign_region(self.original, self.wav, 0, revision(self.original), 1, 2, "수정", align, grid_for_review)
        self.assertEqual(len(seen), 1)
        self.assertEqual(revision(self.wav), audio_hash)
        self.assertTrue(edit_state(self.original, 0)["can_undo"])
        self.assertEqual((self.root / '.edits/0/original.TextGrid').read_bytes(), previous)
        undo_region(self.original, 0, revision(self.original))
        self.assertEqual(self.original.read_bytes(), previous)
        self.assertFalse(edit_state(self.original, 0)["can_undo"])

    def test_forced_edge_silences_are_absorbed_and_patch_times_shifted_by_pad(self):
        call = parselmouth.praat.call
        # What the aligner returns for a padded crop: a late start, sil at both ends.
        patch = parselmouth.TextGrid(.0125, 1 + 2 * PAD - .0075, "phone word", "")
        for tier in (1, 2):
            for time in (.12, .6, 1.08):
                call(patch, "Insert boundary", tier, time)
            for index, label in enumerate(["sil", "A", "B", "sil"], 1):
                call(patch, "Set interval text", tier, index, label)
        patch.save_as_text_file(str(self.patch))
        merge_region(self.original, self.patch, self.output, 1, 2, grid_for_review, pad=PAD)
        for tier in grid_for_review(self.output)["tiers"][:2]:
            inside = [i for i in tier["intervals"] if i["end"] > 1 and i["start"] < 2]
            self.assertEqual([i["text"] for i in inside], ["A", "B"])
            self.assertEqual(inside[0]["start"], 1)
            self.assertEqual(inside[-1]["end"], 2)
            self.assertAlmostEqual(inside[0]["end"], 1.5)

    def test_utterance_tier_keeps_its_boundaries_and_output_is_utf8_short_format(self):
        grid = parselmouth.read(str(self.original))
        parselmouth.praat.call(grid, "Insert interval tier", 3, "utterance")
        parselmouth.praat.call(grid, "Set interval text", 3, 1, "전체 발화")
        grid.save_as_short_text_file(str(self.original))
        before = grid_for_review(self.original)
        merge_region(self.original, self.patch, self.output, 1, 2, grid_for_review)
        after = grid_for_review(self.output)
        self.assertEqual(before["tiers"][2], after["tiers"][2])
        raw = self.output.read_bytes()
        # Praat's short text format: plain UTF-8 (no UTF-16 BOM) and no "item [n]:" long-format lines.
        self.assertTrue(raw.startswith(b'File type = "ooTextFile"'), raw[:40])
        self.assertNotIn(b"item [", raw)
        self.assertIn("수정", raw.decode("utf-8"))

    def test_selection_edges_snap_to_nearby_boundaries(self):
        def align(wav, text, out):
            self.assertAlmostEqual(parselmouth.Sound(str(wav)).xmax, 1.5 - .1234567890123456 + 2 * PAD, delta=1e-4)
            out.write_bytes(self.patch.read_bytes())
            return True, "OK"
        # 0.12 and 1.503 are within SNAP of the original boundaries 0.1234… and 1.5.
        realign_region(self.original, self.wav, 0, revision(self.original), .12, 1.503, "수정", align, grid_for_review)
        for tier in grid_for_review(self.original)["tiers"][:2]:
            times = [(i["start"], i["end"]) for i in tier["intervals"]]
            self.assertTrue(all(b - a > .01 for a, b in times), times)
            self.assertIn((1.5, 2.876543210987654), times)

    def test_whole_utterance_selection_updates_only_that_label(self):
        call = parselmouth.praat.call
        grid = parselmouth.read(str(self.original))
        call(grid, "Insert interval tier", 3, "utterance")
        for time in (1, 2):
            call(grid, "Insert boundary", 3, time)
        for index, label in enumerate(["앞 발화", "원래 발화", "뒤 발화"], 1):
            call(grid, "Set interval text", 3, index, label)
        grid.save_as_short_text_file(str(self.original))
        merge_region(self.original, self.patch, self.output, 1, 2, grid_for_review, transcript="고친 발화")
        utterances = grid_for_review(self.output)["tiers"][2]["intervals"]
        self.assertEqual([(i["start"], i["end"], i["text"]) for i in utterances],
                         [(0, 1, "앞 발화"), (1, 2, "고친 발화"), (2, 4, "뒤 발화")])
        # A selection that does not coincide with one utterance interval leaves the labels alone.
        merge_region(self.original, self.patch, self.output, 1, 2.5, grid_for_review, transcript="부분")
        self.assertEqual([i["text"] for i in grid_for_review(self.output)["tiers"][2]["intervals"]],
                         ["앞 발화", "원래 발화", "뒤 발화"])

    def test_hairline_gaps_from_the_aligner_do_not_block_merging(self):
        # align.py can end a word 1e-7 s before the next one starts; Praat closes that gap
        # when boundaries are rebuilt, which must not count as changing the outside annotations.
        self.original.write_text('File type = "ooTextFile short"\n"TextGrid"\n\n0\n4\n<exists>\n2\n'
                                 '"IntervalTier"\n"phone"\n0\n4\n2\n0\n1\n"a"\n1\n4\n"b"\n'
                                 '"IntervalTier"\n"word"\n0\n4\n4\n0\n0.4999999\n"x"\n0.5\n1\n"y"\n1\n2\n"z"\n2\n4\n"w"\n',
                                 encoding="utf-8")
        merge_region(self.original, self.patch, self.output, 1, 2, grid_for_review)
        words = grid_for_review(self.output)["tiers"][1]["intervals"]
        self.assertEqual([w["text"] for w in words], ["x", "y", "", "수정", "w"])
        self.assertEqual(words[0]["end"], words[1]["start"])

    def test_failure_and_stale_request_leave_original_untouched(self):
        previous = self.original.read_bytes()
        with self.assertRaises(ValueError):
            realign_region(self.original, self.wav, 0, revision(self.original), 1, 2, "수정",
                           lambda *args: (False, "failure"), grid_for_review)
        self.assertEqual(self.original.read_bytes(), previous)
        with self.assertRaises(EditConflict):
            realign_region(self.original, self.wav, 0, "outdated", 1, 2, "수정", None, grid_for_review)
        self.assertEqual(self.original.read_bytes(), previous)
        self.assertFalse(edit_state(self.original, 0)["has_original"])

    def test_invalid_ranges_and_empty_transcripts_rejected_without_calling_aligner(self):
        previous = self.original.read_bytes()
        for start, end, text in [(float('nan'), 2, "말"), (2, 1, "말"), (-1, 2, "말"), (1, 5, "말"), (1, 1.01, "말"), (1, 2, " ")]:
            with self.subTest(start=start, end=end, text=text), self.assertRaises(ValueError):
                realign_region(self.original, self.wav, 0, revision(self.original), start, end, text,
                               lambda *args: self.fail("Invalid request ran the aligner"), grid_for_review)
        self.assertEqual(self.original.read_bytes(), previous)


if __name__ == '__main__':
    unittest.main()
