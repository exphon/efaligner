import importlib
import io
import json
import re
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import parselmouth
from webapp.review import grid_for_review


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="efaligner-review-test-")
        cls.root = Path(cls.directory.name)
        module = importlib.import_module("webapp.app")
        with patch.object(module, "WEBAPP_ROOT", cls.root):
            cls.app = module.create_app()
        cls.app.config.update(TESTING=True)
        cls.grid = parselmouth.TextGrid(0, 2, "word phone marks", "marks")
        parselmouth.praat.call(cls.grid, "Insert boundary", 1, 1)
        parselmouth.praat.call(cls.grid, "Set interval text", 1, 1, '한글 "인용"\n다음 줄')
        parselmouth.praat.call(cls.grid, "Insert point", 3, .5, "표식")
        cls.grid_path = cls.root / "sample.TextGrid"
        cls.grid.save_as_text_file(str(cls.grid_path))
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\0\0" * 32000)
        cls.audio = audio.getvalue()

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def setUp(self):
        self.client = self.app.test_client()
        with self.client.session_transaction() as state:
            state["_user_id"] = "1"
            state["_fresh"] = True

    def upload(self, names=("문장1", "문장2"), bad_grid=False):
        page = self.client.get("/review")
        token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.text).group(1)
        files = []
        for index, name in enumerate(names):
            files.append((io.BytesIO(self.audio), name + ".wav"))
            grid = b"not a TextGrid" if bad_grid and index == 0 else self.grid_path.read_bytes()
            files.append((io.BytesIO(grid), name + ".textgrid"))
        return self.client.post("/review", data={"csrf_token": token, "files": files})

    def test_long_short_and_point_tiers(self):
        long = grid_for_review(self.grid_path)
        short_path = self.root / "short.TextGrid"
        self.grid.save_as_short_text_file(str(short_path))
        self.assertEqual(long, grid_for_review(short_path))
        self.assertEqual(long["tiers"][0]["intervals"][0]["text"], '한글 "인용"\n다음 줄')
        self.assertEqual(long["tiers"][2]["kind"], "point")
        self.assertEqual(long["tiers"][2]["intervals"][0]["start"], .5)

    def test_only_the_first_five_files_start_expanded(self):
        response = self.upload(names=tuple(f"file{n}" for n in range(7)))
        page = self.client.get(response.headers["Location"]).text
        self.assertEqual(page.count("data-review-card"), 7)
        self.assertEqual(page.count("data-panel open>"), 5)
        self.assertEqual(page.count("data-panel>"), 2)
        self.assertEqual(page.count("review-download"), 7)
        self.assertIn("data-collapse-all", page)
        single = self.client.get(self.upload(names=("solo",)).headers["Location"]).text
        self.assertNotIn("data-collapse-all", single)

    def test_all_pairs_and_zip_preserve_review(self):
        response = self.upload()
        self.assertEqual(response.status_code, 302)
        location = response.headers["Location"]
        page = self.client.get(location)
        self.assertEqual(page.text.count("data-review-card"), 2)
        self.assertEqual(self.client.get(location + "/data/1").json["tiers"][0]["name"], "word")
        audio = self.client.get(location + "/audio/0", headers={"Range": "bytes=0-43"})
        self.assertEqual(audio.status_code, 206)
        self.assertEqual(audio.data[:4], b"RIFF")
        audio.close()
        job = location.rsplit("/", 1)[1]
        # Previously generated archives must also switch to the flat layout.
        with ZipFile(self.root / "data" / "jobs" / job / f"{job}.zip", "w") as old_zip:
            old_zip.writestr("results/old.TextGrid", "old cached layout")
            old_zip.writestr("uploads/old.wav", b"old cached layout")
        archive = self.client.get("/download_zip/" + job)
        self.assertEqual(archive.status_code, 200)
        with ZipFile(io.BytesIO(archive.data)) as zip_file:
            self.assertEqual(set(zip_file.namelist()), {
                "문장1.wav", "문장1.textgrid", "문장2.wav", "문장2.textgrid",
            })
        archive.close()
        with self.client.get(location + "/audio/1") as audio:
            self.assertEqual(audio.status_code, 200)
        self.assertEqual(self.client.get(location).status_code, 200)

    def test_one_bad_pair_does_not_hide_other_cards(self):
        response = self.upload(bad_grid=True)
        location = response.headers["Location"]
        page = self.client.get(location)
        self.assertEqual(page.text.count("data-review-card"), 2)
        self.assertEqual(page.text.count('data-valid="false"'), 1)
        self.assertEqual(self.client.get(location + "/data/0").status_code, 422)
        self.assertEqual(self.client.get(location + "/data/1").status_code, 200)

    def test_duplicate_names_and_missing_partners_rejected(self):
        self.assertEqual(self.upload(names=("same", "same")).status_code, 400)
        page = self.client.get("/review")
        token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.text).group(1)
        self.assertEqual(self.client.post("/review", data={"csrf_token": token,
            "files": [(io.BytesIO(self.audio), "alone.wav")]}).status_code, 400)

    def test_auth_ownership_csrf_and_manifest_not_downloadable(self):
        self.assertEqual(self.app.test_client().get("/review").status_code, 302)
        self.assertEqual(self.client.post("/review", data={}).status_code, 400)
        response = self.upload(names=("private",))
        location = response.headers["Location"]
        job = location.rsplit("/", 1)[1]
        self.assertEqual(self.client.get(f"/download/{job}/review.json").status_code, 404)
        path = self.root / "data" / "jobs" / job / "review.json"
        payload = json.loads(path.read_text())
        payload["owner_id"] = "another-user"
        path.write_text(json.dumps(payload))
        for url in [location, location + "/data/0", location + "/audio/0", "/download_zip/" + job]:
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_align_redirects_to_persistent_review_for_every_pair(self):
        def alignment(wav, transcript, output):
            output.write_bytes(self.grid_path.read_bytes())
            return True, "OK"
        files = []
        for name in ("align-a", "align-b"):
            files.extend([(io.BytesIO(self.audio), name + ".wav"), (io.BytesIO("기차".encode()), name + ".txt")])
        with patch("webapp.app.run_align", alignment):
            response = self.client.post("/align", data={"files": files})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(response.headers["Location"]).text.count("data-review-card"), 2)

    def test_wav_and_textgrid_share_one_job_directory_and_zip(self):
        def alignment(wav, transcript, output):
            # The TextGrid must be written next to the uploaded WAV/TXT.
            self.assertEqual(output.parent, wav.parent)
            self.assertEqual(output.parent, transcript.parent)
            output.write_bytes(self.grid_path.read_bytes())
            return True, "OK"
        files = [(io.BytesIO(self.audio), "same-dir.wav"), (io.BytesIO(b"train"), "same-dir.txt")]
        with patch("webapp.app.run_align", alignment):
            response = self.client.post("/align", data={"files": files})
        job = response.headers["Location"].rsplit("/", 1)[1]
        job_dir = self.root / "data" / "jobs" / job
        self.assertEqual({"same-dir.wav", "same-dir.txt", "same-dir.TextGrid"},
                         {p.name for p in job_dir.iterdir() if p.suffix.lower() in {".wav", ".txt", ".textgrid"}})
        self.assertFalse((self.root / "data" / "uploads").exists())
        with self.client.get("/download_zip/" + job) as archive:
            with ZipFile(io.BytesIO(archive.data)) as zip_file:
                self.assertEqual(set(zip_file.namelist()), {"same-dir.wav", "same-dir.txt", "same-dir.TextGrid"})
        with self.client.get(f"/review/{job}/audio/0") as audio:
            self.assertEqual(audio.status_code, 200)

    def test_legacy_uploads_are_moved_next_to_their_textgrids(self):
        from webapp.app import merge_legacy_uploads
        uploads, jobs = self.root / "legacy-uploads", self.root / "legacy-jobs"
        (uploads / "aaa").mkdir(parents=True)
        (uploads / "aaa" / "a.wav").write_bytes(b"wav")
        (uploads / "aaa" / "a.txt").write_text("a")
        (jobs / "aaa").mkdir(parents=True)
        (jobs / "aaa" / "a.TextGrid").write_text("grid")
        (uploads / "bbb").mkdir()
        (uploads / "bbb" / "b.wav").write_bytes(b"wav")
        merge_legacy_uploads(uploads, jobs)
        self.assertEqual({p.name for p in (jobs / "aaa").iterdir()}, {"a.wav", "a.txt", "a.TextGrid"})
        self.assertEqual({p.name for p in (jobs / "bbb").iterdir()}, {"b.wav"})
        self.assertFalse(uploads.exists())
        merge_legacy_uploads(uploads, jobs)  # nothing left to do, must not fail

    def test_download_path_restrictions(self):
        for url in ("/download_zip/invalid", "/download/invalid/users.db", "/review/invalid"):
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_alignment_failure_keeps_a_card_for_each_pair(self):
        def align(wav, transcript, output):
            if wav.stem == "bad":
                return False, "Test alignment error"
            output.write_bytes(self.grid_path.read_bytes())
            return True, "OK"
        files = []
        for name in ("bad", "good"):
            files.extend([(io.BytesIO(self.audio), name + ".wav"), (io.BytesIO(b"test"), name + ".txt")])
        with patch("webapp.app.run_align", align):
            response = self.client.post("/align", data={"files": files})
        page = self.client.get(response.headers["Location"])
        self.assertEqual(page.text.count("data-review-card"), 2)
        self.assertEqual(page.text.count('data-valid="false"'), 1)
        self.assertEqual(page.text.count('data-valid="true"'), 1)


    def test_partial_alignment_csrf_conflicts_download_and_undo(self):
        response = self.upload(names=("partial",))
        location = response.headers["Location"]
        job = location.rsplit("/", 1)[1]
        page = self.client.get(location)
        csrf = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
        before = self.client.get(location + "/data/0").json
        payload = {"revision": before["revision"], "start": .4, "end": 1.4, "transcript": "수정 전사"}
        endpoint = f"/review/{job}/realign/0"
        self.assertEqual(self.client.post(endpoint, json=payload).status_code, 400)
        def align(root, wav, text, out, timeout=None):
            grid = parselmouth.TextGrid(0, 1, "word phone", "")
            for tier in (1, 2):
                parselmouth.praat.call(grid, "Set interval text", tier, 1, "수정 전사")
            grid.save_as_text_file(str(out))
            return True, "OK"
        headers = {"X-CSRFToken": csrf}
        with patch("webapp.app.run_segment_align", align):
            changed = self.client.post(endpoint, json=payload, headers=headers)
        self.assertEqual(changed.status_code, 200, changed.json)
        self.assertTrue(changed.json["can_undo"])
        self.assertEqual(changed.json["tiers"][2], before["tiers"][2])
        self.assertEqual(self.client.post(endpoint, json=payload, headers=headers).status_code, 409)
        with self.client.get(f"/download/{job}/partial.textgrid") as downloaded:
            self.assertEqual(downloaded.status_code, 200)
            self.assertNotEqual(downloaded.data, self.grid_path.read_bytes())
        with self.client.get(f"/review/{job}/original/0") as original:
            self.assertEqual(original.data, self.grid_path.read_bytes())
        undone = self.client.post(f"/review/{job}/undo/0", json={"revision": changed.json["revision"]}, headers=headers)
        self.assertEqual(undone.status_code, 200, undone.json)
        self.assertEqual(undone.json["revision"], before["revision"])
        self.assertFalse(undone.json["can_undo"])


if __name__ == "__main__":
    unittest.main()
