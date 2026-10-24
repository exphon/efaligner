"""Run English alignment on a crop with private temporary files and dictionary."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time


def run_segment_align(root, wav_path, text_path, out_path, timeout=180):
    root = Path(root).resolve()
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="efaligner-segment-") as directory:
        work = Path(directory)
        # align.py resolves dict.local relative to itself. Copy it so generated
        # pronunciations and temporary HTK files cannot modify another job.
        shutil.copyfile(root / "align.py", work / "align.py")
        (work / "model").symlink_to(root / "model", target_is_directory=True)
        if (root / "dict.local").exists():
            shutil.copyfile(root / "dict.local", work / "dict.local")
        command = [sys.executable, str(work / "align.py"), str(wav_path.resolve()),
                   str(text_path.resolve()), str(out_path.resolve())]
        environment = os.environ.copy()
        environment["PATH"] = "/home/tyoon/htk_install/bin:" + environment.get("PATH", "")
        for attempt in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, "Alignment timed out"
            try:
                process = subprocess.Popen(command, cwd=work, env=environment,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                           text=True, start_new_session=True)
                try:
                    log, _ = process.communicate(timeout=remaining)
                except subprocess.TimeoutExpired:
                    # Kill only this private process group, including HTK children.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.communicate()
                    return False, "Alignment timed out"
            except OSError as exc:
                return False, str(exc)
            # The English aligner first generates missing pronunciations and
            # requests another pass. Retry once using this job's private dictionary.
            if attempt == 0 and process.returncode == 0 and "Re-run alignment to use the new pronunciations." in log:
                continue
            ok = process.returncode == 0 and out_path.exists() and "SKIPPING WORD" not in log
            return ok, log
    return False, "Could not align all transcript words"
