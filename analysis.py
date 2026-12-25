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
import urllib.parse
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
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
# Bump when the analysis algorithms change, so old cached results are recalculated.
ANALYSIS_VERSION = 2

# How many candidates are analysed at the same time. One analysis is mostly waiting
# for YouTube (about 9 s per song), so more workers shorten the wait and do not
# change the result.
ANALYSIS_WORKERS = 6

# Shared pool for light work that runs alongside the heavy analysis
# (seed analysis, mix list fetches).
_PREFETCH_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="aura-prefetch")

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

# Bump when the genre lookup changes, so cached records get their genre refreshed.
GENRE_VERSION = 1

# iTunes genre names -> labels used by AURA.
ITUNES_GENRE_MAP = {
    "hip-hop/rap": "Hip-Hop",
    "r&b/soul": "R&B / Soul",
    "dance": "Electronic",
    "electronic": "Electronic",
    "house": "House",
    "techno": "Techno",
    "trance": "Trance",
    "alternative": "Indie / Alternative",
    "indie rock": "Indie / Alternative",
    "indie pop": "Indie / Alternative",
    "rock": "Rock",
    "hard rock": "Rock",
    "metal": "Metal",
    "punk": "Punk",
    "pop": "Pop",
    "singer/songwriter": "Folk / Ballade",
    "folk": "Folk / Ballade",
    "country": "Country",
    "jazz": "Jazz",
    "latin": "Latin",
    "reggae": "Reggae / Dancehall",
    "funk": "Funk / Disco",
    "classical": "Klassik",
    "schlager": "Schlager",
    "new age": "Ambient",
    "ambient": "Ambient",
}

# Genres that DJs mix into each other.
GENRE_FAMILIES = {
    "pop": {"Pop", "Electronic", "House", "Dance", "Electro", "Synthwave", "Disco", "Funk / Disco"},
    "urban": {"Hip-Hop", "R&B / Soul", "Rap", "Trap", "Drill", "Reggaeton", "Latin", "Afro", "Afrobeats", "Reggae / Dancehall"},
    "rock": {"Rock", "Indie / Alternative", "Alternative", "Punk", "Metal", "Folk / Ballade", "Folk", "Country", "Singer/Songwriter"},
    "electronic": {"Techno", "Trance", "Dubstep", "Drum & Bass", "Hardstyle", "Phonk", "Ambient", "Lo-Fi"},
}
_GENRE_FAMILY_LOOKUP = {
    label.casefold(): family for family, labels in GENRE_FAMILIES.items() for label in labels
}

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


def _onset_envelope(samples: "np.ndarray", sr: int = SAMPLE_RATE, hop: int = 512, n_fft: int = 2048, n_bands: int = 64) -> tuple["np.ndarray", float]:
    """Onset strength from a log-spaced filter bank (mel-like) and log spectral flux."""
    frames = np.lib.stride_tricks.sliding_window_view(samples, n_fft)[::hop]
    if len(frames) > 9000:
        frames = frames[:9000]
    window = np.hanning(n_fft).astype(np.float32)
    mag = np.abs(np.fft.rfft(frames * window, axis=1)).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    edges = np.geomspace(30.0, min(10000.0, sr / 2.0 - 100.0), n_bands + 2)
    bank = np.zeros((len(freqs), n_bands), dtype=np.float32)
    for b in range(n_bands):
        lo, mid, hi = edges[b], edges[b + 1], edges[b + 2]
        up = (freqs - lo) / max(mid - lo, 1e-6)
        down = (hi - freqs) / max(hi - mid, 1e-6)
        bank[:, b] = np.maximum(0.0, np.minimum(up, down))
    bands = mag @ bank
    logbands = np.log1p(50.0 * bands)
    diff = np.diff(logbands, axis=0)
    diff[diff < 0] = 0.0
    onset = diff.sum(axis=1).astype(np.float64)
    onset -= onset.mean()
    std = onset.std()
    if std > 0:
        onset /= std
    return onset, sr / hop


def detect_bpm(samples: "np.ndarray", sr: int = SAMPLE_RATE) -> tuple[float, float]:
    """Estimate tempo from the onset autocorrelation with a harmonic comb and a tempo prior."""
    if len(samples) < 2048 * 16:
        raise engine.EngineError("Der Titel ist zu kurz für eine Tempo-Analyse.")
    onset, fps = _onset_envelope(samples, sr)
    if not np.any(onset):
        raise engine.EngineError("Im Titel wurde kein Rhythmus gefunden.")
    size = 1 << int(np.ceil(np.log2(2 * len(onset))))
    spectrum = np.fft.rfft(onset, size)
    acf = np.fft.irfft(spectrum * np.conj(spectrum), size)[: len(onset)]
    if acf[0] <= 0:
        raise engine.EngineError("Im Titel wurde kein Rhythmus gefunden.")
    acf = acf / acf[0]

    # Score every tempo on a fine grid: the beat period and its 2x, 3x and 4x multiples
    # must all line up in the autocorrelation (this avoids the common 3:2 and 2:1 errors).
    bpms = np.arange(55.0, 205.0, 0.05)
    periods = 60.0 * fps / bpms
    lags = np.arange(len(acf), dtype=np.float64)
    score = np.zeros_like(bpms)
    for multiple, weight in ((1.0, 1.0), (2.0, 0.5), (3.0, 0.33), (4.0, 0.25)):
        score += weight * np.interp(multiple * periods, lags, acf, left=0.0, right=0.0)
    prior = np.exp(-0.5 * (np.log2(bpms / 120.0) / 0.9) ** 2)
    weighted = score * prior
    best = int(np.argmax(weighted))
    bpm = float(bpms[best])
    confidence = float(max(0.0, min(1.0, float(score[best]) * 1.5)))
    # Common DJ range: fold half/double tempo into 90-180 BPM.
    while bpm < 90.0:
        bpm *= 2.0
    while bpm > 180.0:
        bpm /= 2.0
    return round(bpm, 1), round(confidence, 2)


def detect_key(samples: "np.ndarray", sr: int = SAMPLE_RATE) -> dict[str, Any]:
    """Estimate the musical key from a chromagram and the Krumhansl-Kessler profiles."""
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

    def correlate(profile: list[float], shift: int) -> float:
        rotated = np.roll(np.asarray(profile, dtype=np.float64), shift)
        return float(np.corrcoef(chroma, rotated)[0, 1])

    candidates: list[tuple[float, int, str]] = []
    for tonic in range(12):
        candidates.append((correlate(MAJOR_PROFILES[0], tonic), tonic, "dur"))
        candidates.append((correlate(MINOR_PROFILES[0], tonic), tonic, "moll"))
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


def _norm_match(value: str) -> str:
    """Normalize a title or artist for a loose comparison."""
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)
    text = re.sub(
        r"\b(ft|feat|featuring|with|remaster(ed)?|official|video|lyrics?|audio|visualizer|music|version|edit|live|hd|hq|4k|explicit|clean)\b.*$",
        " ",
        text,
    )
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _itunes_genre(artist: str, track: str) -> str | None:
    """Look up the genre on iTunes. Returns a label, "" if nothing matched, None on network error."""
    term = f"{artist} {track}".strip()
    if len(term) < 2:
        return ""
    query = urllib.parse.urlencode({"term": term, "entity": "song", "limit": 8})
    try:
        request = urllib.request.Request(
            f"https://itunes.apple.com/search?{query}",
            headers={"User-Agent": "AURA/1.1"},
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.load(response)
    except Exception as exc:
        log.info("iTunes genre lookup failed for %s: %s", term, exc)
        return None
    want_title = _norm_match(track)
    want_artist = _norm_match(artist)
    if not want_title:
        return ""
    best_rank = 0
    best_genre: str | None = None
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        raw_genre = str(item.get("primaryGenreName") or "").strip()
        if not raw_genre:
            continue
        rt = _norm_match(str(item.get("trackName") or ""))
        ra = _norm_match(str(item.get("artistName") or ""))
        if not rt:
            continue
        if rt == want_title:
            title_score = 2
        elif rt.startswith(want_title) or want_title.startswith(rt):
            title_score = 1
        else:
            continue
        if want_artist and ra == want_artist:
            artist_score = 2
        elif want_artist and ra and (want_artist in ra or ra in want_artist):
            artist_score = 1
        else:
            artist_score = 0
        rank = title_score * 3 + artist_score
        if rank >= 4 and rank > best_rank:
            best_rank = rank
            best_genre = raw_genre
    if not best_genre:
        return ""
    return ITUNES_GENRE_MAP.get(best_genre.casefold(), best_genre)


def _genre_family(genre: str | None) -> str | None:
    if not genre:
        return None
    return _GENRE_FAMILY_LOOKUP.get(str(genre).strip().casefold())


def _refresh_genre(record: dict[str, Any]) -> bool:
    """Fill in the genre of an older cached record without a new audio analysis."""
    if record.get("genre_v") == GENRE_VERSION:
        return False
    artist = str(record.get("artist") or "")
    track = str(record.get("track") or record.get("title") or "")
    found = _itunes_genre(artist, track)
    if found is None:
        return False
    if found:
        record["genre"] = found
    record["genre_v"] = GENRE_VERSION
    _cache_put(str(record.get("id") or ""), record)
    return True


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
        **engine.ydl_base(),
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
    if cached and cached.get("analysis") and cached.get("v") == ANALYSIS_VERSION:
        if cached.get("genre_v") != GENRE_VERSION:
            try:
                _refresh_genre(cached)
            except Exception:
                log.exception("Genre refresh failed for %s", video_id)
        return cached

    info, path, workdir = _download_for_analysis(video_id)
    try:
        analysis = _analyze_file(path)
        artist, track = engine.split_artist_track(
            info.get("title") or "Unbekannter Titel",
            info.get("channel") or info.get("uploader") or "",
        )
        genre_lookup = _itunes_genre(artist, track or str(info.get("title") or ""))
        record = {
            "id": video_id,
            "title": str(info.get("title") or "Unbekannter Titel"),
            "artist": artist,
            "track": track,
            "channel": str(info.get("channel") or info.get("uploader") or ""),
            "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "duration": int(info["duration"]) if isinstance(info.get("duration"), (int, float)) else None,
            "views": int(info["view_count"]) if isinstance(info.get("view_count"), (int, float)) else None,
            "genre": genre_lookup or _estimate_genre(info),
            "genre_v": GENRE_VERSION if genre_lookup is not None else 0,
            "analysis": analysis,
            "v": ANALYSIS_VERSION,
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
    options = [(other_bpm, 1.0, None), (other_bpm * 2.0, 2.0, "halbes Tempo (doppelt zählen)"), (other_bpm / 2.0, 0.5, "doppeltes Tempo (halbe Zeit)")]
    best = min(options, key=lambda item: abs(item[0] - seed_bpm))
    diff = abs(best[0] - seed_bpm) / seed_bpm * 100.0
    # Half/double-time mixing only works when both tempi are really close.
    if best[1] != 1.0 and diff > 4.0:
        return 0, round(diff, 1), None
    if diff <= 1.0:
        score = 30
    elif diff <= 2.0:
        score = 26
    elif diff <= 4.0:
        score = 20
    elif diff <= 6.0:
        score = 12
    elif diff <= 8.0:
        score = 6
    else:
        score = 0
    return score, round(diff, 1), best[2]


def _mix_score(seed: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any] | None:
    seed_an = seed.get("analysis") or {}
    cand_an = candidate.get("analysis") or {}
    if not seed_an or not cand_an:
        return None
    harmonic_score, harmonic_note = _harmonic_match(seed_an["key"], cand_an["key"])
    tempo_score, diff, tempo_note = _tempo_match(seed_an["bpm"], cand_an["bpm"])
    # A DJ can beatmatch up to about 8 % tempo difference. Without a harmonic match,
    # the tempo must be almost identical, otherwise the mix sounds wrong.
    if diff > 8.0:
        return None
    if harmonic_score <= 0:
        if tempo_score <= 0 or diff > 2.0:
            return None
    reasons: list[str] = []
    if harmonic_note:
        reasons.append(harmonic_note)
    if tempo_note and tempo_score > 0:
        reasons.append(tempo_note[0].upper() + tempo_note[1:])
    elif tempo_score > 0:
        reasons.append(f"Tempo passt ({diff} % Unterschied)")
    else:
        reasons.append(f"Tempo nah dran ({diff} % Unterschied, per Pitch anpassen)")
    genre_score = 0
    if seed.get("genre") and candidate.get("genre") and seed["genre"] == candidate["genre"]:
        genre_score = 8
        reasons.append(f"Gleiches Genre ({seed['genre']})")
    elif (
        seed.get("genre")
        and candidate.get("genre")
        and _genre_family(seed["genre"])
        and _genre_family(seed["genre"]) == _genre_family(candidate["genre"])
    ):
        genre_score = 4
        reasons.append(f"Passendes Genre ({candidate['genre']})")
    total = harmonic_score + tempo_score + genre_score
    return {
        "score": int(total),
        "tempo_diff": diff,
        "reasons": reasons[:3],
    }


def _related_entries(video_id: str, limit: int = 25) -> list[dict[str, Any]]:
    """Fetch YouTube's auto-generated mix ("similar songs") for a video.

    No cookies here on purpose: when signed in, YouTube returns a different,
    personalised mix with far fewer fitting songs.
    """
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


PLAYLIST_MAX = 25
PLAYLIST_DEFAULT = 10


def _public_track(record: dict[str, Any], mix: dict[str, Any] | None = None) -> dict[str, Any]:
    """Strip the raw analysis into the compact shape the frontend uses."""
    item = {key: value for key, value in record.items() if key != "analysis"}
    an = record.get("analysis") or {}
    item["bpm"] = an.get("bpm")
    item["key"] = an.get("key")
    item["mix"] = mix
    return item


def _pick_mix_candidates(entries: list[dict[str, Any]], seed_id: str, limit: int = 16) -> list[dict[str, Any]]:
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


def _fallback_entries(seed: dict[str, Any], limit: int = 25) -> list[dict[str, Any]]:
    """Extra candidates when YouTube's mix list has too few fitting songs.

    Fast songs (around drum & bass tempo) often get a mix list with mainly
    slower tracks. In that case, search for songs in that tempo range directly.
    """
    bpm = (seed.get("analysis") or {}).get("bpm")
    if not isinstance(bpm, (int, float)) or not 160 <= float(bpm) <= 190:
        return []
    entries: list[dict[str, Any]] = []
    for query in ("dnb song", "drum and bass song", "ukf drum and bass"):
        try:
            entries.extend(engine._search_flat(query, limit))
        except Exception as exc:
            log.warning("Tempo fallback search %r failed: %s", query, exc)
    return entries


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
    # Analyse the seed in the background while the mix list is fetched and the
    # candidates are analysed: the candidates do not depend on the seed, only the
    # scoring does. This saves the full wait for the seed.
    seed_future = _PREFETCH_POOL.submit(analyze_video, video_id)
    entries = _related_entries(video_id)
    candidates = _pick_mix_candidates(entries, video_id)
    if not candidates:
        seed = seed_future.result()
        if not seed.get("analysis"):
            raise engine.EngineError("Dein Song konnte nicht analysiert werden.")
        return {"seed": seed, "results": [], "message": "Keine ähnlichen Songs gefunden."}
    emit("Suche ähnliche Songs …", 15)

    analysed: list[dict[str, Any]] = []

    def analyze_group(group: list[dict[str, Any]], stage: str, start: float, end: float) -> None:
        total = len(group)
        done = 0
        emit(f"{stage} … 0/{total}", start)
        pool = ThreadPoolExecutor(max_workers=ANALYSIS_WORKERS, thread_name_prefix="aura-mix")
        try:
            futures = {pool.submit(analyze_video, str(entry["id"])): entry for entry in group}
            for future in as_completed(futures):
                entry = futures[future]
                done += 1
                try:
                    analysed.append(future.result())
                except Exception as exc:
                    log.info("Mix candidate %s failed: %s", entry.get("id"), exc)
                emit(f"{stage} … {done}/{total}", start + (done / total) * (end - start))
                if seed_future.done() and seed_future.exception() is not None:
                    # The seed itself failed (e.g. blocked or unavailable): stop early.
                    raise seed_future.exception()
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def build_results() -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for record in analysed:
            mix = _mix_score(seed, record)
            if not mix:
                continue
            item = {**record, "mix": mix}
            item.pop("analysis", None)
            item["bpm"] = record["analysis"]["bpm"]
            item["key"] = record["analysis"]["key"]
            found.append(item)
        found.sort(key=lambda item: (item["mix"]["score"], -item["mix"]["tempo_diff"]), reverse=True)
        return found

    seen_ids: set[str] = {video_id}
    for entry in candidates:
        seen_ids.add(str(entry.get("id")))
    analyze_group(candidates, "Analysiere Kandidaten", 20, 78)
    seed = seed_future.result()
    if not seed.get("analysis"):
        raise engine.EngineError("Dein Song konnte nicht analysiert werden.")
    results = build_results()

    if len(results) < 4:
        # YouTube's mix list has too few fitting songs for some seeds.
        extra = [
            entry for entry in _pick_mix_candidates(_fallback_entries(seed), video_id, limit=25)
            if str(entry.get("id")) not in seen_ids
        ]
        if extra:
            for entry in extra:
                seen_ids.add(str(entry.get("id")))
            emit("Suche weitere Songs im passenden Tempo …", 78)
            analyze_group(extra, "Analysiere weitere Kandidaten", 78, 99)
            results = build_results()

    emit("Fertig", 100)
    return {"seed": seed, "results": results[:6], "checked": len(seen_ids) - 1}


# ---------------------------------------------------------------------------
# Playlist: a chain of tracks where every step mixes well with the one before
# ---------------------------------------------------------------------------

def _best_next(
    last: dict[str, Any],
    pool: list[dict[str, Any]],
    anchor_family: str | None = None,
    strict_genre: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    best: tuple[dict[str, Any], dict[str, Any]] | None = None
    best_key: tuple[int, float] | None = None
    for record in pool:
        family = _genre_family(record.get("genre"))
        if strict_genre and anchor_family and family and family != anchor_family:
            continue
        mix = _mix_score(last, record)
        if not mix:
            continue
        score = mix["score"]
        if anchor_family and family:
            score += 30 if family == anchor_family else -15
        key = (score, -mix["tempo_diff"])
        if best_key is None or key > best_key:
            best_key = key
            best = (record, mix)
    return best


def build_playlist(
    video_id: str,
    count: int = PLAYLIST_DEFAULT,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Build an ordered playlist where every song mixes with the previous one.

    Starts from the given song and greedily picks the best fitting next song.
    New candidates come from YouTube's auto-mix of the songs in the playlist.
    """
    def emit(stage: str, progress: float) -> None:
        if progress_cb:
            try:
                progress_cb({"stage": stage, "progress": progress})
            except Exception:
                log.exception("Playlist progress callback failed")

    video_id = str(video_id or "")
    if not engine.VIDEO_ID_RE.match(video_id):
        raise engine.EngineError("Ungültiger Treffer.")
    try:
        count = int(count)
    except (TypeError, ValueError):
        count = PLAYLIST_DEFAULT
    count = max(2, min(PLAYLIST_MAX, count))

    emit("Analysiere deinen Song (BPM und Tonart) …", 4)
    # Fetch YouTube's mix lists in the background so they overlap with the audio
    # analysis instead of adding their wait time to every step.
    related_futures: dict[str, Future[list[dict[str, Any]]]] = {}

    def start_related(expand_id: str) -> None:
        if expand_id not in related_futures:
            related_futures[expand_id] = _PREFETCH_POOL.submit(_related_entries, expand_id, 25)

    def get_related(expand_id: str) -> list[dict[str, Any]]:
        start_related(expand_id)
        try:
            return related_futures[expand_id].result()
        except Exception as exc:
            log.warning("Mix playlist failed for %s: %s", expand_id, exc)
            return []

    start_related(video_id)
    seed = analyze_video(video_id)
    if not seed.get("analysis"):
        raise engine.EngineError("Dein Song konnte nicht analysiert werden.")

    items: list[dict[str, Any]] = [_public_track(seed)]
    records: list[dict[str, Any]] = [seed]
    anchor_family = _genre_family(seed.get("genre"))
    pool: list[dict[str, Any]] = []
    seen: set[str] = {video_id}
    queue: list[str] = [video_id]
    expanded: set[str] = set()
    checked = 0
    stalls = 0

    def expand(
        entries: list[dict[str, Any]],
        exclude_id: str,
        budget: int = 12,
        pick_limit: int = 16,
    ) -> list[dict[str, Any]]:
        fresh: list[str] = []
        for entry in _pick_mix_candidates(entries, exclude_id, limit=pick_limit):
            cand_id = str(entry.get("id") or "")
            if cand_id in seen:
                continue
            seen.add(cand_id)
            fresh.append(cand_id)
            if len(fresh) >= budget:
                break
        if not fresh:
            return []
        found: list[dict[str, Any]] = []
        base = 8 + ((len(items) - 1) / max(1, count - 1)) * 84
        span = max(2.0, (84 / max(1, count - 1)) * 0.9)
        processed = 0
        with ThreadPoolExecutor(max_workers=ANALYSIS_WORKERS, thread_name_prefix="aura-playlist") as worker_pool:
            futures = {worker_pool.submit(analyze_video, cand_id): cand_id for cand_id in fresh}
            for future in as_completed(futures):
                processed += 1
                try:
                    found.append(future.result())
                except Exception as exc:
                    log.info("Playlist candidate %s failed: %s", futures[future], exc)
                emit(
                    f"Analysiere Anschluss-Songs für Lied {len(items)} … {processed}/{len(fresh)}",
                    round(min(98.0, base + span * (processed / len(fresh)))),
                )
        return found

    fallback_done = False
    while len(items) < count:
        last = records[-1]
        # Prefer songs in the same genre family as the start song. Only if no such
        # song fits, take a different genre instead of stopping early.
        pick = _best_next(last, pool, anchor_family, strict_genre=True)
        if pick is None:
            if queue:
                expand_id = queue.pop(0)
                if expand_id in expanded:
                    continue
                expanded.add(expand_id)
                emit(f"Analysiere Anschluss-Songs für Lied {len(items)} …", round(8 + ((len(items) - 1) / max(1, count - 1)) * 84))
                new_records = expand(get_related(expand_id), expand_id)
                checked += len(new_records)
                for record in new_records:
                    pool.append(record)
                stalls += 1
                if stalls > 50:
                    break
                continue
            if not fallback_done:
                # YouTube's mix list has too few fitting songs for some seeds
                # (e.g. fast drum & bass tracks). Search by tempo instead.
                fallback_done = True
                emit("Suche weitere Songs im passenden Tempo …", round(8 + ((len(items) - 1) / max(1, count - 1)) * 84))
                new_records = expand(_fallback_entries(seed), video_id, budget=25, pick_limit=25)
                checked += len(new_records)
                for record in new_records:
                    pool.append(record)
                continue
            pick = _best_next(last, pool, anchor_family, strict_genre=False)
            if pick is None:
                break
        stalls = 0
        record, mix = pick
        pool.remove(record)
        records.append(record)
        items.append(_public_track(record, mix))
        if record["id"] not in expanded:
            # Expand the latest song first so the chain can keep moving.
            queue.insert(0, record["id"])
        # Prefetch the mix lists that the next steps will need.
        for queued_id in queue[:3]:
            start_related(queued_id)
        emit(f"Playlist: {len(items)}/{count} Lieder", round(8 + ((len(items) - 1) / max(1, count - 1)) * 84))

    emit("Fertig", 100)
    result: dict[str, Any] = {"seed": seed, "items": items, "checked": checked}
    if len(items) < count:
        result["message"] = (
            f"Es gibt nur {len(items)} Lieder, die sich sauber aneinanderreihen lassen. "
            "Wähle eine kleinere Anzahl oder einen anderen Start-Song."
        )
    return result
