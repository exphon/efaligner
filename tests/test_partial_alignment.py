import hashlib
import tempfile
import unittest
from pathlib import Path

import numpy as np
import parselmouth

from webapp.review import grid_for_review
from webapp.partial_alignment import EditConflict, edit_state, merge_region, outside, realign_region, revision, undo_region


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
            self.assertAlmostEqual(sound.xmax, 1)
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
