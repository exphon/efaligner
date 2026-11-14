import json
import os
import random
import re
import secrets
import shutil
import string
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from zipfile import ZipFile, ZIP_DEFLATED

try:
    import whisper  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    whisper = None

from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from flask_mail import Mail, Message
from flask_wtf.csrf import generate_csrf, validate_csrf
from wtforms.validators import ValidationError
from werkzeug.utils import secure_filename
from werkzeug.middleware.proxy_fix import ProxyFix
from .review import register_review, save_review, owned_review, review_filename, grid_for_review
from .partial_alignment import atomic_write
from .segment_aligner import run_segment_align


EFALIGNER_ROOT = Path(__file__).resolve().parents[1]
WEBAPP_ROOT = Path(__file__).resolve().parent

load_dotenv(EFALIGNER_ROOT / ".env", override=True)


ALLOWED_WAV_EXTS = {".wav"}
ALLOWED_TXT_EXTS = {".txt", ".lab"}


def allowed_file(filename: str, allowed: set[str]) -> bool:
    return "." in filename and Path(filename).suffix.lower() in allowed


def stem(path: Path) -> str:
    return path.stem


def read_text_any_encoding(path: Path) -> str:
    encodings = ["utf-8", "utf-16", "utf-16le", "utf-16be", "latin-1", "cp1252"]
    data = path.read_bytes()
    for enc in encodings:
        try:
            text = data.decode(enc)
            if text.startswith("\ufeff"):
                text = text[1:]
            return text
        except Exception:
            continue
    return data.decode("utf-8", errors="replace")


def safe_text_preview(text: str, max_lines: int = 5) -> str:
    lines = text.splitlines()
    return "\n".join(lines[:max_lines])


def is_valid_wav_header(path: Path, max_read: int = 64) -> bool:
    """Basic RIFF/WAVE header validation to reject disguised binaries."""

    try:
        with path.open("rb") as handle:
            header = handle.read(max_read)
    except Exception:
        return False

    return (
        len(header) >= 12
        and header[0:4] == b"RIFF"
        and header[8:12] == b"WAVE"
    )


def is_probably_text(path: Path, sample_size: int = 64 * 1024) -> bool:
    """Heuristic text validation: reject NUL bytes and require decodability."""

    try:
        data = path.read_bytes()
    except Exception:
        return False

    if len(data) > sample_size:
        data = data[:sample_size]

    if b"\x00" in data:
        return False

    for enc in ("utf-8", "utf-16", "utf-16le", "utf-16be", "latin-1", "cp1252"):
        try:
            data.decode(enc, errors="strict")
            return True
        except Exception:
            continue
    return False


def clamscan_available() -> bool:
    from shutil import which

    return which("clamscan") is not None


def scan_with_clamav(path: Path) -> tuple[bool, str]:
    """Scan file with clamscan. Returns (is_clean, message)."""

    try:
        result = subprocess.run(
            ["clamscan", "--no-summary", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        output = result.stdout or ""
        if result.returncode == 0:
            return True, output.strip()
        if result.returncode == 1:
            return False, (output.strip() or "Malware detected")
        return True, f"clamscan error ignored: {output.strip()}"
    except Exception as exc:
        return True, f"clamscan unavailable: {exc}"


def clamdscan_available() -> bool:
    from shutil import which

    return which("clamdscan") is not None


def scan_with_clamd(path: Path) -> tuple[bool, str]:
    """Scan file with clamdscan. Returns (is_clean, message)."""

    try:
        result = subprocess.run(
            ["clamdscan", "--no-summary", "--fdpass", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        output = result.stdout or ""
        if result.returncode == 0:
            return True, output.strip()
        if result.returncode == 1:
            return False, (output.strip() or "Malware detected")
        return True, f"clamdscan error ignored: {output.strip()}"
    except Exception as exc:
        return True, f"clamdscan unavailable: {exc}"


def run_align(wav_path: Path, txt_path: Path, out_path: Path) -> tuple[bool, str]:
    """Invoke align.py for a WAV/TXT pair."""

    out_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        str(EFALIGNER_ROOT / "align.py"),
        str(wav_path),
        str(txt_path),
        str(out_path),
    ]

    try:
        result = subprocess.run(
            command,
            cwd=str(EFALIGNER_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
    except Exception as exc:
        return False, f"Exception: {exc}"

    success = result.returncode == 0 and out_path.exists()
    payload = result.stdout if result.stdout else ("OK" if success else "Failed without output")
    return success, payload


ZIP_EXTS = ALLOWED_WAV_EXTS | ALLOWED_TXT_EXTS | {".textgrid"}


def make_zip(job_dir: Path, zip_path: Path) -> None:
    """Archive the job directory flat: TextGrids next to the WAV/TXT they came from.

    review.json, edit history, temp dirs and the previous archive are left out.
    """
    with ZipFile(zip_path, "w", compression=ZIP_DEFLATED) as archive:
        for item in sorted(job_dir.iterdir()):
            if item.is_file() and item.suffix.lower() in ZIP_EXTS:
                archive.write(item, arcname=item.name)


def merge_legacy_uploads(uploads_root: Path, jobs_root: Path) -> None:
    """Move WAV/TXT from the old data/uploads/<job> dirs next to their TextGrids in data/jobs/<job>."""
    if not uploads_root.is_dir():
        return
    for src in sorted(uploads_root.iterdir()):
        if not src.is_dir():
            continue
        dst = jobs_root / src.name
        if not dst.exists():
            src.rename(dst)
            continue
        for item in src.iterdir():
            if item.is_file() and not (dst / item.name).exists():
                item.rename(dst / item.name)
        try:
            src.rmdir()
        except OSError:
            pass  # something unexpected is left behind; keep it for inspection
    try:
        uploads_root.rmdir()
    except OSError:
        pass


def create_app():
    app = Flask(__name__)
    app.jinja_env.globals["transcript_csrf"] = generate_csrf
    app.secret_key = os.environ.get("FLASK_SECRET_KEY", "efaligner-webapp-dev")

    https = os.environ.get("EFALIGNER_HTTPS", "0") == "1"
    if https:
        if not app.secret_key or len(app.secret_key) < 32 or app.secret_key == "efaligner-webapp-dev":
            raise RuntimeError("Set a strong FLASK_SECRET_KEY before enabling HTTPS.")
        # The application listens only on loopback behind one Nginx proxy.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config.update(
        SESSION_COOKIE_SECURE=https,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        REMEMBER_COOKIE_SECURE=https,
        REMEMBER_COOKIE_HTTPONLY=True,
        REMEMBER_COOKIE_SAMESITE="Lax",
        PREFERRED_URL_SCHEME="https" if https else "http",
    )
    (WEBAPP_ROOT / "data").mkdir(parents=True, exist_ok=True)

    # Database
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + str(WEBAPP_ROOT / "data" / "users.db")
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

    # Mail
    app.config["MAIL_SERVER"] = os.environ.get("MAIL_SERVER", "smtp.gmail.com")
    app.config["MAIL_PORT"] = int(os.environ.get("MAIL_PORT", "587"))
    app.config["MAIL_USE_TLS"] = os.environ.get("MAIL_USE_TLS", "True") == "True"
    app.config["MAIL_USERNAME"] = os.environ.get("MAIL_USERNAME", "")
    app.config["MAIL_PASSWORD"] = os.environ.get("MAIL_PASSWORD", "")
    app.config["MAIL_DEFAULT_SENDER"] = os.environ.get("MAIL_DEFAULT_SENDER", "noreply@efaligner.local")

    # Upload policies
    max_mb = int(os.environ.get("MAX_CONTENT_LENGTH_MB", "64"))
    app.config["MAX_CONTENT_LENGTH"] = max_mb * 1024 * 1024
    app.config["MAX_FILES_PER_REQUEST"] = int(os.environ.get("MAX_FILES_PER_REQUEST", "100"))
    app.config["ENABLE_CLAMAV_SCAN"] = os.environ.get("ENABLE_CLAMAV_SCAN", "0") in {"1", "true", "True"}
    app.config["WHISPER_MODEL_NAME"] = os.environ.get("WHISPER_MODEL_NAME", "medium.en")
    # auto: cuda 우선 시도 후 실패 시 cpu 폴백
    # cpu : cpu만 사용
    # cuda: cuda 우선(불가/실패 시 cpu 폴백)
    app.config["WHISPER_DEVICE"] = os.environ.get("WHISPER_DEVICE", "auto")
    app.config["TRANSCRIBE_MAX_FILES"] = int(os.environ.get("TRANSCRIBE_MAX_FILES", "20"))

    # WTF-CSRF
    app.config["WTF_CSRF_ENABLED"] = True
    app.config["WTF_CSRF_TIME_LIMIT"] = None

    try:
        from .forms import ForgotPasswordForm, LoginForm, SignupForm
        from .models import User, db
    except ImportError:
        from forms import ForgotPasswordForm, LoginForm, SignupForm
        from models import User, db

    db.init_app(app)
    mail = Mail(app)

    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = "login"
    login_manager.login_message = "Please sign in to continue."

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    with app.app_context():
        db.create_all()

        default_user = User.query.filter_by(username="EAligner").first()
        if not default_user:
            default_user = User(username="EAligner", email="guest@efaligner.local")
            default_user.set_password("Engl!sh")
            db.session.add(default_user)
            db.session.commit()
            print("Default guest account created: EAligner / Engl!sh")

    data_root = WEBAPP_ROOT / "data"
    # Each alignment job keeps its uploaded WAV/TXT and the resulting TextGrids
    # in one directory, data/jobs/<job_id>, so they stay together on disk and in the ZIP.
    jobs_root = data_root / "jobs"
    transcribe_jobs_root = data_root / "transcribe_jobs"
    for directory in (data_root, jobs_root, transcribe_jobs_root):
        directory.mkdir(parents=True, exist_ok=True)
    merge_legacy_uploads(data_root / "uploads", jobs_root)

    register_review(app, jobs_root, review_filename, is_valid_wav_header,
                    lambda wav, text, out: run_segment_align(EFALIGNER_ROOT, wav, text, out, timeout=180))

    manifest_filename = "job.json"
    whisper_model_instance = None
    whisper_model_failed = False
    whisper_model_device = None

    def get_whisper_model():
        nonlocal whisper_model_instance, whisper_model_failed, whisper_model_device
        if whisper is None or whisper_model_failed:
            return None
        if whisper_model_instance is None:
            try:
                model_name = app.config["WHISPER_MODEL_NAME"]

                preferred_device = app.config.get("WHISPER_DEVICE", "auto")
                if not preferred_device:
                    preferred_device = "auto"
                preferred_device = str(preferred_device).lower()

                devices_to_try: list[str]
                if preferred_device in ("auto", "cuda"):
                    devices_to_try = ["cuda", "cpu"]
                else:
                    devices_to_try = [preferred_device]

                last_exc: Exception | None = None
                for dev in devices_to_try:
                    if dev == "cuda":
                        try:
                            import torch  # type: ignore

                            if not torch.cuda.is_available():
                                continue
                        except Exception:
                            continue
                    try:
                        whisper_model_instance = whisper.load_model(
                            model_name, device=dev,
                            download_root=str(EFALIGNER_ROOT / ".cache" / "whisper"),
                        )
                        whisper_model_device = dev
                        break
                    except Exception as exc:  # pragma: no cover
                        last_exc = exc
                        whisper_model_instance = None
                        continue

                if whisper_model_instance is None:
                    raise last_exc or RuntimeError("Whisper model load failed")
            except Exception as exc:  # pragma: no cover
                whisper_model_failed = True
                print(f"Whisper model load failed: {exc}")
                return None
        return whisper_model_instance

    def read_transcribe_manifest(job_dir: Path) -> Optional[Dict[str, Any]]:
        manifest_path = job_dir / manifest_filename
        if not manifest_path.exists():
            return None
        try:
            return json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return None

    def write_transcribe_manifest(job_dir: Path, payload: Dict[str, Any]) -> None:
        atomic_write(job_dir / manifest_filename,
                     json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))

    def transcription_job(job_id):
        if not re.fullmatch(r"[a-f0-9]{12}", job_id):
            abort(404)
        job_dir = transcribe_jobs_root / job_id
        job_data = read_transcribe_manifest(job_dir)
        if not isinstance(job_data, dict):
            abort(404)
        # Keep older jobs usable; new jobs record their owning account.
        if job_data.get("owner_id") is not None and str(job_data["owner_id"]) != str(current_user.get_id()):
            abort(404)
        return job_dir, job_data

    @app.route("/")
    @login_required
    def index():
        return render_template("index.html", user=current_user, username=current_user.username)

    @app.route("/signup", methods=["GET", "POST"])
    def signup():
        if current_user.is_authenticated:
            return redirect(url_for("index"))

        form = SignupForm()
        if form.validate_on_submit():
            user = User(username=form.username.data, email=form.email.data)
            user.set_password(form.password.data)
            db.session.add(user)
            db.session.commit()
            flash("Sign-up complete. You can now sign in.", "success")
            return redirect(url_for("login"))

        return render_template("signup.html", form=form)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("index"))

        num1 = random.randint(1, 10)
        num2 = random.randint(1, 10)
        captcha_answer = num1 + num2

        form = LoginForm()
        if form.validate_on_submit():
            if form.captcha.data != session.get("captcha_answer"):
                flash("Security check failed. Please try again.", "error")
                session["captcha_answer"] = captcha_answer
                return render_template("login.html", form=form, num1=num1, num2=num2)

            if form.username.data == "EAligner" and form.password.data == "Engl!sh":
                user = User.query.filter_by(username="EAligner").first()
                if not user:
                    user = User(username="EAligner", email="guest@efaligner.local")
                    user.set_password("Engl!sh")
                    db.session.add(user)
                    db.session.commit()
                login_user(user, remember=form.remember.data)
                flash(f"Welcome, {user.username}!", "success")
                next_page = request.args.get("next")
                return redirect(next_page) if next_page else redirect(url_for("index"))

            user = User.query.filter_by(username=form.username.data).first()
            if user and user.check_password(form.password.data):
                if not user.is_active:
                    flash("This account is disabled. Contact the administrator.", "error")
                    return redirect(url_for("login"))
                login_user(user, remember=form.remember.data)
                flash(f"Welcome, {user.username}!", "success")
                next_page = request.args.get("next")
                return redirect(next_page) if next_page else redirect(url_for("index"))

            flash("Invalid username or password.", "error")

        session["captcha_answer"] = captcha_answer
        return render_template("login.html", form=form, num1=num1, num2=num2)

    @app.route("/logout")
    @login_required
    def logout():
        logout_user()
        flash("Logged out.", "info")
        return redirect(url_for("login"))

    def generate_temporary_password(length: int = 10) -> str:
        characters = string.ascii_letters + string.digits + "!@#$%"
        return "".join(secrets.choice(characters) for _ in range(length))

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgot_password():
        if current_user.is_authenticated:
            return redirect(url_for("index"))

        form = ForgotPasswordForm()
        if form.validate_on_submit():
            user = User.query.filter_by(email=form.email.data).first()
            if user:
                temp_password = generate_temporary_password()
                user.set_password(temp_password)
                db.session.commit()

                try:
                    if app.config["MAIL_USERNAME"]:
                        msg = Message(
                            subject="English Forced Aligner – Account details",
                            recipients=[user.email],
                        )
                        msg.body = f"""
Hello,

Here are your requested account details for English Forced Aligner.

Username: {user.username}
Temporary password: {temp_password}

Please sign in and change your password right away.

Thanks,
English Forced Aligner Team
"""
                        msg.html = f"""
<html>
  <body style=\"font-family: Arial, sans-serif; line-height: 1.6; color: #333;\">
    <div style=\"max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #ddd; border-radius: 8px;\">
      <h2 style=\"color: #0d6efd; margin-top: 0;\">🔐 English Forced Aligner</h2>
      <p>Hello,</p>
      <p>Here are the credentials you requested:</p>
      <div style=\"background: #f8f9fa; padding: 16px; border-radius: 6px; margin: 20px 0;\">
        <p style=\"margin: 8px 0;\"><strong>Username:</strong> <code style=\"background: #e9ecef; padding: 4px 8px; border-radius: 4px;\">{user.username}</code></p>
        <p style=\"margin: 8px 0;\"><strong>Temporary password:</strong> <code style=\"background: #fff3cd; padding: 4px 8px; border-radius: 4px; color: #856404;\">{temp_password}</code></p>
      </div>
      <p style=\"background: #fff3cd; padding: 12px 16px; border-radius: 4px; border-left: 4px solid #ffc107;\"><strong>Security tip:</strong> change this password after your next login.</p>
      <p>Thanks,<br />English Forced Aligner Team</p>
    </div>
  </body>
</html>
"""
                        mail.send(msg)
                        flash(f"We sent your username and a temporary password to {user.email}.", "success")
                    else:
                        flash("Email is not configured. Use the credentials shown below.", "warning")
                        flash(f"Username: {user.username}, Temporary password: {temp_password}", "info")
                except Exception as exc:
                    flash("Something went wrong while sending email. Contact the administrator.", "error")
                    print(f"Email error: {exc}")
            else:
                flash("If the email exists, you will receive instructions shortly.", "info")

            return redirect(url_for("login"))

        return render_template("forgot_password.html", form=form)

    @app.route("/transcribe", methods=["GET", "POST"])
    @login_required
    def transcribe():
        if request.method == "POST":
            if "files" not in request.files:
                flash("Select at least one WAV file.", "error")
                return redirect(url_for("transcribe"))

            incoming = [f for f in request.files.getlist("files") if f and f.filename]
            if not incoming:
                flash("Select at least one WAV file.", "error")
                return redirect(url_for("transcribe"))
            if len(incoming) > app.config["TRANSCRIBE_MAX_FILES"]:
                flash(
                    f"Too many files. You can upload up to {app.config['TRANSCRIBE_MAX_FILES']} WAV files at once.",
                    "error",
                )
                return redirect(url_for("transcribe"))

            job_id = uuid.uuid4().hex[:12]
            job_dir = transcribe_jobs_root / job_id
            job_dir.mkdir(parents=True, exist_ok=True)

            model = get_whisper_model()
            if model is None:
                shutil.rmtree(job_dir, ignore_errors=True)
                flash("Whisper model is unavailable. Install it or adjust configuration.", "error")
                return redirect(url_for("transcribe"))

            entries: List[Dict[str, Any]] = []
            errors: List[str] = []

            for storage in incoming:
                filename = secure_filename(storage.filename)
                if not filename:
                    continue
                ext = Path(filename).suffix.lower()
                if ext not in ALLOWED_WAV_EXTS:
                    errors.append(f"{filename}: unsupported file type.")
                    continue

                destination = job_dir / filename
                storage.save(destination)

                if app.config["ENABLE_CLAMAV_SCAN"]:
                    clean, _ = (True, "")
                    if clamdscan_available():
                        clean, _ = scan_with_clamd(destination)
                    elif clamscan_available():
                        clean, _ = scan_with_clamav(destination)
                    if not clean:
                        destination.unlink(missing_ok=True)
                        errors.append(f"{filename}: removed due to malware detection.")
                        continue

                if not is_valid_wav_header(destination):
                    destination.unlink(missing_ok=True)
                    errors.append(f"{filename}: invalid WAV file.")
                    continue

                try:
                    result = model.transcribe(str(destination), task="transcribe", language="en")
                    auto_text = (result.get("text") or "").strip()
                except Exception as exc:  # pragma: no cover - depends on whisper runtime
                    errors.append(f"{filename}: transcription failed ({exc}).")
                    continue

                stem_name = Path(filename).stem
                auto_path = job_dir / f"{stem_name}.auto.txt"
                manual_path = job_dir / f"{stem_name}.txt"

                try:
                    auto_path.write_text(auto_text, encoding="utf-8")
                    manual_path.write_text(auto_text, encoding="utf-8")
                except Exception as exc:
                    errors.append(f"{filename}: could not save transcript ({exc}).")
                    continue

                entries.append(
                    {
                        "wav": filename,
                        "txt": manual_path.name,
                        "auto_txt": auto_path.name,
                        "manual_saved": False,
                    }
                )

            if not entries:
                shutil.rmtree(job_dir, ignore_errors=True)
                if errors:
                    for message in errors:
                        flash(message, "error")
                else:
                    flash("No files were transcribed.", "error")
                return redirect(url_for("transcribe"))

            manifest: Dict[str, Any] = {
                "job_id": job_id,
                "owner_id": str(current_user.get_id()),
                "created_at": datetime.utcnow().isoformat() + "Z",
                "model": app.config["WHISPER_MODEL_NAME"],
                "files": entries,
                "errors": errors,
            }
            write_transcribe_manifest(job_dir, manifest)

            if errors:
                flash("Some files could not be transcribed.", "warning")
                for message in errors:
                    flash(message, "warning")

            flash(f"Transcribed {len(entries)} file(s).", "success")
            return redirect(url_for("transcribe_view", job_id=job_id, page=1))

        return render_template(
            "transcribe.html",
            max_files=app.config["TRANSCRIBE_MAX_FILES"],
            model_name=app.config["WHISPER_MODEL_NAME"],
            job_id=None,
        )

    @app.route("/transcribe/<job_id>")
    @login_required
    def transcribe_view(job_id: str):
        page_arg = request.args.get("page", "1")
        try:
            page = max(1, int(page_arg))
        except ValueError:
            page = 1

        job_dir, job_data = transcription_job(job_id)

        entries: List[Dict[str, Any]] = job_data.get("files", []) or []
        job_errors: List[str] = job_data.get("errors", []) or []
        total_pages = len(entries)
        if total_pages == 0:
            return render_template(
                "transcribe_view.html",
                job_id=job_id,
                page=1,
                total_pages=0,
                entry=None,
                auto_text="",
                manual_text="",
                audio_url=None,
                prev_url=None,
                next_url=None,
                job_errors=job_errors,
                all_done=False,
                files_meta=[],
                unsaved_others=[],
                model_name=job_data.get("model"),
            )

        if page > total_pages:
            page = total_pages

        current_entry = entries[page - 1]
        auto_path = job_dir / current_entry.get("auto_txt", "")
        manual_path = job_dir / current_entry.get("txt", "")
        auto_text = ""
        manual_text = ""
        if auto_path.exists():
            auto_text = auto_path.read_text(encoding="utf-8", errors="replace")
        if manual_path.exists():
            manual_text = manual_path.read_text(encoding="utf-8", errors="replace")
        else:
            manual_text = auto_text

        audio_url = url_for("transcribe_audio", job_id=job_id, filename=current_entry.get("wav"))
        prev_url = url_for("transcribe_view", job_id=job_id, page=page - 1) if page > 1 else None
        next_url = url_for("transcribe_view", job_id=job_id, page=page + 1) if page < total_pages else None

        all_done = all(transcript_saved(job_dir, entry) for entry in entries)
        unsaved_others = [entry.get("wav") for entry in entries
                          if entry is not current_entry and not transcript_saved(job_dir, entry)]

        return render_template(
            "transcribe_view.html",
            job_id=job_id,
            page=page,
            total_pages=total_pages,
            entry=current_entry,
            auto_text=auto_text,
            manual_text=manual_text,
            audio_url=audio_url,
            prev_url=prev_url,
            next_url=next_url,
            job_errors=job_errors,
            all_done=all_done,
            files_meta=entries,
            unsaved_others=unsaved_others,
            model_name=job_data.get("model") or app.config["WHISPER_MODEL_NAME"],
        )

    def transcript_saved(job_dir, entry):
        txt_name = entry.get("txt") or ""
        return bool(entry.get("manual_saved") and txt_name and Path(txt_name).name == txt_name
                    and (job_dir / txt_name).is_file())

    def update_transcription(run_alignment=False):
        try:
            validate_csrf(request.form.get("csrf_token"))
        except ValidationError:
            abort(400, description="Your session expired. Reload the transcription page and try again.")
        job_id = (request.form.get("job_id") or "").strip()
        wav_name = (request.form.get("wav_name") or "").strip()
        manual_text = request.form.get("manual_text") or ""
        job_dir, job_data = transcription_job(job_id)
        entries = job_data.get("files", [])
        match = next(((index, entry) for index, entry in enumerate(entries)
                      if entry.get("wav") == wav_name), None)
        if match is None:
            abort(404)
        index, target = match
        page = index + 1
        return_url = url_for("transcribe_view", job_id=job_id, page=page)
        txt_name = target.get("txt", "")
        if not txt_name or Path(txt_name).name != txt_name or Path(wav_name).name != wav_name:
            abort(404)
        if run_alignment and not manual_text.strip():
            flash("Enter a transcript before running alignment.", "error")
            return redirect(return_url)
        source_wav = job_dir / wav_name
        if run_alignment and (not source_wav.is_file() or not is_valid_wav_header(source_wav)):
            flash("The WAV file is missing or invalid. Your existing transcript is unchanged.", "error")
            return redirect(return_url)

        # Use the submitted editor value, including changes not previously saved.
        try:
            atomic_write(job_dir / txt_name, manual_text.encode("utf-8"))
            target["manual_saved"] = True
            target["updated_at"] = datetime.utcnow().isoformat() + "Z"
            write_transcribe_manifest(job_dir, job_data)
        except OSError:
            app.logger.exception("Could not save manual transcript")
            flash("Could not save the transcript. Please try again.", "error")
            return redirect(return_url)
        if not run_alignment:
            flash("Manual transcript saved.", "success")
            return redirect(return_url)

        alignment_id = uuid.uuid4().hex[:12]
        alignment_dir = jobs_root / alignment_id
        try:
            alignment_dir.mkdir(parents=True)
            wav_path, txt_path = alignment_dir / wav_name, alignment_dir / txt_name
            shutil.copyfile(source_wav, wav_path)
            txt_path.write_text(manual_text, encoding="utf-8")
            output = alignment_dir / (Path(wav_name).stem + ".TextGrid")
            ok, log = run_segment_align(EFALIGNER_ROOT, wav_path, txt_path, output, timeout=180)
            if not ok:
                raise ValueError("Alignment failed")
            grid_for_review(output)
            save_review(alignment_dir, [{"wav": wav_name, "txt": txt_name, "out": output.name,
                        "ok": True, "log": log, "preview": safe_text_preview(manual_text)}],
                        current_user.get_id(), source="transcription",
                        transcription={"job_id": job_id, "page": page})
        except Exception:
            app.logger.exception("Could not align manual transcript")
            shutil.rmtree(alignment_dir, ignore_errors=True)
            flash("Alignment failed. Your edited transcript was saved. Check the transcript and try again.", "error")
            return redirect(return_url)
        return redirect(url_for("review.job", job_id=alignment_id))

    @app.route("/transcribe/save", methods=["POST"])
    @login_required
    def save_transcription():
        return update_transcription()

    @app.route("/transcribe/align", methods=["POST"])
    @login_required
    def align_transcription():
        return update_transcription(run_alignment=True)

    @app.route("/transcribe/align-all", methods=["POST"])
    @login_required
    def align_all_transcriptions():
        """Save the current editor text, then align every file of the transcription job into one review job."""
        try:
            validate_csrf(request.form.get("csrf_token"))
        except ValidationError:
            abort(400, description='Your session expired. Reload the transcript page and try again.')
        job_id = (request.form.get("job_id") or "").strip()
        wav_name = (request.form.get("wav_name") or "").strip()
        manual_text = request.form.get("manual_text")
        job_dir, job_data = transcription_job(job_id)
        entries = job_data.get("files", []) or []
        match = next(((index, entry) for index, entry in enumerate(entries)
                      if entry.get("wav") == wav_name), None)
        page = match[0] + 1 if match else 1
        return_url = url_for("transcribe_view", job_id=job_id, page=page)
        if not entries:
            flash('There are no files to align.', "error")
            return redirect(return_url)
        # The file on screen is saved first, so the last reviewed transcript needs no separate save click.
        if match is not None and manual_text is not None and manual_text.strip():
            target = match[1]
            txt_name = target.get("txt", "")
            if txt_name and Path(txt_name).name == txt_name:
                try:
                    atomic_write(job_dir / txt_name, manual_text.encode("utf-8"))
                    target["manual_saved"] = True
                    target["updated_at"] = datetime.utcnow().isoformat() + "Z"
                    write_transcribe_manifest(job_dir, job_data)
                except OSError:
                    app.logger.exception("Could not save manual transcript")
                    flash('Could not save the transcript. Please try again.', "error")
                    return redirect(return_url)
        pending = [entry.get("wav") or "?" for entry in entries if not transcript_saved(job_dir, entry)]
        if pending:
            flash('Some manual transcripts are not saved yet: {names}. Save every file, then run Forced Align again.'.format(names=", ".join(pending)), "error")
            return redirect(return_url)

        alignment_id = uuid.uuid4().hex[:12]
        alignment_dir = jobs_root / alignment_id
        try:
            alignment_dir.mkdir(parents=True)
            results = []
            for entry in entries:
                wav_name, txt_name = entry["wav"], entry["txt"]
                output = alignment_dir / (Path(wav_name).stem + ".TextGrid")
                text = (job_dir / txt_name).read_text(encoding="utf-8", errors="replace")
                result = {"wav": wav_name, "txt": txt_name, "out": output.name, "ok": False, "log": "",
                          "preview": safe_text_preview(text)}
                results.append(result)
                source_wav = job_dir / wav_name
                if Path(wav_name).name != wav_name or not source_wav.is_file() or not is_valid_wav_header(source_wav):
                    result["log"] = 'The WAV file is missing or invalid.'
                    continue
                wav_path, txt_path = alignment_dir / wav_name, alignment_dir / txt_name
                shutil.copyfile(source_wav, wav_path)
                txt_path.write_text(text, encoding="utf-8")
                ok, log = run_segment_align(EFALIGNER_ROOT, wav_path, txt_path, output, timeout=180)
                if ok:
                    try:
                        grid_for_review(output)
                    except Exception as exc:
                        ok, log = False, 'The TextGrid could not be read: {exc}'.format(exc=exc)
                result.update(ok=bool(ok), log=log)
            save_review(alignment_dir, results, current_user.get_id(), source="transcription",
                        transcription={"job_id": job_id, "page": page})
            try:
                make_zip(alignment_dir, alignment_dir / f"{alignment_id}.zip")
            except Exception:
                app.logger.exception("Could not build the ZIP for the aligned transcripts")
        except Exception:
            app.logger.exception("Could not align the transcription job")
            shutil.rmtree(alignment_dir, ignore_errors=True)
            flash('Aligning all files failed. Your edited transcripts are saved. Please try again shortly.', "error")
            return redirect(return_url)
        return redirect(url_for("review.job", job_id=alignment_id))

    @app.route("/transcribe/audio/<job_id>/<path:filename>")
    @login_required
    def transcribe_audio(job_id: str, filename: str):
        job_dir, job_data = transcription_job(job_id)
        if filename not in {entry.get("wav") for entry in job_data.get("files", [])}:
            abort(404)
        file_path = job_dir / filename
        if not file_path.exists() or file_path.suffix.lower() not in ALLOWED_WAV_EXTS:
            abort(404)
        return send_file(file_path, mimetype="audio/wav")

    @app.route("/transcribe/download/<job_id>")
    @login_required
    def download_transcription_zip(job_id: str):
        job_dir, job_data = transcription_job(job_id)

        zip_path = job_dir / f"{job_id}_transcripts.zip"
        try:
            with ZipFile(zip_path, "w", ZIP_DEFLATED) as archive:
                for entry in job_data.get("files", []):
                    wav_name = entry.get("wav")
                    txt_name = entry.get("txt")
                    if wav_name:
                        wav_path = job_dir / wav_name
                        if wav_path.exists():
                            archive.write(wav_path, arcname=wav_path.name)
                    if txt_name:
                        txt_path = job_dir / txt_name
                        if txt_path.exists():
                            archive.write(txt_path, arcname=txt_path.name)
        except Exception as exc:
            flash(f"Failed to create ZIP: {exc}", "error")
            return redirect(url_for("transcribe_view", job_id=job_id))

        return send_file(
            zip_path,
            as_attachment=True,
            download_name=f"{job_id}_transcripts.zip",
            mimetype="application/zip",
        )

    @app.route("/align", methods=["POST"])
    @login_required
    def align():
        if "files" not in request.files:
            flash("Upload WAV and TXT/LAB files first.", "error")
            return redirect(url_for("index"))

        job_id = uuid.uuid4().hex[:12]
        job_dir = jobs_root / job_id
        incoming_files = [f for f in request.files.getlist("files") if f and f.filename]
        if not incoming_files:
            flash("Upload WAV and TXT/LAB files first.", "error")
            return redirect(url_for("index"))
        if len(incoming_files) > app.config["MAX_FILES_PER_REQUEST"]:
            flash(
                f"Too many files. You can upload up to {app.config['MAX_FILES_PER_REQUEST']} items at once.",
                "error",
            )
            return redirect(url_for("index"))

        wav_candidates: Dict[str, str] = {}
        txt_candidates: Dict[str, str] = {}
        seen_inputs = set()
        for upload in incoming_files:
            filename = secure_filename(upload.filename)
            ext = Path(filename).suffix.lower()
            if ext in ALLOWED_WAV_EXTS | ALLOWED_TXT_EXTS:
                key = ("wav" if ext in ALLOWED_WAV_EXTS else "text", Path(filename).stem.casefold())
                if key in seen_inputs:
                    flash("Duplicate or ambiguous file names. Give each WAV/transcript pair a unique name.", "error")
                    return redirect(url_for("index"))
                seen_inputs.add(key)
            if ext in ALLOWED_WAV_EXTS:
                wav_candidates[Path(filename).stem] = filename
            elif ext in ALLOWED_TXT_EXTS:
                txt_candidates[Path(filename).stem] = filename

        if not wav_candidates or not txt_candidates:
            flash("Both WAV and TXT/LAB files are required.", "error")
            return redirect(url_for("index"))

        missing_txt = [stem for stem in wav_candidates if stem not in txt_candidates]
        missing_wav = [stem for stem in txt_candidates if stem not in wav_candidates]
        if missing_txt or missing_wav:
            details: List[str] = []
            if missing_txt:
                details.append("Missing TXT: " + ", ".join(sorted(missing_txt)))
            if missing_wav:
                details.append("Missing WAV: " + ", ".join(sorted(missing_wav)))
            flash("Pairing failed — " + " | ".join(details), "error")
            return redirect(url_for("index"))

        job_dir.mkdir(parents=True, exist_ok=True)
        wav_paths: List[Path] = []
        txt_paths: List[Path] = []
        previews: Dict[str, str] = {}

        file_map = {
            **{name: ("wav", stem_name) for stem_name, name in wav_candidates.items()},
            **{name: ("txt", stem_name) for stem_name, name in txt_candidates.items()},
        }

        for storage in incoming_files:
            filename = secure_filename(storage.filename)
            if filename not in file_map:
                continue
            file_type, _ = file_map[filename]
            destination = job_dir / filename
            storage.save(destination)

            if app.config["ENABLE_CLAMAV_SCAN"]:
                clean, _ = (True, "")
                if clamdscan_available():
                    clean, _ = scan_with_clamd(destination)
                elif clamscan_available():
                    clean, _ = scan_with_clamav(destination)
                if not clean:
                    shutil.rmtree(job_dir, ignore_errors=True)
                    flash(f"Blocked suspicious file: {filename}", "error")
                    return redirect(url_for("index"))

            if file_type == "wav":
                if not is_valid_wav_header(destination):
                    destination.unlink(missing_ok=True)
                    flash(f"Invalid WAV file: {filename}", "error")
                    return redirect(url_for("index"))
                wav_paths.append(destination)
            else:
                if not is_probably_text(destination):
                    destination.unlink(missing_ok=True)
                    flash(f"File is not plain text: {filename}", "error")
                    return redirect(url_for("index"))
                txt_paths.append(destination)
                try:
                    preview_text = read_text_any_encoding(destination)
                    previews[filename] = safe_text_preview(preview_text)
                except Exception as exc:
                    previews[filename] = f"(Preview unavailable: {exc})"

        if not wav_paths or not txt_paths:
            flash("There was a problem handling the uploads.", "error")
            return redirect(url_for("index"))

        txt_by_stem = {stem(path): path for path in txt_paths}
        pairs: List[tuple[Path, Path]] = []
        skipped: List[str] = []
        for wav_path in wav_paths:
            base = stem(wav_path)
            candidate = txt_by_stem.get(base)
            if candidate is None:
                candidate = next((p for key, p in txt_by_stem.items() if key.lower() == base.lower()), None)
            if candidate is None:
                skipped.append(wav_path.name)
            else:
                pairs.append((wav_path, candidate))

        results: List[Dict[str, Any]] = []
        for wav_path, txt_path in pairs:
            out_textgrid = job_dir / (stem(wav_path) + ".TextGrid")
            ok, log_message = run_align(wav_path, txt_path, out_textgrid)
            results.append(
                {
                    "wav": wav_path.name,
                    "txt": txt_path.name,
                    "preview": previews.get(txt_path.name, ""),
                    "out": out_textgrid.name,
                    "ok": ok,
                    "log": log_message,
                }
            )

        save_review(job_dir, results, current_user.get_id())
        return redirect(url_for("review.job", job_id=job_id))

    @app.route("/download/<job_id>/<path:filename>")
    @login_required
    def download(job_id: str, filename: str):
        if not re.fullmatch(r"[a-f0-9]{12}", job_id):
            abort(404)
        job_out_dir = jobs_root / job_id
        if Path(filename).suffix.lower() != ".textgrid":
            abort(404)
        if (job_out_dir / "review.json").exists():
            payload = owned_review(jobs_root, job_id)
            if filename not in {item["out"] for item in payload["results"]}:
                abort(404)
        if not job_out_dir.exists():
            abort(404)
        return send_from_directory(job_out_dir, filename, as_attachment=True)

    @app.route("/download_zip/<job_id>")
    @login_required
    def download_zip(job_id: str):
        if not re.fullmatch(r"[a-f0-9]{12}", job_id):
            abort(404)
        job_out_dir = jobs_root / job_id
        if (job_out_dir / "review.json").exists():
            owned_review(jobs_root, job_id)
        if not job_out_dir.exists():
            abort(404)

        zip_path = job_out_dir / f"{job_id}.zip"
        # Rebuild so jobs created before the flat ZIP layout also download correctly.
        make_zip(job_out_dir, zip_path)

        # Keep WAV and TextGrid files available after ZIP downloads for review.

        return send_file(
            zip_path,
            as_attachment=True,
            download_name=f"{job_id}.zip",
            mimetype="application/zip",
        )

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, debug=False)

