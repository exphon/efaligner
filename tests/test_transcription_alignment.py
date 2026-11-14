import importlib
import io
import json
import re
import tempfile
import unittest
import uuid
import wave
from pathlib import Path
from unittest.mock import patch, Mock
from zipfile import ZipFile

import parselmouth


class TranscriptionAlignmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='efaligner-transcribe-test-')
        cls.root = Path(cls.temp.name)
        cls.module = importlib.import_module('webapp.app')
        with patch.object(cls.module, 'WEBAPP_ROOT', cls.root):
            cls.app = cls.module.create_app()
        cls.app.config.update(TESTING=True, WHISPER_DEVICE='cpu')
        audio = io.BytesIO()
        with wave.open(audio, 'wb') as wav:
            wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
            wav.writeframes(b'\0\0' * 32000)
        cls.audio = audio.getvalue()

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session['_user_id'] = '1'; session['_fresh'] = True
        self.job = uuid.uuid4().hex[:12]
        self.directory = self.root / 'data/transcribe_jobs' / self.job
        self.directory.mkdir()
        self.entries = []
        for name in ('first', 'second'):
            (self.directory / (name + '.wav')).write_bytes(self.audio)
            (self.directory / (name + '.txt')).write_text('previous manual text')
            (self.directory / (name + '.auto.txt')).write_text('Whisper automatic text')
            self.entries.append({'wav': name+'.wav', 'txt': name+'.txt', 'auto_txt': name+'.auto.txt', 'manual_saved': False})
        self.manifest = {'job_id': self.job, 'owner_id': '1', 'model': 'medium.en', 'files': self.entries, 'errors': []}
        self.write_manifest()
        page = self.client.get(f'/transcribe/{self.job}?page=2')
        self.assertEqual(page.status_code, 200)
        self.token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)

    def write_manifest(self):
        (self.directory / 'job.json').write_text(json.dumps(self.manifest))

    def form(self, text='latest unsaved correction'):
        return {'job_id': self.job, 'wav_name': 'second.wav', 'page': '2',
                'manual_text': text, 'csrf_token': self.token}

    def test_button_is_left_of_save_and_save_only_still_works(self):
        page = self.client.get(f'/transcribe/{self.job}?page=2')
        self.assertLess(page.text.index('>Run alignment<'), page.text.index('>Save manual transcript<'))
        self.assertIn('formaction="/transcribe/align"', page.text)
        with patch('webapp.app.run_segment_align') as align:
            result = self.client.post('/transcribe/save', data=self.form('save only'))
            align.assert_not_called()
        self.assertEqual(result.status_code, 302)
        self.assertIn('page=2', result.location)
        self.assertEqual((self.directory/'second.txt').read_text(), 'save only')
        self.assertEqual((self.directory/'first.txt').read_text(), 'previous manual text')

    def test_forced_align_button_sits_right_of_save_and_waits_for_other_files(self):
        page = self.client.get(f'/transcribe/{self.job}?page=2').text
        self.assertLess(page.index('>Save manual transcript<'), page.index('formaction="/transcribe/align-all"'))
        self.assertRegex(page, r'formaction="/transcribe/align-all" data-align-all disabled')
        self.assertIn('first.wav', page.split('data-alignment-status')[1])
        self.entries[0]['manual_saved'] = True; self.write_manifest()
        page = self.client.get(f'/transcribe/{self.job}?page=2').text
        self.assertRegex(page, r'formaction="/transcribe/align-all" data-align-all>')

    def test_forced_align_saves_current_text_and_aligns_every_file(self):
        self.entries[0]['manual_saved'] = True; self.write_manifest()
        aligned = []
        def align(root, wav, transcript, output, timeout):
            aligned.append((wav.name, transcript.read_text()))
            parselmouth.TextGrid(0, 2, 'phone word', '').save_as_text_file(str(output))
            return True, 'OK'
        with patch('webapp.app.run_segment_align', align):
            result = self.client.post('/transcribe/align-all', data=self.form('final second text'))
        self.assertEqual(result.status_code, 302)
        self.assertRegex(result.location, r'/review/[a-f0-9]{12}$')
        self.assertEqual(aligned, [('first.wav', 'previous manual text'), ('second.wav', 'final second text')])
        self.assertEqual((self.directory/'second.txt').read_text(), 'final second text')
        job = result.location.split('/')[-1]
        data = json.loads((self.root/'data/jobs'/job/'review.json').read_text())
        self.assertEqual([r['wav'] for r in data['results']], ['first.wav', 'second.wav'])
        self.assertTrue(all(r['ok'] for r in data['results']))
        self.assertEqual(data['transcription'], {'job_id': self.job, 'page': 2})
        page = self.client.get(result.location)
        self.assertEqual(page.text.count('data-review-card'), 2)
        with self.client.get('/download_zip/'+job) as response, ZipFile(io.BytesIO(response.data)) as z:
            self.assertEqual(set(z.namelist()), {'first.wav', 'first.txt', 'first.TextGrid',
                                                 'second.wav', 'second.txt', 'second.TextGrid'})

    def test_forced_align_refuses_until_every_transcript_is_saved(self):
        before = set((self.root/'data/jobs').iterdir())
        with patch('webapp.app.run_segment_align') as align:
            result = self.client.post('/transcribe/align-all', data=self.form('second saved now'))
            align.assert_not_called()
        self.assertIn(f'/transcribe/{self.job}', result.location)
        self.assertEqual((self.directory/'second.txt').read_text(), 'second saved now')
        self.assertIn('first.wav', self.client.get(result.location).text)
        self.assertEqual(set((self.root/'data/jobs').iterdir()), before)

    def test_forced_align_reports_per_file_failures_instead_of_aborting(self):
        self.entries[0]['manual_saved'] = True; self.write_manifest()
        def align(root, wav, transcript, output, timeout):
            if wav.name == 'first.wav':
                return False, 'HVite failed'
            parselmouth.TextGrid(0, 2, 'phone word', '').save_as_text_file(str(output))
            return True, 'OK'
        with patch('webapp.app.run_segment_align', align):
            result = self.client.post('/transcribe/align-all', data=self.form())
        job = result.location.split('/')[-1]
        data = json.loads((self.root/'data/jobs'/job/'review.json').read_text())
        self.assertEqual([(r['wav'], r['ok']) for r in data['results']], [('first.wav', False), ('second.wav', True)])
        self.assertIn('HVite failed', data['results'][0]['log'])
        self.assertEqual(self.client.get(result.location).status_code, 200)
        form = self.form(); form.pop('csrf_token')
        self.assertEqual(self.client.post('/transcribe/align-all', data=form).status_code, 400)

    def test_alignment_uses_current_editor_and_current_wav_and_keeps_sources(self):
        text = 'the new transcript\nwith unsaved edits'
        def align(root, wav, transcript, output, timeout):
            self.assertEqual(wav.read_bytes(), self.audio)
            self.assertEqual(wav.name, 'second.wav')
            self.assertEqual(transcript.read_text(), text)
            grid = parselmouth.TextGrid(0, 2, 'phone word', '')
            grid.save_as_text_file(str(output))
            return True, 'OK'
        with patch('webapp.app.run_segment_align', align):
            result = self.client.post('/transcribe/align', data=self.form(text))
        self.assertEqual(result.status_code, 302)
        self.assertRegex(result.location, r'/review/[a-f0-9]{12}$')
        job = result.location.split('/')[-1]
        page = self.client.get(result.location)
        self.assertEqual(page.text.count('data-review-card'), 1)
        self.assertIn('Back to manual transcript', page.text)
        data = json.loads((self.root/'data/jobs'/job/'review.json').read_text())
        self.assertEqual(data['owner_id'], '1')
        self.assertEqual(data['transcription'], {'job_id': self.job, 'page': 2})
        self.assertEqual((self.directory/'second.txt').read_text(), text)
        self.assertEqual((self.directory/'first.txt').read_text(), 'previous manual text')
        self.assertEqual((self.directory/'second.auto.txt').read_text(), 'Whisper automatic text')
        with self.client.get('/download_zip/'+job) as response, ZipFile(io.BytesIO(response.data)) as z:
            self.assertEqual(set(z.namelist()), {'second.wav', 'second.txt', 'second.TextGrid'})
            self.assertEqual(z.read('second.txt').decode(), text)
        with self.client.get('/transcribe/download/'+self.job) as response:
            self.assertEqual(response.status_code, 200)
        self.assertTrue((self.directory/'second.wav').exists())
        self.assertEqual(self.client.get(result.location).status_code, 200)
        self.assertEqual(self.client.get(f'/transcribe/{self.job}?page=2').status_code, 200)

    def test_failure_keeps_corrected_text_and_cleans_failed_result(self):
        before = set((self.root/'data/jobs').iterdir())
        with patch('webapp.app.run_segment_align', return_value=(False, 'failed')):
            with self.assertLogs(self.app.logger, level='ERROR'):
                response = self.client.post('/transcribe/align', data=self.form())
        self.assertIn('/transcribe/'+self.job, response.location)
        self.assertEqual((self.directory/'second.txt').read_text(), 'latest unsaved correction')
        self.assertEqual(set((self.root/'data/jobs').iterdir()), before)
        self.assertIn('Your edited transcript was saved', self.client.get(response.location).text)

    def test_blank_transcript_and_missing_wav_do_not_align(self):
        with patch('webapp.app.run_segment_align') as align:
            self.client.post('/transcribe/align', data=self.form('  '))
            (self.directory/'second.wav').unlink()
            self.client.post('/transcribe/align', data=self.form('new text'))
            align.assert_not_called()
        self.assertEqual((self.directory/'second.txt').read_text(), 'previous manual text')

    def test_csrf_and_ownership_protect_mutations_and_sources(self):
        form = self.form(); form.pop('csrf_token')
        self.assertEqual(self.client.post('/transcribe/align', data=form).status_code, 400)
        self.assertEqual(self.client.post('/transcribe/save', data=form).status_code, 400)
        self.manifest['owner_id'] = 'another-user'; self.write_manifest()
        with patch('webapp.app.run_segment_align') as align:
            for endpoint in ('/transcribe/align', '/transcribe/save'):
                self.assertEqual(self.client.post(endpoint, data=self.form()).status_code, 404)
            align.assert_not_called()
        for endpoint in (f'/transcribe/{self.job}', f'/transcribe/audio/{self.job}/second.wav', f'/transcribe/download/{self.job}'):
            self.assertEqual(self.client.get(endpoint).status_code, 404)

    def test_legacy_transcript_jobs_remain_usable(self):
        self.manifest.pop('owner_id'); self.write_manifest()
        response = self.client.post('/transcribe/save', data=self.form('legacy edited'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual((self.directory/'second.txt').read_text(), 'legacy edited')

    def test_unknown_file_is_not_aligned(self):
        form = self.form(); form['wav_name'] = '../first.wav'
        with patch('webapp.app.run_segment_align') as align:
            self.assertEqual(self.client.post('/transcribe/align', data=form).status_code, 404)
            align.assert_not_called()

    def test_new_whisper_jobs_record_owner(self):
        model = Mock(); model.transcribe.return_value = {'text': 'automatic words'}
        with patch.object(self.module.whisper, 'load_model', return_value=model):
            response = self.client.post('/transcribe', data={'files': [(io.BytesIO(self.audio), 'new.wav')]})
        self.assertEqual(response.status_code, 302)
        job = response.location.split('/transcribe/')[1].split('?')[0]
        data = json.loads((self.root/'data/transcribe_jobs'/job/'job.json').read_text())
        self.assertEqual(data['owner_id'], '1')
        self.assertEqual(model.transcribe.call_count, 1)


if __name__ == '__main__':
    unittest.main()
