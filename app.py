"""AURA - music finder and high-quality audio downloader (Flask server)."""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path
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

PLAYLIST_JOBS: dict[str, dict[str, Any]] = {}
PLAYLIST_LOCK = threading.Lock()
PLAYLIST_MAX_AGE = 60 * 60

PLAYLIST_DL_JOBS: dict[str, dict[str, Any]] = {}
PLAYLIST_DL_LOCK = threading.Lock()
PLAYLIST_DL_MAX_AGE = 6 * 60 * 60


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


# ---------------------------------------------------------------------------
# Playlist jobs
# ---------------------------------------------------------------------------

def _public_playlist_job(job: dict[str, Any]) -> dict[str, Any]:
    allowed = ("id", "status", "stage", "progress", "seed", "items", "checked", "message", "error")
    return {key: job.get(key) for key in allowed if key in job}


def _update_playlist_job(job_id: str, **fields: Any) -> None:
    with PLAYLIST_LOCK:
        job = PLAYLIST_JOBS.get(job_id)
        if job is None:
            return
        job.update(fields)


def _run_playlist_job(job_id: str, video_id: str, count: int) -> None:
    try:
        result = analysis.build_playlist(
            video_id,
            count,
            progress_cb=lambda payload: _update_playlist_job(job_id, **payload),
        )
        _update_playlist_job(
            job_id,
            status="done",
            stage="Fertig!",
            progress=100,
            seed=result["seed"],
            items=result["items"],
            checked=result.get("checked", 0),
            message=result.get("message"),
        )
    except engine.EngineError as exc:
        log.warning("Playlist job %s failed: %s", job_id, exc)
        _update_playlist_job(job_id, status="error", stage="Fehlgeschlagen", error=str(exc))
    except Exception:
        log.exception("Unexpected playlist job failure: %s", job_id)
        _update_playlist_job(
            job_id,
            status="error",
            stage="Fehlgeschlagen",
            error="Die Playlist konnte nicht erstellt werden. Bitte versuche es noch einmal.",
        )


@app.post("/api/playlist")
def api_playlist():
    data = request.get_json(silent=True) or {}
    video_id = str(data.get("video_id") or "")
    if not engine.VIDEO_ID_RE.match(video_id):
        return jsonify({"error": "Ungültiger Treffer."}), 400
    try:
        count = int(data.get("count") or analysis.PLAYLIST_DEFAULT)
    except (TypeError, ValueError):
        count = analysis.PLAYLIST_DEFAULT
    count = max(2, min(analysis.PLAYLIST_MAX, count))

    cutoff = _now() - PLAYLIST_MAX_AGE
    with PLAYLIST_LOCK:
        for key in [jid for jid, job in PLAYLIST_JOBS.items() if job.get("created_at", 0) < cutoff]:
            PLAYLIST_JOBS.pop(key, None)
        job_id = uuid.uuid4().hex[:16]
        PLAYLIST_JOBS[job_id] = {
            "id": job_id,
            "status": "queued",
            "stage": "Playlist wird vorbereitet …",
            "progress": 0,
            "created_at": _now(),
        }

    worker = threading.Thread(
        target=_run_playlist_job,
        args=(job_id, video_id, count),
        name=f"aura-playlist-{job_id[:6]}",
        daemon=True,
    )
    worker.start()

    with PLAYLIST_LOCK:
        job = _public_playlist_job(PLAYLIST_JOBS[job_id])
    return jsonify(job), 202


@app.get("/api/playlist/<job_id>")
def api_playlist_job(job_id: str):
    with PLAYLIST_LOCK:
        job = PLAYLIST_JOBS.get(job_id)
        if job is None:
            return jsonify({"error": "Diese Playlist existiert nicht mehr."}), 404
        return jsonify(_public_playlist_job(job))


def _public_playlist_dl_job(job: dict[str, Any]) -> dict[str, Any]:
    allowed = (
        "id", "status", "stage", "progress", "count", "error", "download_url", "file_name", "file_size", "created_at",
    )
    return {key: job.get(key) for key in allowed if key in job}


def _update_playlist_dl_job(job_id: str, **fields: Any) -> None:
    with PLAYLIST_DL_LOCK:
        job = PLAYLIST_DL_JOBS.get(job_id)
        if job is None:
            return
        job.update(fields)


def _run_playlist_download(job_id: str, video_ids: list[str], fmt_key: str, kbps: int | None, name: str) -> None:
    workdir = Path(tempfile.mkdtemp(prefix=f"aura_pldl_{job_id}_", dir=str(engine.WORK_DIR)))
    try:
        total = len(video_ids)
        packed: list[tuple[Path, str]] = []
        m3u_lines = ["#EXTM3U"]
        used_names: set[str] = set()
        num_width = max(2, len(str(total)))
        _update_playlist_dl_job(job_id, status="running", stage="Playlist-Download wird vorbereitet …", progress=1, count=total)
        for index, video_id in enumerate(video_ids):
            base = index / total

            def hook(payload: dict[str, Any], base: float = base, number: int = index + 1) -> None:
                sub = float(payload.get("progress") or 0.0)
                stage = payload.get("stage") or "Audio wird geladen …"
                prefix = f"Lied {number}/{total}"
                _update_playlist_dl_job(
                    job_id,
                    status="running",
                    stage=f"{prefix}: {stage}",
                    progress=round((base + (sub / 100.0) / total) * 100.0, 1),
                )

            _update_playlist_dl_job(
                job_id,
                status="running",
                stage=f"Lied {index + 1}/{total} wird geladen …",
                progress=round(base * 100.0, 1),
            )
            result = engine.download_track(video_id, fmt_key, kbps, progress_cb=hook)
            source = Path(result["file_path"])
            raw_name = str(result.get("file_name") or source.name)
            arcname = f"{index + 1:0{num_width}d} - {raw_name}"
            if arcname in used_names:
                stem, dot, ext = arcname.rpartition(".")
                arcname = f"{stem} ({index + 1}).{ext}" if dot else f"{arcname} ({index + 1})"
                while arcname in used_names:
                    arcname = f"{arcname}_{index + 1}"
            used_names.add(arcname)
            if source.is_file():
                destination = workdir / arcname
                shutil.copy2(source, destination)
                packed.append((destination, arcname))
            artist = result.get("artist") or ""
            title = result.get("title") or ""
            m3u_lines.append(f"#EXTINF:-1,{artist} - {title}" if artist else f"#EXTINF:-1,{title}")
            m3u_lines.append(arcname)

        if not packed:
            raise engine.EngineError("Die Playlist konnte nicht erstellt werden.")

        _update_playlist_dl_job(job_id, status="running", stage="Playlist wird verpackt …", progress=98, count=total)
        zip_name = engine.safe_filename(name or "AURA Playlist") + ".zip"
        zip_path = workdir / zip_name
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as archive:
            for path, arcname in packed:
                archive.write(path, arcname=arcname)
            archive.writestr("Playlist.m3u", "\n".join(m3u_lines) + "\n")
        for path, _ in packed:
            try:
                path.unlink()
            except OSError:
                pass
        _update_playlist_dl_job(
            job_id,
            status="done",
            stage="Fertig!",
            progress=100,
            count=total,
            file_path=str(zip_path),
            file_name=zip_name,
            file_size=zip_path.stat().st_size,
            download_url=f"/api/playlist/file/{job_id}",
        )
    except engine.EngineError as exc:
        log.warning("Playlist download %s failed: %s", job_id, exc)
        _update_playlist_dl_job(job_id, status="error", stage="Fehlgeschlagen", error=str(exc))
        shutil.rmtree(workdir, ignore_errors=True)
    except Exception:
        log.exception("Unexpected playlist download failure: %s", job_id)
        _update_playlist_dl_job(
            job_id,
            status="error",
            stage="Fehlgeschlagen",
            error="Der Playlist-Download ist fehlgeschlagen. Bitte versuche es noch einmal.",
        )
        shutil.rmtree(workdir, ignore_errors=True)


@app.post("/api/playlist/download")
def api_playlist_download():
    data = request.get_json(silent=True) or {}
    raw_ids = data.get("video_ids")
    if not isinstance(raw_ids, list):
        return jsonify({"error": "Die Playlist ist leer."}), 400
    video_ids: list[str] = []
    for item in raw_ids[: analysis.PLAYLIST_MAX]:
        video_id = str(item or "")
        if not engine.VIDEO_ID_RE.match(video_id):
            return jsonify({"error": "Ungültiger Treffer in der Playlist."}), 400
        video_ids.append(video_id)
    if not video_ids:
        return jsonify({"error": "Die Playlist ist leer."}), 400

    fmt_key = str(data.get("format") or "").lower()
    if fmt_key not in engine.FORMATS:
        return jsonify({"error": "Dieses Format wird nicht unterstützt."}), 400
    kbps = data.get("quality")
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
    name = str(data.get("name") or "AURA Playlist")[:120]

    cutoff = _now() - PLAYLIST_DL_MAX_AGE
    with PLAYLIST_DL_LOCK:
        for key in [jid for jid, job in PLAYLIST_DL_JOBS.items() if job.get("created_at", 0) < cutoff]:
            old = PLAYLIST_DL_JOBS.pop(key, None)
            old_path = old.get("file_path") if old else None
            if old_path:
                try:
                    shutil.rmtree(Path(old_path).parent, ignore_errors=True)
                except Exception:
                    pass
        job_id = uuid.uuid4().hex[:16]
        PLAYLIST_DL_JOBS[job_id] = {
            "id": job_id,
            "status": "queued",
            "stage": "Playlist-Download wird vorbereitet …",
            "progress": 0,
            "count": len(video_ids),
            "created_at": _now(),
        }

    worker = threading.Thread(
        target=_run_playlist_download,
        args=(job_id, video_ids, fmt_key, kbps, name),
        name=f"aura-pldl-{job_id[:6]}",
        daemon=True,
    )
    worker.start()

    with PLAYLIST_DL_LOCK:
        job = _public_playlist_dl_job(PLAYLIST_DL_JOBS[job_id])
    return jsonify(job), 202


@app.get("/api/playlist/download/<job_id>")
def api_playlist_download_job(job_id: str):
    with PLAYLIST_DL_LOCK:
        job = PLAYLIST_DL_JOBS.get(job_id)
        if job is None:
            return jsonify({"error": "Dieser Playlist-Download existiert nicht mehr."}), 404
        return jsonify(_public_playlist_dl_job(job))


@app.get("/api/playlist/file/<job_id>")
def api_playlist_file(job_id: str):
    with PLAYLIST_DL_LOCK:
        job = PLAYLIST_DL_JOBS.get(job_id)
        if job is None or job.get("status") != "done":
            abort(404)
        path = job.get("file_path")
        file_name = job.get("file_name") or "AURA Playlist.zip"
    if not path or not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        mimetype="application/zip",
        as_attachment=True,
        download_name=file_name,
        conditional=True,
        max_age=0,
    )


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
