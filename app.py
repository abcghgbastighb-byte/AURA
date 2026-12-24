"""AURA - music finder and high-quality audio downloader (Flask server)."""

from __future__ import annotations

import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from flask import Flask, Response, abort, jsonify, render_template, request, send_file, stream_with_context

import analysis
import engine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("aura.app")

app = Flask(__name__)
app.json.ensure_ascii = False

JOBS: dict[str, dict[str, Any]] = {}
JOBS_LOCK = threading.Lock()
DOWNLOAD_SEMAPHORE = threading.Semaphore(2)
JOB_MAX_AGE = 24 * 60 * 60

MIX_JOBS: dict[str, dict[str, Any]] = {}
MIX_LOCK = threading.Lock()
MIX_MAX_AGE = 60 * 60


def _now() -> float:
    return time.time()


def _update_job(job_id: str, **fields: Any) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            return
        job.update(fields)
        job["updated_at"] = _now()


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "id", "status", "stage", "progress", "downloaded_bytes", "total_bytes", "speed", "eta",
        "title", "artist", "format", "quality", "file_name", "file_size", "ext", "mime",
        "quality_label", "source", "duration", "error", "download_url", "stream_url", "created_at",
    )
    return {key: job.get(key) for key in allowed if key in job}


def _cleanup_jobs() -> None:
    cutoff = _now() - JOB_MAX_AGE
    with JOBS_LOCK:
        for job_id in [key for key, job in JOBS.items() if job.get("created_at", 0) < cutoff]:
            JOBS.pop(job_id, None)


def _run_job(job_id: str, video_id: str, fmt_key: str, kbps: int | None) -> None:
    with DOWNLOAD_SEMAPHORE:
        _update_job(job_id, status="running", stage="Verbinde mit der Audioquelle …", progress=1)
        try:
            result = engine.download_track(
                video_id,
                fmt_key,
                kbps,
                progress_cb=lambda payload: _update_job(job_id, **payload),
            )
            _update_job(
                job_id,
                status="done",
                stage="Fertig!",
                progress=100,
                speed=None,
                eta=None,
                title=result["title"],
                artist=result["artist"],
                file_path=result["file_path"],
                file_name=result["file_name"],
                file_size=result["file_size"],
                ext=result["ext"],
                mime=result["mime"],
                quality_label=result["quality_label"],
                source=result["source"],
                duration=result["duration"],
                download_url=f"/api/file/{job_id}",
                stream_url=f"/api/file/{job_id}?inline=1",
            )
        except engine.EngineError as exc:
            log.warning("Job %s failed: %s", job_id, exc)
            _update_job(job_id, status="error", stage="Fehlgeschlagen", error=str(exc), speed=None, eta=None)
        except Exception:
            log.exception("Unexpected job failure: %s", job_id)
            _update_job(
                job_id,
                status="error",
                stage="Fehlgeschlagen",
                error="Etwas ist schiefgelaufen. Bitte versuche es noch einmal.",
                speed=None,
                eta=None,
            )


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/health")
def health():
    return jsonify({"ok": True, **engine.engine_status()})


@app.get("/api/search")
def api_search():
    query = request.args.get("q", "")
    try:
        result = engine.search_songs(query)
    except engine.EngineError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(result)


@app.post("/api/download")
def api_download():
    data = request.get_json(silent=True) or {}
    video_id = str(data.get("video_id") or "")
    fmt_key = str(data.get("format") or "").lower()
    kbps = data.get("quality")

    if not engine.VIDEO_ID_RE.match(video_id):
        return jsonify({"error": "Ungültiger Treffer."}), 400
    if fmt_key not in engine.FORMATS:
        return jsonify({"error": "Dieses Format wird nicht unterstützt."}), 400
    spec = engine.FORMATS[fmt_key]
    if spec["lossy"]:
        try:
            kbps = int(kbps) if kbps is not None else spec["qualities"][0]
        except (TypeError, ValueError):
            kbps = spec["qualities"][0]
        if kbps not in spec["qualities"]:
            kbps = spec["qualities"][0]
    else:
        kbps = None

    _cleanup_jobs()
    job_id = uuid.uuid4().hex[:16]
    with JOBS_LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "video_id": video_id,
            "status": "queued",
            "stage": "In Warteschlange …",
            "progress": 0,
            "format": fmt_key,
            "quality": kbps,
            "created_at": _now(),
            "updated_at": _now(),
        }

    worker = threading.Thread(
        target=_run_job,
        args=(job_id, video_id, fmt_key, kbps),
        name=f"aura-download-{job_id[:6]}",
        daemon=True,
    )
    worker.start()

    with JOBS_LOCK:
        job = _public_job(JOBS[job_id])
    return jsonify(job), 202


@app.get("/api/job/<job_id>")
def api_job(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            return jsonify({"error": "Dieser Download-Job existiert nicht mehr."}), 404
        return jsonify(_public_job(job))


PREVIEW_MIME = {
    "webm": "audio/webm",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "mp3": "audio/mpeg",
}


@app.get("/api/preview/<video_id>")
def api_preview(video_id: str):
    """Stream the best audio source so the browser can play a quick preview."""
    if not engine.VIDEO_ID_RE.match(video_id):
        abort(404)
    range_header = request.headers.get("Range")
    upstream = None
    target: dict[str, Any] | None = None
    for attempt in range(2):
        try:
            target = engine.get_stream_target(video_id, refresh=attempt > 0)
        except engine.EngineError as exc:
            log.info("Preview lookup failed for %s: %s", video_id, exc)
            if attempt == 0:
                time.sleep(0.5)
                continue
            break
        headers = {
            "User-Agent": engine.USER_AGENT,
            "Accept": "*/*",
            "Origin": "https://www.youtube.com",
            "Referer": "https://www.youtube.com/",
            **target["headers"],
        }
        if range_header:
            headers["Range"] = range_header
        try:
            upstream = urllib.request.urlopen(
                urllib.request.Request(target["url"], headers=headers), timeout=20
            )
            break
        except urllib.error.HTTPError as exc:
            log.info("Preview upstream error for %s: %s", video_id, exc)
            if exc.code in (403, 404, 410) and attempt == 0:
                time.sleep(0.5)
                continue
            break
        except Exception as exc:
            log.info("Preview upstream failed for %s: %s", video_id, exc)
            break
    if upstream is None or target is None:
        return jsonify({"error": "Die Hörprobe konnte gerade nicht geladen werden. Bitte versuche es noch einmal."}), 502

    response_headers = {
        "Content-Type": PREVIEW_MIME.get(target["ext"], "audio/webm"),
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-store",
    }
    for key in ("Content-Length", "Content-Range"):
        value = upstream.headers.get(key)
        if value:
            response_headers[key] = value
    status = getattr(upstream, "status", 200) or 200

    def generate():
        try:
            while True:
                chunk = upstream.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        except Exception:
            pass
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    return Response(
        stream_with_context(generate()),
        status=status,
        headers=response_headers,
        direct_passthrough=True,
    )


@app.get("/api/file/<job_id>")
def api_file(job_id: str):
    inline = request.args.get("inline") == "1"
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None or job.get("status") != "done":
            abort(404)
        path = job.get("file_path")
        file_name = job.get("file_name") or "musik"
        mime = job.get("mime") or "application/octet-stream"

    if not path or not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        mimetype=mime,
        as_attachment=not inline,
        download_name=file_name,
        conditional=True,
        max_age=0,
    )


def _public_mix_job(job: dict[str, Any]) -> dict[str, Any]:
    allowed = ("id", "status", "stage", "progress", "seed", "results", "checked", "message", "error")
    return {key: job.get(key) for key in allowed if key in job}


def _update_mix_job(job_id: str, **fields: Any) -> None:
    with MIX_LOCK:
        job = MIX_JOBS.get(job_id)
        if job is None:
            return
        job.update(fields)


def _run_mix_job(job_id: str, video_id: str) -> None:
    try:
        result = analysis.find_mixes(
            video_id,
            progress_cb=lambda payload: _update_mix_job(job_id, **payload),
        )
        _update_mix_job(
            job_id,
            status="done",
            stage="Fertig!",
            progress=100,
            seed=result["seed"],
            results=result["results"],
            checked=result.get("checked", 0),
            message=result.get("message"),
        )
    except engine.EngineError as exc:
        log.warning("Mix job %s failed: %s", job_id, exc)
        _update_mix_job(job_id, status="error", stage="Fehlgeschlagen", error=str(exc))
    except Exception:
        log.exception("Unexpected mix job failure: %s", job_id)
        _update_mix_job(
            job_id,
            status="error",
            stage="Fehlgeschlagen",
            error="Die Analyse ist fehlgeschlagen. Bitte versuche es noch einmal.",
        )


@app.post("/api/analyze")
def api_analyze():
    data = request.get_json(silent=True) or {}
    video_id = str(data.get("video_id") or "")
    if not engine.VIDEO_ID_RE.match(video_id):
        return jsonify({"error": "Ungültiger Treffer."}), 400
    try:
        record = analysis.analyze_video(video_id)
    except engine.EngineError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(record)


@app.post("/api/mix")
def api_mix():
    data = request.get_json(silent=True) or {}
    video_id = str(data.get("video_id") or "")
    if not engine.VIDEO_ID_RE.match(video_id):
        return jsonify({"error": "Ungültiger Treffer."}), 400

    cutoff = _now() - MIX_MAX_AGE
    with MIX_LOCK:
        for key in [jid for jid, job in MIX_JOBS.items() if job.get("created_at", 0) < cutoff]:
            MIX_JOBS.pop(key, None)
        job_id = uuid.uuid4().hex[:16]
        MIX_JOBS[job_id] = {
            "id": job_id,
            "status": "queued",
            "stage": "Analyse wird vorbereitet …",
            "progress": 0,
            "created_at": _now(),
        }

    worker = threading.Thread(target=_run_mix_job, args=(job_id, video_id), name=f"aura-mix-{job_id[:6]}", daemon=True)
    worker.start()

    with MIX_LOCK:
        job = _public_mix_job(MIX_JOBS[job_id])
    return jsonify(job), 202


@app.get("/api/mix/<job_id>")
def api_mix_job(job_id: str):
    with MIX_LOCK:
        job = MIX_JOBS.get(job_id)
        if job is None:
            return jsonify({"error": "Diese Analyse existiert nicht mehr."}), 404
        return jsonify(_public_mix_job(job))


@app.get("/song/<video_id>")
def song_page(video_id: str):
    """Own page for every song, so it can be opened in a new tab."""
    if not engine.VIDEO_ID_RE.match(video_id):
        abort(404)
    return render_template("song.html", video_id=video_id)


if __name__ == "__main__":
    port_value = os.environ.get("PORT", "").strip()
    port = int(port_value) if port_value.isdigit() and int(port_value) > 0 else 5000
    log.info("AURA läuft auf http://127.0.0.1:%s", port)
    if os.environ.get("AURA_OPEN_BROWSER") == "1":
        import webbrowser

        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
