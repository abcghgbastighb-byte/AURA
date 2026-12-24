"""DJ analysis for AURA: tempo (BPM), musical key (Camelot) and genre, plus harmonic mix suggestions."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

import yt_dlp

try:
    import numpy as np
except Exception:  # pragma: no cover - numpy is a hard requirement for analysis
    np = None  # type: ignore[assignment]

import engine

log = logging.getLogger("aura.analysis")

SAMPLE_RATE = 22050

# Camelot wheel: number -> tonic pitch class for major ("B") and minor ("A") keys.
MAJOR_CAMELOT = {0: 8, 1: 3, 2: 10, 3: 5, 4: 12, 5: 7, 6: 2, 7: 9, 8: 4, 9: 11, 10: 6, 11: 1}
MINOR_CAMELOT = {0: 5, 1: 12, 2: 7, 3: 2, 4: 9, 5: 4, 6: 11, 7: 6, 8: 1, 9: 8, 10: 3, 11: 10}

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Key profiles: Krumhansl-Kessler and Temperley. Both are averaged for more stable results.
MAJOR_PROFILES = [
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
    [5.0, 2.0, 3.5, 2.0, 4.5, 4.0, 2.0, 4.5, 2.0, 3.5, 1.5, 4.0],
]
MINOR_PROFILES = [
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
    [5.0, 2.0, 3.5, 4.5, 2.0, 4.0, 2.0, 4.5, 3.5, 2.0, 1.5, 4.0],
]

GENRE_RULES: list[tuple[str, str]] = [
    (r"\btech[- ]?house\b", "Tech-House"),
    (r"\bdrum\s*(?:and|&|n)\s*bass\b|\bdnb\b|\bd&b\b", "Drum & Bass"),
    (r"\bhardstyle\b|\bhardcore\b|\bgabber\b", "Hardstyle"),
    (r"\bdubstep\b|\briddim\b", "Dubstep"),
    (r"\bphonk\b|\bdrift phonk\b", "Phonk"),
    (r"\bdrill\b", "Drill"),
    (r"\btrap\b", "Trap"),
    (r"\bhip[- ]?hop\b|\brap\b|\bdeutschrap\b", "Hip-Hop"),
    (r"\btechno\b", "Techno"),
    (r"\bdeep\s*house\b|\bprogressive\s*house\b|\bhouse\b", "House"),
    (r"\btrance\b", "Trance"),
    (r"\bdaft\s*punk\b|\belectro\b|\bedm\b|\belectronic\b|\bdance\b", "Electronic"),
    (r"\bsynthwave\b|\bretrowave\b|\bvaporwave\b", "Synthwave"),
    (r"\blo[- ]?fi\b", "Lo-Fi"),
    (r"\br\s*&\s*b\b|\brnb\b|\bsoul\b", "R&B / Soul"),
    (r"\breggaeton\b|\blatin\b|\bsalsa\b|\bbachata\b", "Latin"),
    (r"\bafrobeats\b|\bafrobeat\b|\bamapiano\b", "Afro"),
    (r"\bdancehall\b|\breggae\b|\bska\b", "Reggae / Dancehall"),
    (r"\bmetal\b|\bhardcore punk\b", "Metal"),
    (r"\bpunk\b", "Punk"),
    (r"\brock\b", "Rock"),
    (r"\bindie\b|\balternative\b", "Indie / Alternative"),
    (r"\bpop\b", "Pop"),
    (r"\bjazz\b|\bswing\b", "Jazz"),
    (r"\bblues\b", "Blues"),
    (r"\bfunk\b|\bdisco\b", "Funk / Disco"),
    (r"\bcountry\b", "Country"),
    (r"\bfolk\b|\bacoustic\b|\bballad\b", "Folk / Ballade"),
    (r"\bschlager\b", "Schlager"),
    (r"\bklassik\b|\bclassical\b|\borchester\b|\borchestra\b|\bsymphon", "Klassik"),
]

GENRE_PATTERNS = [(re.compile(pattern, re.IGNORECASE), label) for pattern, label in GENRE_RULES]

CACHE_DIR = engine.WORK_DIR / "analysis"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_FILE = CACHE_DIR / "cache.json"
CACHE_LOCK = threading.Lock()
CACHE_TTL = 14 * 24 * 60 * 60
_MEM_CACHE: dict[str, dict[str, Any]] | None = None


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def _load_cache() -> dict[str, dict[str, Any]]:
    global _MEM_CACHE
    if _MEM_CACHE is not None:
        return _MEM_CACHE
    data: dict[str, dict[str, Any]] = {}
    try:
        if CACHE_FILE.is_file():
            raw = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
    except Exception as exc:
        log.warning("Could not read analysis cache: %s", exc)
    _MEM_CACHE = data
    return data


def _save_cache() -> None:
    if _MEM_CACHE is None:
        return
    try:
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_MEM_CACHE, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CACHE_FILE)
    except Exception as exc:
        log.warning("Could not write analysis cache: %s", exc)


def _cache_get(video_id: str) -> dict[str, Any] | None:
    with CACHE_LOCK:
        item = _load_cache().get(video_id)
    if not item:
        return None
    if time.time() - float(item.get("ts", 0)) > CACHE_TTL:
        return None
    return dict(item)


def _cache_put(video_id: str, value: dict[str, Any]) -> None:
    with CACHE_LOCK:
        _load_cache()[video_id] = {**value, "ts": time.time()}
        _save_cache()


# ---------------------------------------------------------------------------
# Signal helpers
# ---------------------------------------------------------------------------

def _read_pcm(path: Path, max_seconds: float = 210.0) -> "np.ndarray":
    """Decode a file to mono 16-bit PCM at SAMPLE_RATE with FFmpeg."""
    if np is None:
        raise engine.EngineError("Die Analyse braucht NumPy. Bitte führe „pip install -r requirements.txt“ aus.")
    cmd = [
        engine.FFMPEG, "-v", "error", "-i", str(path),
        "-t", str(max_seconds), "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "s16le", "-",
    ]
    try:
        process = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as exc:
        raise engine.EngineError("FFmpeg wurde nicht gefunden. Bitte installiere die Abhängigkeiten neu.") from exc
    except subprocess.TimeoutExpired as exc:
        raise engine.EngineError("Die Audiodatei konnte nicht analysiert werden.") from exc
    if process.returncode != 0 or not process.stdout:
        raise engine.EngineError("Die Audiodatei konnte nicht analysiert werden.")
    return np.frombuffer(process.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def detect_bpm(samples: "np.ndarray", sr: int = SAMPLE_RATE) -> tuple[float, float]:
    """Estimate tempo from the spectral flux with autocorrelation. Returns (bpm, confidence)."""
    hop, n_fft = 512, 1024
    if len(samples) < n_fft * 16:
        raise engine.EngineError("Der Titel ist zu kurz für eine Tempo-Analyse.")
    frames = np.lib.stride_tricks.sliding_window_view(samples, n_fft)[::hop]
    if len(frames) > 9000:
        frames = frames[:9000]
    window = np.hanning(n_fft).astype(np.float32)
    mag = np.abs(np.fft.rfft(frames * window, axis=1))
    logmag = np.log1p(10.0 * mag)
    flux = np.maximum(np.diff(logmag, axis=0), 0.0).sum(axis=1)
    flux = flux - flux.mean()
    if not np.any(flux):
        raise engine.EngineError("Im Titel wurde kein Rhythmus gefunden.")
    size = 1 << int(np.ceil(np.log2(2 * len(flux))))
    spectrum = np.fft.rfft(flux, size)
    acf = np.fft.irfft(spectrum * np.conj(spectrum), size)[: len(flux)]
    if acf[0] <= 0:
        raise engine.EngineError("Im Titel wurde kein Rhythmus gefunden.")
    fps = sr / hop
    lo = max(2, int(np.floor(60.0 * fps / 200.0)))
    hi = min(len(acf) - 2, int(np.ceil(60.0 * fps / 60.0)))
    if hi <= lo:
        raise engine.EngineError("Der Titel ist zu kurz für eine Tempo-Analyse.")
    lags = np.arange(lo, hi + 1)
    bpms = 60.0 * fps / lags
    norm = acf[lo : hi + 1] / acf[0]
    prior = np.exp(-0.5 * (np.log2(bpms / 120.0) / 0.9) ** 2)
    score = norm * prior
    index = int(np.argmax(score))
    lag = float(lags[index])
    if 0 < index < len(lags) - 1:
        y0, y1, y2 = float(norm[index - 1]), float(norm[index]), float(norm[index + 1])
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-12:
            lag += 0.5 * (y0 - y2) / denom
    bpm = 60.0 * fps / lag if lag > 0 else 0.0
    while bpm and bpm < 70.0:
        bpm *= 2.0
    while bpm > 180.0:
        bpm /= 2.0
    # Prefer the double tempo when the beat is clearly there too (half-time tracks).
    peak_index = int(round(float(lags[index])))
    double_lag = float(lags[index]) / 2.0
    double_index = int(round(double_lag))
    if (
        bpm * 2.0 <= 180.0
        and 1 <= double_index < len(acf) - 1
        and acf[peak_index] > 0
        and acf[double_index] >= 0.6 * acf[peak_index]
    ):
        y0, y1, y2 = float(acf[double_index - 1]), float(acf[double_index]), float(acf[double_index + 1])
        denom = y0 - 2.0 * y1 + y2
        refined = double_lag + (0.5 * (y0 - y2) / denom if abs(denom) > 1e-12 else 0.0)
        if refined > 0:
            bpm = 60.0 * fps / refined
    confidence = float(max(0.0, min(1.0, norm[index] * 8.0)))
    return round(bpm, 1), round(confidence, 2)


def detect_key(samples: "np.ndarray", sr: int = SAMPLE_RATE) -> dict[str, Any]:
    """Estimate the musical key from a chromagram and Krumhansl-Kessler profiles."""
    n_fft, hop = 8192, 4096
    if len(samples) < n_fft * 2:
        raise engine.EngineError("Der Titel ist zu kurz für eine Tonart-Analyse.")
    frames = np.lib.stride_tricks.sliding_window_view(samples, n_fft)[::hop][:400]
    window = np.hanning(n_fft).astype(np.float32)
    power = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    band = np.nonzero((freqs >= 60.0) & (freqs <= 2500.0))[0]
    bin_energy = power[:, band].sum(axis=0)
    midi = 69.0 + 12.0 * np.log2(freqs[band] / 440.0)
    pitch_classes = np.round(midi).astype(int) % 12
    chroma = np.zeros(12, dtype=np.float64)
    np.add.at(chroma, pitch_classes, bin_energy.astype(np.float64))
    if chroma.sum() <= 0:
        raise engine.EngineError("Die Tonart konnte nicht bestimmt werden.")
    chroma = chroma / chroma.sum()

    def correlate(profiles: list[list[float]], shift: int) -> float:
        values = []
        for profile in profiles:
            rotated = np.roll(np.asarray(profile, dtype=np.float64), shift)
            values.append(float(np.corrcoef(chroma, rotated)[0, 1]))
        return sum(values) / len(values)

    candidates: list[tuple[float, int, str]] = []
    for tonic in range(12):
        candidates.append((correlate(MAJOR_PROFILES, tonic), tonic, "dur"))
        candidates.append((correlate(MINOR_PROFILES, tonic), tonic, "moll"))
    candidates.sort(key=lambda item: item[0], reverse=True)
    best_corr, tonic, mode = candidates[0]
    second = candidates[1][0] if len(candidates) > 1 else 0.0
    camelot_num = MAJOR_CAMELOT[tonic] if mode == "dur" else MINOR_CAMELOT[tonic]
    camelot_letter = "B" if mode == "dur" else "A"
    name = f"{NOTE_NAMES[tonic]}{'' if mode == 'dur' else 'm'}"
    return {
        "camelot": f"{camelot_num}{camelot_letter}",
        "camelot_number": camelot_num,
        "camelot_letter": camelot_letter,
        "name": name,
        "mode": mode,
        "tonic": NOTE_NAMES[tonic],
        "confidence": round(float(max(0.0, min(1.0, (best_corr - second) * 6.0))), 2),
    }


def _estimate_genre(info: dict[str, Any]) -> str | None:
    parts = [
        str(info.get("genre") or ""),
        str(info.get("title") or ""),
        str(info.get("channel") or info.get("uploader") or ""),
        str(info.get("description") or "")[:900],
    ]
    tags = info.get("tags")
    if isinstance(tags, (list, tuple)):
        parts.append(" ".join(str(tag) for tag in tags[:30]))
    text = " ".join(parts)
    if not text.strip():
        return None
    for pattern, label in GENRE_PATTERNS:
        if pattern.search(text):
            return label
    return None


def _analyze_file(path: Path) -> dict[str, Any]:
    samples = _read_pcm(path)
    if len(samples) < SAMPLE_RATE * 20:
        raise engine.EngineError("Der Titel ist zu kurz für eine Analyse.")
    # Use the middle part so intros and outros do not distort the result.
    total = len(samples)
    start = int(total * 0.1)
    end = min(total, start + SAMPLE_RATE * 180)
    window = samples[start:end]
    bpm, bpm_conf = detect_bpm(window)
    key = detect_key(window)
    return {
        "bpm": bpm,
        "bpm_confidence": bpm_conf,
        "key": key,
    }


# ---------------------------------------------------------------------------
# Public analysis API
# ---------------------------------------------------------------------------

def _download_for_analysis(video_id: str) -> tuple[dict[str, Any], Path, Path]:
    """Download the best audio source of a video. Returns (info, file path, work dir)."""
    workdir = Path(tempfile.mkdtemp(prefix=f"aura_an_{video_id}_", dir=str(engine.WORK_DIR)))
    opts = {
        **engine.YDL_BASE,
        "skip_download": False,
        "format": "bestaudio[ext=webm]/bestaudio",
        "outtmpl": str(workdir / "source.%(ext)s"),
        "noprogress": True,
        "overwrites": True,
        "retries": 3,
        "socket_timeout": 25,
        "cachedir": str(engine.WORK_DIR / "cache"),
    }
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    last_error: Exception | None = None
    for attempt in range(1, 3):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(watch_url, download=True)
            if not isinstance(info, dict):
                raise engine.EngineError("Die Audioquelle konnte nicht gelesen werden.")
            candidate: Path | None = None
            requested = info.get("requested_downloads") or []
            if requested and requested[0].get("filepath"):
                candidate = Path(requested[0]["filepath"])
            if not candidate or not candidate.exists():
                files = [
                    path for path in workdir.glob("source.*")
                    if path.suffix not in (".part", ".ytdl") and path.is_file()
                ]
                candidate = files[0] if files else None
            if not candidate or not candidate.exists():
                raise engine.EngineError("Die Audiodatei wurde nicht gefunden.")
            return info, candidate, workdir
        except engine.EngineError:
            raise
        except Exception as exc:
            last_error = exc
            log.warning("Analysis download attempt %d/2 failed for %s: %s", attempt, video_id, exc)
            if attempt == 1:
                time.sleep(1.0)
    raise engine.EngineError(engine.friendly_error(last_error)) from last_error


def analyze_video(video_id: str) -> dict[str, Any]:
    """Analyze a YouTube video: BPM, key (Camelot) and an estimated genre."""
    video_id = str(video_id or "")
    if not engine.VIDEO_ID_RE.match(video_id):
        raise engine.EngineError("Ungültiger Treffer.")
    cached = _cache_get(video_id)
    if cached and cached.get("analysis"):
        return cached

    info, path, workdir = _download_for_analysis(video_id)
    try:
        analysis = _analyze_file(path)
        artist, track = engine.split_artist_track(
            info.get("title") or "Unbekannter Titel",
            info.get("channel") or info.get("uploader") or "",
        )
        record = {
            "id": video_id,
            "title": str(info.get("title") or "Unbekannter Titel"),
            "artist": artist,
            "track": track,
            "channel": str(info.get("channel") or info.get("uploader") or ""),
            "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "duration": int(info["duration"]) if isinstance(info.get("duration"), (int, float)) else None,
            "views": int(info["view_count"]) if isinstance(info.get("view_count"), (int, float)) else None,
            "genre": _estimate_genre(info),
            "analysis": analysis,
        }
        _cache_put(video_id, record)
        return record
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Harmonic mixing
# ---------------------------------------------------------------------------

def _harmonic_match(a: dict[str, Any], b: dict[str, Any]) -> tuple[int, str | None]:
    a_num, a_let = a["camelot_number"], a["camelot_letter"]
    b_num, b_let = b["camelot_number"], b["camelot_letter"]
    if a_num == b_num and a_let == b_let:
        return 30, "Gleiche Tonart"
    diff = min((a_num - b_num) % 12, (b_num - a_num) % 12)
    if a_let == b_let:
        if diff == 1:
            return 26, "Benachbarte Tonart (±1 auf dem Camelot-Rad)"
        if diff == 2:
            return 16, "Energie-Boost (+2 auf dem Camelot-Rad)"
    elif a_num == b_num:
        return 24, "Relative Dur/Moll-Parallele (A/B-Wechsel)"
    return 0, None


def _tempo_match(seed_bpm: float, other_bpm: float) -> tuple[int, float, str | None]:
    """Compare tempi, including half/double time. Returns (score, diff_percent, note)."""
    if not seed_bpm or not other_bpm:
        return 0, 100.0, None
    options = [(other_bpm, None), (other_bpm * 2.0, "halbes Tempo (doppelt zählen)"), (other_bpm / 2.0, "doppeltes Tempo (halbe Zeit)")]
    best = min(options, key=lambda item: abs(item[0] - seed_bpm))
    diff = abs(best[0] - seed_bpm) / seed_bpm * 100.0
    if diff <= 2.0:
        score = 30
    elif diff <= 4.0:
        score = 24
    elif diff <= 6.0:
        score = 18
    elif diff <= 10.0:
        score = 10
    else:
        score = 0
    return score, round(diff, 1), best[1]


def _mix_score(seed: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any] | None:
    seed_an = seed.get("analysis") or {}
    cand_an = candidate.get("analysis") or {}
    if not seed_an or not cand_an:
        return None
    harmonic_score, harmonic_note = _harmonic_match(seed_an["key"], cand_an["key"])
    tempo_score, diff, tempo_note = _tempo_match(seed_an["bpm"], cand_an["bpm"])
    # Keep a track when the key fits nicely (DJ can beatmatch or nudge the tempo),
    # or when the tempo is close even if the key differs.
    if harmonic_score <= 0 and tempo_score <= 0:
        return None
    if diff > 25.0:
        return None
    reasons: list[str] = []
    if harmonic_note:
        reasons.append(harmonic_note)
    if tempo_note and tempo_score > 0:
        reasons.append(tempo_note[0].upper() + tempo_note[1:])
    elif tempo_score > 0:
        reasons.append(f"Tempo passt ({diff} % Unterschied)")
    elif diff <= 12.0:
        reasons.append(f"Tempo ähnlich ({diff} % Unterschied)")
    else:
        reasons.append(f"Tempo lässt sich anpassen ({diff} % Unterschied)")
    genre_score = 0
    if seed.get("genre") and candidate.get("genre") and seed["genre"] == candidate["genre"]:
        genre_score = 8
        reasons.append(f"Gleiches Genre ({seed['genre']})")
    total = harmonic_score + tempo_score + genre_score
    return {
        "score": int(total),
        "tempo_diff": diff,
        "reasons": reasons[:3],
    }


def _related_entries(video_id: str, limit: int = 25) -> list[dict[str, Any]]:
    """Fetch YouTube's auto-generated mix ("similar songs") for a video."""
    opts = {
        **engine.YDL_BASE,
        "noplaylist": False,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "playlistend": limit,
    }
    url = f"https://www.youtube.com/watch?v={video_id}&list=RDAMVM{video_id}"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            result = ydl.extract_info(url, download=False)
    except Exception as exc:
        log.warning("Mix playlist failed for %s: %s", video_id, exc)
        return []
    entries = (result or {}).get("entries") or []
    return [entry for entry in entries if isinstance(entry, dict) and entry.get("id")]


def _pick_mix_candidates(entries: list[dict[str, Any]], seed_id: str, limit: int = 14) -> list[dict[str, Any]]:
    picked: list[dict[str, Any]] = []
    seen: set[str] = {seed_id}
    for entry in entries:
        video_id = str(entry.get("id") or "")
        if not engine.VIDEO_ID_RE.match(video_id) or video_id in seen:
            continue
        duration = entry.get("duration")
        if isinstance(duration, (int, float)) and (duration < 60 or duration > 600):
            continue
        title = str(entry.get("title") or "")
        if re.search(r"\b(full album|1 hour|one hour|mix\b.*\b\d{2,3}\s*min)", title, re.IGNORECASE):
            continue
        seen.add(video_id)
        picked.append(entry)
        if len(picked) >= limit:
            break
    return picked


def find_mixes(video_id: str, progress_cb: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Find tracks that mix well with the given song: harmonic key, close tempo, same genre."""
    def emit(stage: str, progress: float) -> None:
        if progress_cb:
            try:
                progress_cb({"stage": stage, "progress": progress})
            except Exception:
                log.exception("Mix progress callback failed")

    video_id = str(video_id or "")
    if not engine.VIDEO_ID_RE.match(video_id):
        raise engine.EngineError("Ungültiger Treffer.")

    emit("Analysiere deinen Song (BPM und Tonart) …", 5)
    seed = analyze_video(video_id)
    emit("Suche ähnliche Songs …", 15)
    entries = _related_entries(video_id)
    candidates = _pick_mix_candidates(entries, video_id)
    if not candidates:
        return {"seed": seed, "results": [], "message": "Keine ähnlichen Songs gefunden."}

    total = len(candidates)
    analysed: list[dict[str, Any]] = []
    done = 0
    emit(f"Analysiere {total} Kandidaten …", 20)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(analyze_video, str(entry["id"])): entry for entry in candidates}
        for future in as_completed(futures):
            entry = futures[future]
            done += 1
            try:
                record = future.result()
            except Exception as exc:
                log.info("Mix candidate %s failed: %s", entry.get("id"), exc)
                record = None
            if record:
                analysed.append(record)
            emit(f"Analysiere Kandidaten … {done}/{total}", 20 + (done / total) * 75)

    results: list[dict[str, Any]] = []
    for record in analysed:
        mix = _mix_score(seed, record)
        if not mix:
            continue
        item = {**record, "mix": mix}
        item.pop("analysis", None)
        item["bpm"] = record["analysis"]["bpm"]
        item["key"] = record["analysis"]["key"]
        results.append(item)
    results.sort(key=lambda item: (item["mix"]["score"], -item["mix"]["tempo_diff"]), reverse=True)
    emit("Fertig", 100)
    return {"seed": seed, "results": results[:6], "checked": total}
