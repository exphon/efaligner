import tempfile
import textwrap
import unittest
from pathlib import Path

from webapp.segment_aligner import run_segment_align


class SegmentRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="efaligner-runner-test-")
        self.root = Path(self.tmp.name)
        (self.root / 'model').mkdir()
        (self.root / 'dict.local').write_text('ORIGINAL AH0\n')
        self.wav, self.text, self.out = [self.root / x for x in ('segment.wav', 'segment.txt', 'segment.TextGrid')]
        self.wav.write_bytes(b'audio'); self.text.write_text('transcript')

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, source):
        (self.root / 'align.py').write_text(textwrap.dedent(source))

    def test_private_dictionary_and_retry_for_generated_pronunciations(self):
        self.script('''
            import sys
            from pathlib import Path
            dictionary=Path(__file__).parent/'dict.local'
            if 'NEW' not in dictionary.read_text():
                dictionary.write_text(dictionary.read_text()+'NEW N UW1\\n')
                print('Re-run alignment to use the new pronunciations.')
            else:
                assert Path.cwd()==Path(__file__).parent
                assert Path('model').is_symlink()
                Path(sys.argv[3]).write_text('aligned')
        ''')
        ok, _ = run_segment_align(self.root, self.wav, self.text, self.out, timeout=5)
        self.assertTrue(ok)
        self.assertEqual(self.out.read_text(), 'aligned')
        self.assertEqual((self.root/'dict.local').read_text(), 'ORIGINAL AH0\n')
        self.assertFalse((self.root/'tmp').exists())

    def test_skipped_transcript_words_do_not_count_as_success(self):
        self.script('''
            import sys
            from pathlib import Path
            print('SKIPPING WORD UNKNOWN')
            Path(sys.argv[3]).write_text('incomplete alignment')
        ''')
        ok, _ = run_segment_align(self.root, self.wav, self.text, self.out, timeout=5)
        self.assertFalse(ok)

    def test_timeout_stops_private_process_group(self):
        self.script('''
            import subprocess,sys,time
            from pathlib import Path
            child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])
            Path(sys.argv[3]).write_text(str(child.pid))
            time.sleep(30)
        ''')
        ok, message = run_segment_align(self.root, self.wav, self.text, self.out, timeout=.5)
        self.assertFalse(ok); self.assertIn('timed out',message)
        self.assertTrue(self.out.exists())
        child=Path('/proc')/self.out.read_text()/'stat'
        # A killed child may briefly remain a zombie until init reaps it.
        if child.exists():
            self.assertEqual(child.read_text().split(') ',1)[1].split()[0], 'Z')


if __name__ == '__main__':
    unittest.main()
