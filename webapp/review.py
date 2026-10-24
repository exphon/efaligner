"""Authenticated, multi-file waveform/TextGrid review."""
import json
import math
import re
import shutil
import uuid
from pathlib import Path

import parselmouth
from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, send_from_directory, url_for
from flask_login import current_user, login_required
from flask_wtf import FlaskForm
from flask_wtf.csrf import generate_csrf, validate_csrf
from wtforms.validators import ValidationError
from .partial_alignment import EditConflict, edit_directory, edit_state, realign_region, undo_region


def grid_for_review(path):
    """Use Praat itself for long/short TextGrids, Unicode and quoted labels."""
    try:
        grid = parselmouth.read(str(path))
        if grid.class_name != "TextGrid":
            raise ValueError("This is not a TextGrid file.")
        call = parselmouth.praat.call
        tiers = []
        for number in range(1, call(grid, "Get number of tiers") + 1):
            interval_tier = bool(call(grid, "Is interval tier", number))
            intervals = []
            count = call(grid, "Get number of intervals" if interval_tier else "Get number of points", number)
            for index in range(1, count + 1):
                if interval_tier:
                    start = call(grid, "Get start time of interval", number, index)
                    end = call(grid, "Get end time of interval", number, index)
                    label = call(grid, "Get label of interval", number, index)
                else:
                    start = end = call(grid, "Get time of point", number, index)
                    label = call(grid, "Get label of point", number, index)
                if not all(math.isfinite(value) for value in (start, end)) or end < start:
                    raise ValueError("Invalid TextGrid interval times.")
                intervals.append({"start": start, "end": end, "text": label})
            tiers.append({"name": call(grid, "Get tier name", number),
                          "kind": "interval" if interval_tier else "point", "intervals": intervals})
        if not tiers or not math.isfinite(grid.xmax) or not math.isfinite(grid.xmin) or grid.xmax <= grid.xmin:
            raise ValueError("No tiers or valid time range to display.")
        return {"xmin": grid.xmin, "xmax": grid.xmax, "tiers": tiers}
    except (parselmouth.PraatError, TypeError, ValueError) as exc:
        raise ValueError("Cannot read this TextGrid. Check that it opens in Praat.") from exc


def save_review(job_dir, results, owner_id, source="alignment", transcription=None):
    payload = {"owner_id": str(owner_id), "source": source, "results": results}
    if transcription is not None:
        payload["transcription"] = transcription
    (job_dir / "review.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def owned_review(jobs_root, job_id):
    if not re.fullmatch(r"[a-f0-9]{12}", job_id):
        abort(404)
    try:
        payload = json.loads((jobs_root / job_id / "review.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        abort(404)
    if payload.get("owner_id") != str(current_user.get_id()):
        abort(404)
    return payload


def review_filename(filename):
    """Keep Unicode basenames for existing audio/TextGrid review uploads."""
    import unicodedata
    name = unicodedata.normalize("NFC", filename.replace("\\", "/").split("/")[-1]).strip()
    name = "".join(c for c in name if ord(c) >= 32 and ord(c) != 127)
    if name.startswith(".") or not Path(name).stem:
        return ""
    return name


def register_review(app, uploads_root, jobs_root, sanitize_filename, valid_wav, align_segment):
    blueprint = Blueprint("review", __name__)

    @blueprint.route("/review", methods=["GET", "POST"])
    @login_required
    def upload():
        form = FlaskForm()
        if request.method == "POST":
            if not form.validate_on_submit():
                flash("Your upload session expired. Please select the files again.", "error")
                return render_template("review_upload.html", form=form), 400
            files = [item for item in request.files.getlist("files") if item.filename]
            if not files or len(files) > app.config["MAX_FILES_PER_REQUEST"]:
                flash("Select WAV and TextGrid pairs within the upload file limit.", "error")
                return render_template("review_upload.html", form=form), 400
            pairs = {}
            try:
                for item in files:
                    name = sanitize_filename(item.filename)
                    if not name:
                        raise ValueError("Invalid filename.")
                    extension = Path(name).suffix.lower()
                    if extension not in {".wav", ".textgrid"}:
                        raise ValueError("Select WAV and TextGrid files only.")
                    key = Path(name).stem.casefold()
                    pair = pairs.setdefault(key, {})
                    if extension in pair:
                        raise ValueError(f"Duplicate filename: {name}")
                    pair[extension] = (name, item)
                missing = [key for key, pair in pairs.items() if set(pair) != {".wav", ".textgrid"}]
                if missing:
                    raise ValueError("A matching WAV and TextGrid are required for: " + ", ".join(missing))
            except ValueError as exc:
                flash(str(exc), "error")
                return render_template("review_upload.html", form=form), 400

            job_id = uuid.uuid4().hex[:12]
            audio_dir, job_dir = uploads_root / job_id, jobs_root / job_id
            audio_dir.mkdir(parents=True)
            job_dir.mkdir(parents=True)
            results = []
            try:
                for pair in pairs.values():
                    wav_name, wav_file = pair[".wav"]
                    grid_name, grid_file = pair[".textgrid"]
                    wav_file.save(audio_dir / wav_name)
                    grid_file.save(job_dir / grid_name)
                    # Keep one card per pair, even if that particular pair fails.
                    ok, message = True, ""
                    try:
                        if not valid_wav(audio_dir / wav_name):
                            raise ValueError("This is not a valid WAV file.")
                        grid_for_review(job_dir / grid_name)
                    except ValueError as exc:
                        ok, message = False, str(exc)
                    results.append({"wav": wav_name, "txt": "", "out": grid_name,
                                    "ok": ok, "log": message, "preview": ""})
                save_review(job_dir, results, current_user.get_id(), source="upload")
            except Exception:
                shutil.rmtree(audio_dir, ignore_errors=True)
                shutil.rmtree(job_dir, ignore_errors=True)
                raise
            return redirect(url_for("review.job", job_id=job_id))
        return render_template("review_upload.html", form=form)

    @blueprint.route("/review/<job_id>")
    @login_required
    def job(job_id):
        payload = owned_review(jobs_root, job_id)
        results = payload["results"]
        return render_template("results.html", job_id=job_id, results=results,
                               skipped=[], total_ok=sum(bool(item["ok"]) for item in results),
                               zip_available=True, review_source=payload["source"], review_csrf=generate_csrf(),
                               transcription=payload.get("transcription"))

    def item_for(job_id, index):
        results = owned_review(jobs_root, job_id)["results"]
        if index < 0 or index >= len(results):
            abort(404)
        return results[index]

    @blueprint.route("/review/<job_id>/data/<int:index>")
    @login_required
    def data(job_id, index):
        item = item_for(job_id, index)
        if not item["ok"]:
            return jsonify(error="Alignment or TextGrid parsing failed for this file."), 422
        try:
            path = jobs_root / job_id / item["out"]
            response = jsonify({**grid_for_review(path), **edit_state(path, index)})
            response.headers["Cache-Control"] = "no-store"
            return response
        except ValueError as exc:
            return jsonify(error=str(exc)), 422

    @blueprint.route("/review/<job_id>/audio/<int:index>")
    @login_required
    def audio(job_id, index):
        item = item_for(job_id, index)
        return send_from_directory(uploads_root / job_id, item["wav"], conditional=True,
                                   mimetype="audio/wav", max_age=0)

    @blueprint.route("/review/<job_id>/realign/<int:index>", methods=["POST"])
    @login_required
    def realign(job_id, index):
        item = item_for(job_id, index)
        try:
            validate_csrf(request.headers.get("X-CSRFToken"))
        except ValidationError:
            return jsonify(error="Your session expired. Reload this page."), 400
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict) or not item["ok"]:
            return jsonify(error="Check the selected file and input."), 400
        path = jobs_root / job_id / item["out"]
        try:
            start, end = float(payload.get("start", "")), float(payload.get("end", ""))
            transcript = payload.get("transcript", "")
            if not isinstance(transcript, str):
                raise ValueError("The transcript must be text.")
            realign_region(path, uploads_root / job_id / item["wav"], index, payload.get("revision"),
                           start, end, transcript, align_segment, grid_for_review)
        except EditConflict as exc:
            return jsonify(error=str(exc)), 409
        except (ValueError, TypeError, parselmouth.PraatError) as exc:
            return jsonify(error=str(exc) or "Check the time range and transcript."), 422
        return data(job_id, index)

    @blueprint.route("/review/<job_id>/undo/<int:index>", methods=["POST"])
    @login_required
    def undo(job_id, index):
        item = item_for(job_id, index)
        try:
            validate_csrf(request.headers.get("X-CSRFToken"))
        except ValidationError:
            return jsonify(error="Your session expired. Reload this page."), 400
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify(error="Invalid request format."), 400
        try:
            undo_region(jobs_root / job_id / item["out"], index, payload.get("revision"))
        except EditConflict as exc:
            return jsonify(error=str(exc)), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 422
        return data(job_id, index)

    @blueprint.route("/review/<job_id>/original/<int:index>")
    @login_required
    def original(job_id, index):
        item = item_for(job_id, index)
        directory = edit_directory(jobs_root / job_id / item["out"], index)
        return send_from_directory(directory, "original.TextGrid", as_attachment=True,
                                   download_name=Path(item["out"]).stem + ".original.TextGrid")

    app.register_blueprint(blueprint)
