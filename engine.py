"""Search, ranking and audio processing for AURA.

The engine uses yt-dlp to search YouTube and to fetch the best audio stream.
FFmpeg (shipped by imageio-ffmpeg) converts the stream to the requested format.
"""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import yt_dlp

try:
    import imageio_ffmpeg

    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:  # pragma: no cover - only used when imageio-ffmpeg is missing
    FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

log = logging.getLogger("aura.engine")

BASE_DIR = Path(__file__).resolve().parent
DOWNLOAD_DIR = BASE_DIR / "downloads"
WORK_DIR = Path(tempfile.gettempdir()) / "aura_audio_work"
DOWNLOAD_DIR.mkdir(exist_ok=True)
WORK_DIR.mkdir(exist_ok=True)

def _find_js_runtimes() -> dict[str, dict[str, str]]:
    """Find a JavaScript runtime for yt-dlp's YouTube challenge solver."""
    found: dict[str, dict[str, str]] = {}
    for name, env_name in (("bun", "FREEBUFF_BUN"), ("deno", "DENO_PATH"), ("node", "NODE_PATH")):
        candidate = os.environ.get(env_name) or shutil.which(name)
        if candidate and Path(candidate).exists():
            found[name] = {"path": candidate}
    return found


JS_RUNTIMES = _find_js_runtimes()


def _firefox_profiles() -> list[Path]:
    """List Firefox profiles with the active install profile first."""
    root = Path(os.environ.get("APPDATA", "")) / "Mozilla/Firefox"
    ordered: list[Path] = []
    for ini_name in ("installs.ini", "profiles.ini"):
        try:
            text = (root / ini_name).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for value in re.findall(r"^\s*(?:Default|Path)\s*=\s*(Profiles/[^\r\n]+?)\s*$", text, re.MULTILINE):
            path = root / value
            if path not in ordered:
                ordered.append(path)
    profiles_dir = root / "Profiles"
    if profiles_dir.is_dir():
        try:
            found = sorted(profiles_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            found = []
        for path in found:
            if path.is_dir() and path not in ordered:
                ordered.append(path)
    return ordered


def _has_youtube_cookies(db: Path) -> bool:
    """Check a Firefox cookie database for youtube.com entries."""
    try:
        uri = f"file:{db.as_posix()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as con:
            row = con.execute("SELECT 1 FROM moz_cookies WHERE host LIKE '%youtube.com' LIMIT 1").fetchone()
        return row is not None
    except Exception:
        return False


def _chromium_cookie_dbs() -> list[Path]:
    """Find cookie databases of Chrome, Edge, Brave, Vivaldi and Opera."""
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    appdata = Path(os.environ.get("APPDATA", ""))
    bases = [
        local / "Google/Chrome/User Data",
        local / "Microsoft/Edge/User Data",
        local / "BraveSoftware/Brave-Browser/User Data",
        local / "Vivaldi/User Data",
        appdata / "Opera Software/Opera Stable",
    ]
    found: list[Path] = []
    for base in bases:
        for pattern in ("*/Network/Cookies", "*/Cookies", "Network/Cookies", "Cookies"):
            for path in base.glob(pattern):
                if path.is_file() and path not in found:
                    found.append(path)
    return found


def _find_cookies() -> dict[str, Any]:
    """Find YouTube cookies that yt-dlp can read.

    Order: a cookies.txt file, the browser set in AURA_COOKIES_FROM_BROWSER,
    then Firefox if its profile contains youtube.com cookies. Chromium browsers
    are skipped: Chrome, Edge and others lock their cookie database while running
    and encrypt it with a key that yt-dlp cannot read on current Windows versions.
    """
    env_file = os.environ.get("AURA_COOKIES", "").strip()
    files = ([env_file] if env_file else []) + [str(BASE_DIR / "cookies.txt")]
    for candidate in files:
        path = Path(candidate)
        if path.is_file():
            return {"cookiefile": str(path), "label": "cookies.txt"}

    env_browser = os.environ.get("AURA_COOKIES_FROM_BROWSER", "").strip().lower()
    if env_browser:
        parts = tuple(part.strip() for part in env_browser.split(":") if part.strip())
        if parts:
            return {"cookiesfrombrowser": parts, "label": parts[0].capitalize()}

    for profile in _firefox_profiles():
        db = profile / "cookies.sqlite"
        if db.is_file() and _has_youtube_cookies(db):
            return {"cookiesfrombrowser": ("firefox",), "label": "Firefox"}
    return {}


COOKIES = _find_cookies()

YDL_BASE: dict[str, Any] = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "socket_timeout": 20,
    "retries": 2,
    "extractor_retries": 2,
    # YouTube asks for a JS challenge script; yt-dlp fetches and caches it.
    "remote_components": ["ejs:github"],
}
if JS_RUNTIMES:
    YDL_BASE["js_runtimes"] = JS_RUNTIMES


def _writable_cookie_file(path: Path) -> str:
    """Return a cookie file yt-dlp can update.

    yt-dlp writes refreshed cookies back to the file. A read-only cookies.txt
    (for example a read-only Docker mount) would fail with a permission error,
    so AURA uses a writable copy in the work folder in that case.
    """
    if not path.is_file() or os.access(path, os.W_OK):
        return str(path)
    target = WORK_DIR / "cookies.txt"
    try:
        if not target.is_file() or target.read_bytes() != path.read_bytes():
            target.write_bytes(path.read_bytes())
        os.chmod(target, 0o600)
        return str(target)
    except OSError:
        return str(path)


def _cookie_opts() -> dict[str, Any]:
    """Return the current cookie options for yt-dlp and refresh COOKIES."""
    global COOKIES
    cookies = _find_cookies()
    COOKIES = cookies
    if "cookiefile" in cookies:
        return {"cookiefile": _writable_cookie_file(Path(cookies["cookiefile"]))}
    if "cookiesfrombrowser" in cookies:
        return {"cookiesfrombrowser": cookies["cookiesfrombrowser"]}
    return {}


def ydl_base() -> dict[str, Any]:
    """Base yt-dlp options including the current cookie source."""
    return {**YDL_BASE, **_cookie_opts()}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

FORMATS: dict[str, dict[str, Any]] = {
    "mp3": {"label": "MP3", "ext": "mp3", "mime": "audio/mpeg", "lossy": True, "qualities": [320, 256, 192, 128]},
    "wav": {"label": "WAV", "ext": "wav", "mime": "audio/wav", "lossy": False, "qualities": []},
    "flac": {"label": "FLAC", "ext": "flac", "mime": "audio/flac", "lossy": False, "qualities": []},
    "m4a": {"label": "M4A", "ext": "m4a", "mime": "audio/mp4", "lossy": True, "qualities": [256, 192, 128]},
    "original": {"label": "Original", "ext": None, "mime": "audio/ogg", "lossy": False, "qualities": []},
}


class EngineError(Exception):
    """An error with a message that is safe to show to the user."""


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

STOPWORDS = {
    "the", "a", "an", "and", "of", "in", "on", "for", "to", "me", "my", "you", "your",
    "ich", "du", "der", "die", "das", "ein", "eine", "einen", "und", "von", "mit",
    "feat", "ft", "featuring", "official", "video", "audio", "lyrics", "lyric", "hd",
    "hq", "4k", "offiziell", "offizielle", "lied", "song", "musik", "music",
}

NOISE_BRACKET_RE = re.compile(
    r"\s*[\(\[\{【][^\)\]\}】]{0,100}?"
    r"(?:official|video|audio|lyrics?|visuali[sz]er|hd|hq|4k|remaster|music\s+video|"
    r"explicit|clean|clip|mono|stereo|color\s+coded|colour\s+coded|letra|traduc|"
    r"paroles|tekst|animated|m/v|mv|video\s+oficial|vídeo\s+oficial|clip\s+oficial)"
    r"[^\)\]\}】]{0,80}?[\)\]\}】]",
    re.IGNORECASE,
)

TRAILING_NOISE_RE = re.compile(
    r"(?<![-–—])\s+(?:the\s+)?(?:official\s+)?(?:music\s+)?"
    r"(?:video|audio|lyric\s+video|visuali[sz]er)\s*$",
    re.IGNORECASE,
)

ANY_NOISE_RE = re.compile(
    r"official|video|audio|lyrics?|visuali[sz]er|remaster|music\s+video",
    re.IGNORECASE,
)

PENALTIES: list[tuple[str, float]] = [
    ("karaoke", 40), ("instrumental", 20), ("cover", 22), ("remix", 18), ("live", 14),
    ("reaction", 35), ("tutorial", 35), ("sped up", 28), ("speed up", 28),
    ("nightcore", 28), ("slowed", 20), ("reverb", 16), ("8d", 26),
    ("bass boosted", 22), ("mashup", 22), ("megamix", 26), ("medley", 18),
    ("1 hour", 45), ("one hour", 45), ("loop", 18), ("full album", 30),
    ("extended", 10), ("acoustic", 9), ("piano", 16), ("guitar", 16),
    ("tribute", 16), ("ai cover", 45), ("ai generated", 40), ("ai version", 35),
    ("behind the scenes", 25), ("making of", 25), ("interview", 30), ("podcast", 30),
    ("teaser", 20), ("trailer", 20), ("concert", 12), ("festival", 12),
    ("unplugged", 8), ("demo", 10), ("stems", 20), ("isolated", 14),
    ("ringtone", 25), ("8 bit", 25), ("minecraft", 15), ("fortnite", 15), ("roblox", 20),
]

INTENTS = [
    "remix", "live", "cover", "acoustic", "instrumental", "karaoke", "sped up",
    "slowed", "nightcore", "8d", "extended", "piano", "guitar", "unplugged",
    "reverb", "bass boosted", "mashup",
]

_PENALTY_PATTERNS = [
    (term, penalty, re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"))
    for term, penalty in PENALTIES
]
_INTENT_PATTERNS = [
    (term, re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"))
    for term in INTENTS
]


def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("ß", "ss").replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def significant_tokens(value: Any) -> list[str]:
    tokens = normalize_text(value).split()
    useful = [token for token in tokens if token not in STOPWORDS]
    return useful or tokens


def channel_artist(channel: Any) -> str:
    text = str(channel or "").strip()
    if text.lower().endswith("- topic"):
        text = text[:-7].strip()
    return text


def strip_release_noise(title: Any) -> str:
    text = str(title or "").strip()
    cleaned = NOISE_BRACKET_RE.sub("", text)
    # Remove only bracketed noise. If nothing is left, keep the original title.
    if not cleaned.strip():
        return text

    # "Song | Label" -> "Song" when the extra part is only a label / noise.
    if "|" in cleaned:
        parts = [part.strip() for part in cleaned.split("|") if part.strip()]
        keep = [part for part in parts if not ANY_NOISE_RE.search(part)]
        if keep:
            cleaned = keep[0]
        elif parts:
            cleaned = parts[0]

    cleaned = re.sub(
        r"\s*[-–—]\s*(?:the\s+)?official\s+(?:music\s+)?"
        r"(?:video|audio|lyric\s+video|visuali[sz]er)\s*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = TRAILING_NOISE_RE.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -–—|")
    return cleaned if cleaned else text


def split_artist_track(title: Any, channel: Any = "") -> tuple[str, str]:
    raw_title = str(title or "").strip()
    track = strip_release_noise(raw_title)
    artist = ""

    match = re.match(r"^(.{1,80}?)\s+[-–—]\s+(.+)$", track)
    if match:
        artist = match.group(1).strip()
        track = match.group(2).strip()

    if not artist:
        artist = channel_artist(channel)

    track = re.sub(r"\s{2,}", " ", track).strip(" -–—|") or raw_title or "Unbekannter Titel"
    artist = re.sub(r"\s{2,}", " ", artist).strip() or "Unbekannter Künstler"
    return artist, track


def safe_filename(name: str, max_length: int = 150) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "Musik"
    if len(name) > max_length:
        name = name[:max_length].rstrip(" .")
    if re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", name, re.IGNORECASE):
        name = "_" + name
    return name


def _token_coverage(query_tokens: list[str], target_norm: str) -> float:
    target_tokens = target_norm.split()
    if not query_tokens or not target_tokens:
        return 0.0
    target_set = set(target_tokens)
    total = 0.0
    matched = 0.0
    for q_token in query_tokens:
        weight = max(1.0, len(q_token) ** 0.75)
        total += weight
        similarity = 0.0
        if q_token in target_set:
            similarity = 1.0
        else:
            for t_token in target_tokens:
                if len(q_token) < 4 or len(t_token) < 4:
                    continue
                if t_token.startswith(q_token) or q_token.startswith(t_token):
                    similarity = max(similarity, 0.88)
                else:
                    ratio = SequenceMatcher(None, q_token, t_token).ratio()
                    if ratio >= 0.84:
                        similarity = max(similarity, 0.70 + (ratio - 0.84) * 1.1)
        matched += weight * min(similarity, 1.0)
    return matched / total if total else 0.0


def _codec_label(acodec: str | None) -> str | None:
    if not acodec:
        return None
    codec = acodec.lower()
    if "opus" in codec:
        return "Opus"
    if "mp4a" in codec or "aac" in codec:
        return "AAC"
    if "vorbis" in codec:
        return "Vorbis"
    if "mp3" in codec:
        return "MP3"
    if "flac" in codec:
        return "FLAC"
    return acodec


def pick_best_audio(info: dict[str, Any]) -> dict[str, Any] | None:
    """Return the audio-only format with the highest bitrate."""
    best: dict[str, Any] | None = None
    best_key: tuple[float, int, float] | None = None
    for fmt in info.get("formats") or []:
        acodec = fmt.get("acodec")
        if not acodec or acodec == "none":
            continue
        vcodec = fmt.get("vcodec")
        if vcodec and vcodec != "none":
            continue
        protocol = str(fmt.get("protocol") or "")
        if "m3u8" in protocol:
            continue
        abr = fmt.get("abr")
        if not isinstance(abr, (int, float)) or abr <= 0:
            continue
        codec = _codec_label(acodec) or acodec
        key = (round(float(abr), 2), 1 if codec == "Opus" else 0, float(fmt.get("filesize") or fmt.get("filesize_approx") or 0))
        if best_key is None or key > best_key:
            best_key = key
            best = {
                "format_id": fmt.get("format_id"),
                "codec": codec,
                "kbps": int(round(float(abr))),
                "ext": fmt.get("ext"),
                "acodec": acodec,
            }
    return best


def _quality_summary(quality: dict[str, Any] | None) -> dict[str, Any] | None:
    if not quality:
        return None
    return {
        "codec": quality.get("codec"),
        "kbps": quality.get("kbps"),
        "ext": quality.get("ext"),
        "label": f"{quality.get('codec') or 'Audio'} · {quality.get('kbps')} kbps",
    }


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------

def _score_candidate(query: str, entry: dict[str, Any], quality: dict[str, Any] | None = None) -> tuple[float, dict[str, Any]]:
    q_norm = normalize_text(query)
    q_tokens = significant_tokens(query)
    title = str(entry.get("title") or "")
    channel = str(entry.get("channel") or entry.get("uploader") or "")
    title_low = title.lower()
    channel_low = channel.lower()

    clean_title = strip_release_noise(title)
    clean_norm = normalize_text(clean_title)
    title_norm = normalize_text(title)

    coverage = max(
        _token_coverage(q_tokens, clean_norm),
        _token_coverage(q_tokens, title_norm) * 0.96,
    )

    is_topic = channel_low.endswith("- topic") or channel_low.endswith(" - topic")
    channel_name = channel_artist(channel) if is_topic else channel
    artist_cover = _token_coverage(q_tokens, normalize_text(channel_name))
    if " - " in title:
        title_artist = title.split(" - ", 1)[0]
        artist_cover = max(artist_cover, _token_coverage(q_tokens, normalize_text(title_artist)))

    ratio = SequenceMatcher(None, q_norm, clean_norm).ratio() if q_norm and clean_norm else 0.0
    score = 58.0 * coverage + 17.0 * ratio + 7.0 * artist_cover
    if coverage < 0.45:
        score -= (0.45 - coverage) * 70.0
    if q_norm and clean_norm and f" {q_norm} " in f" {clean_norm} ":
        score += 4.0

    verified = bool(entry.get("channel_is_verified"))
    official_audio = bool(re.search(r"official\s+(?:music\s+)?audio", title_low))
    official_video = bool(
        re.search(r"official\s+(?:(?:hd|4k|music)\s+)?video", title_low)
        or "official music video" in title_low
    )

    if is_topic:
        score += 6.0
    if official_audio:
        score += 6.0 if verified else 4.0
    elif official_video:
        score += 3.0 if verified else 1.5
    elif "official" in title_low:
        score += 1.0
    if verified:
        score += 3.0
    if artist_cover >= 0.99 and verified:
        score += 3.0
    if "lyric" in title_low:
        score += -0.5 if verified else -2.0
    if "visualizer" in title_low or "visualiser" in title_low:
        score += 2.0
    if "audio" in title_low and not official_audio:
        score += 1.5

    views = entry.get("view_count")
    if isinstance(views, (int, float)) and views > 0:
        score += max(0.0, min(6.0, math.log10(float(views)) - 3.0))

    duration = entry.get("duration")
    if duration is None:
        score -= 1.0
    elif duration < 35:
        score -= 38.0
    elif duration < 60:
        score -= 16.0
    elif duration < 75:
        score -= 2.0
    elif duration > 1800:
        score -= 28.0
    elif duration > 900:
        score -= 15.0

    q_token_set = set(q_tokens)
    for term, penalty, pattern in _PENALTY_PATTERNS:
        term_tokens = term.split()
        if all(token in q_token_set for token in term_tokens):
            continue
        if pattern.search(title_low):
            score -= penalty

    for term, pattern in _INTENT_PATTERNS:
        term_tokens = term.split()
        if all(token in q_token_set for token in term_tokens) and pattern.search(title_low):
            score += 8.0

    if quality and quality.get("kbps"):
        score += max(-2.0, min(2.0, (float(quality["kbps"]) - 128.0) / 32.0))

    score = max(0.0, min(100.0, score))
    return score, {
        "coverage": coverage,
        "verified": verified,
        "is_topic": is_topic,
        "official_audio": official_audio,
        "official_video": official_video,
        "artist_cover": artist_cover,
        "ratio": ratio,
    }


def _match_label(score: float) -> str:
    if score >= 82:
        return "Perfekter Treffer"
    if score >= 74:
        return "Sehr guter Treffer"
    if score >= 64:
        return "Guter Treffer"
    return "Alternative"


def _build_badges(signals: dict[str, Any], quality: dict[str, Any] | None, direct: bool = False) -> list[str]:
    badges: list[str] = []
    if direct:
        badges.append("Direkter Link")
    if signals.get("is_topic"):
        badges.append("Offizieller Artist-Kanal")
    elif signals.get("official_audio"):
        badges.append("Offizielle Audioquelle")
    elif signals.get("official_video"):
        badges.append("Offizielles Video")
    elif signals.get("verified"):
        badges.append("Verifizierter Kanal")
    if signals.get("coverage", 0) >= 0.95:
        badges.append("Titel exakt")
    elif signals.get("coverage", 0) >= 0.8:
        badges.append("Titel sehr nah")
    if signals.get("artist_cover", 0) >= 0.99 and not signals.get("is_topic"):
        badges.append("Künstler passt")
    if quality and quality.get("kbps"):
        badges.append(f"{quality.get('codec')} · {quality.get('kbps')} kbps")
    return badges[:4]


def _make_candidate(entry: dict[str, Any], query: str, quality: dict[str, Any] | None = None, direct: bool = False) -> dict[str, Any]:
    video_id = str(entry.get("id") or "")
    title = str(entry.get("title") or "Unbekannter Titel")
    channel = str(entry.get("channel") or entry.get("uploader") or "Unbekannter Kanal")
    artist, track = split_artist_track(title, channel)

    if direct:
        score = 100.0
        signals = {
            "coverage": 1.0, "verified": bool(entry.get("channel_is_verified")),
            "is_topic": channel.lower().endswith("- topic") or channel.lower().endswith(" - topic"),
            "official_audio": False, "official_video": False, "artist_cover": 1.0, "ratio": 1.0,
        }
    else:
        score, signals = _score_candidate(query, entry, quality)

    views = entry.get("view_count")
    duration = entry.get("duration")
    quality_summary = _quality_summary(quality)
    return {
        "id": video_id,
        "title": title,
        "artist": artist,
        "track": track,
        "channel": channel,
        "verified": bool(entry.get("channel_is_verified")),
        "duration": int(duration) if isinstance(duration, (int, float)) else None,
        "views": int(views) if isinstance(views, (int, float)) else None,
        "thumbnail": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "match": int(round(score)),
        "match_label": "Direkter Link" if direct else _match_label(score),
        "badges": _build_badges(signals, quality, direct=direct),
        "audio": quality_summary,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "direct": direct,
    }


# ---------------------------------------------------------------------------
# yt-dlp helpers
# ---------------------------------------------------------------------------

def youtube_id_from_input(text: str) -> str | None:
    value = str(text or "").strip()
    if not re.match(r"^https?://", value, re.IGNORECASE):
        return None
    try:
        parsed = urlparse(value)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    candidate = None
    if host == "youtu.be":
        candidate = parsed.path.strip("/").split("/")[0]
    elif host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        if parsed.path.startswith("/watch"):
            candidate = (parse_qs(parsed.query).get("v") or [None])[0]
        elif parsed.path.startswith(("/shorts/", "/live/", "/embed/", "/v/")):
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) >= 2:
                candidate = parts[1]
    if candidate and VIDEO_ID_RE.match(candidate):
        return candidate
    return None


def _cookie_error_message() -> str:
    if COOKIES.get("cookiefile"):
        return "YouTube blockiert die Anfrage. Die cookies.txt ist wahrscheinlich abgelaufen. Exportiere die Cookies neu und versuche es dann noch einmal."
    if COOKIES.get("cookiesfrombrowser"):
        label = str(COOKIES.get("label") or "Browser")
        return f"YouTube blockiert die Anfrage. Öffne youtube.com in {label}, melde dich an und versuche es dann noch einmal."
    if _chromium_cookie_dbs():
        return "YouTube blockiert die Anfrage. Öffne youtube.com in Firefox, melde dich dort an und versuche es dann noch einmal. Die Cookies von Chrome oder Edge kann AURA nicht lesen."
    return "YouTube blockiert die Anfrage. Öffne youtube.com in Firefox, melde dich an und versuche es dann noch einmal."


def friendly_error(exc: Any) -> str:
    message = str(exc or "")
    low = message.lower()
    if "could not copy" in low and "cookie" in low:
        return "AURA kann die Cookies des Browsers nicht lesen, weil der Browser die Datei sperrt. Schließe den Browser vollständig und versuche es erneut."
    if "failed to decrypt" in low or "dpapi" in low:
        return "AURA kann die Cookies des Browsers nicht entschlüsseln. Melde dich in Firefox bei YouTube an oder nutze eine cookies.txt."
    if "sign in to confirm" in low or "not a bot" in low or ("cookies" in low and "youtube" in low):
        return _cookie_error_message()
    if "age" in low and ("restrict" in low or "confirm" in low or "sign in" in low):
        return "Dieses Video ist altersbeschränkt und ohne Anmeldung nicht verfügbar."
    if "private video" in low:
        return "Dieses Video ist privat und nicht verfügbar."
    if any(key in low for key in ("video unavailable", "video is unavailable", "not available", "has been removed", "account associated", "terminated")):
        return "Dieses Video ist nicht verfügbar. Bitte wähle einen anderen Treffer."
    if "copyright" in low or "blocked it" in low or "not available in your country" in low:
        return "Dieses Video ist in deiner Region gesperrt."
    if "unable to download video data" in low or "http error 403" in low or "forbidden" in low:
        return "YouTube hat den Download gerade blockiert. Bitte versuche es noch einmal."
    if any(key in low for key in ("timed out", "timeout", "getaddrinfo", "name resolution", "connection", "network", "temporary failure")):
        return "Die Verbindung zu YouTube ist fehlgeschlagen. Prüfe deine Internetverbindung."
    if "requested format is not available" in low:
        return "Das Audioformat ist nicht verfügbar. Bitte wähle einen anderen Treffer."
    if "unsupported url" in low:
        return "Dieser Link wird nicht unterstützt."
    if "no video formats found" in low or "unable to extract" in low:
        return "Die Audioquelle konnte nicht gelesen werden. Bitte versuche es mit einem anderen Treffer."
    return "Etwas ist schiefgelaufen. Bitte versuche es noch einmal."


_INFO_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_INFO_LOCK = threading.Lock()
_INFO_TTL = 900.0


def _extract_watch_info(video_id: str) -> dict[str, Any]:
    url = f"https://www.youtube.com/watch?v={video_id}"
    with yt_dlp.YoutubeDL({**ydl_base(), "skip_download": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    if not isinstance(info, dict):
        raise EngineError("Die Videoinformationen konnten nicht gelesen werden.")
    return info


def _summarize_info(info: dict[str, Any]) -> dict[str, Any]:
    quality = pick_best_audio(info)
    return {
        "quality": quality,
        "duration": info.get("duration"),
        "views": info.get("view_count"),
        "channel": info.get("channel") or info.get("uploader"),
        "verified": bool(info.get("channel_is_verified")),
        "thumbnail": info.get("thumbnail"),
    }


def _cached_summary(video_id: str) -> dict[str, Any] | None:
    now = time.time()
    with _INFO_LOCK:
        item = _INFO_CACHE.get(video_id)
        if item and now - item[0] < _INFO_TTL:
            return {**item[1], "quality": dict(item[1]["quality"]) if item[1].get("quality") else None}
        if item:
            _INFO_CACHE.pop(video_id, None)
    return None


def _store_summary(video_id: str, summary: dict[str, Any]) -> None:
    with _INFO_LOCK:
        _INFO_CACHE[video_id] = (
            time.time(),
            {**summary, "quality": dict(summary["quality"]) if summary.get("quality") else None},
        )


_STREAM_CACHE: dict[str, tuple[float, str, dict[str, str], str]] = {}
_STREAM_LOCK = threading.Lock()
_STREAM_TTL = 600.0


def get_stream_target(video_id: str, refresh: bool = False) -> dict[str, Any]:
    """Return a temporary direct audio URL for the preview player."""
    if not VIDEO_ID_RE.match(str(video_id or "")):
        raise EngineError("Ungültige Video-ID.")
    now = time.time()
    if not refresh:
        with _STREAM_LOCK:
            item = _STREAM_CACHE.get(video_id)
            if item and now - item[0] < _STREAM_TTL:
                return {"url": item[1], "headers": dict(item[2]), "ext": item[3]}
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    opts = {**ydl_base(), "skip_download": True, "format": "bestaudio[ext=webm]/bestaudio"}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(watch_url, download=False)
    except Exception as exc:
        log.warning("Preview extraction failed for %s: %s", video_id, exc)
        raise EngineError(friendly_error(exc)) from exc
    if not isinstance(info, dict):
        raise EngineError("Die Hörprobe konnte nicht geladen werden.")
    stream_url = info.get("url")
    headers = {str(key): str(value) for key, value in (info.get("http_headers") or {}).items()}
    ext = str(info.get("ext") or "webm")
    if not stream_url:
        candidates = [
            fmt for fmt in info.get("formats") or []
            if fmt.get("url") and (fmt.get("acodec") or "none") != "none"
            and (not fmt.get("vcodec") or fmt.get("vcodec") == "none")
        ]
        if candidates:
            best = max(candidates, key=lambda fmt: float(fmt.get("abr") or 0))
            stream_url = best.get("url")
            headers = {str(key): str(value) for key, value in (best.get("http_headers") or headers).items()}
            ext = str(best.get("ext") or ext)
    if not stream_url:
        raise EngineError("Die Hörprobe konnte nicht geladen werden.")
    with _STREAM_LOCK:
        _STREAM_CACHE[video_id] = (time.time(), str(stream_url), headers, ext)
    return {"url": str(stream_url), "headers": headers, "ext": ext}


def _enrich_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    video_id = candidate["id"]
    summary = _cached_summary(video_id)
    if summary is None:
        try:
            info = _extract_watch_info(video_id)
            summary = _summarize_info(info)
            _store_summary(video_id, summary)
        except Exception as exc:  # enrichment is optional - keep the flat result
            log.warning("Could not enrich %s: %s", video_id, exc)
            return candidate
    if summary.get("quality"):
        candidate["audio"] = _quality_summary(summary["quality"])
    if summary.get("duration"):
        candidate["duration"] = int(summary["duration"])
    if summary.get("views") is not None:
        candidate["views"] = int(summary["views"])
    return candidate


def _search_flat(query: str, limit: int) -> list[dict[str, Any]]:
    opts = {
        **ydl_base(),
        "skip_download": True,
        "extract_flat": "in_playlist",
        "playlistend": limit,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        result = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
    entries = (result or {}).get("entries") or []
    return [entry for entry in entries if isinstance(entry, dict) and entry.get("id")]


def _search_songs_uncached(query: str, limit: int = 12) -> list[dict[str, Any]]:
    direct_id = youtube_id_from_input(query)
    if direct_id:
        info = _extract_watch_info(direct_id)
        summary = _cached_summary(direct_id) or _summarize_info(info)
        _store_summary(direct_id, summary)
        meta = {**info, "id": info.get("id") or direct_id}
        candidate = _make_candidate(meta, str(meta.get("title") or ""), quality=summary.get("quality"), direct=True)
        return [candidate]

    entries = _search_flat(query, limit)
    seen: set[str] = set()
    candidates: list[tuple[float, dict[str, Any]]] = []
    for entry in entries:
        video_id = str(entry.get("id") or "")
        if not VIDEO_ID_RE.match(video_id) or video_id in seen:
            continue
        seen.add(video_id)
        candidate = _make_candidate(entry, query)
        candidates.append((candidate["match"], candidate))
    if not candidates:
        raise EngineError("Keine Treffer gefunden. Prüfe die Schreibweise oder versuche es mit Künstler und Titel.")

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    top = [candidate for _, candidate in candidates[: min(5, len(candidates))]]
    rest = [candidate for _, candidate in candidates[min(5, len(candidates)):]]

    with ThreadPoolExecutor(max_workers=min(5, len(top))) as pool:
        futures = {pool.submit(_enrich_candidate, candidate): candidate for candidate in top}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                log.warning("Enrichment failed: %s", exc)

    # Re-score the enriched candidates with their real source quality.
    rescored: list[tuple[float, dict[str, Any]]] = []
    for candidate in top:
        info_like = {
            "title": candidate["title"],
            "channel": candidate["channel"],
            "channel_is_verified": candidate["verified"],
            "view_count": candidate["views"],
            "duration": candidate["duration"],
        }
        audio = candidate.get("audio")
        quality = {"kbps": audio.get("kbps"), "codec": audio.get("codec")} if audio else None
        score, signals = _score_candidate(query, info_like, quality)
        candidate["match"] = int(round(score))
        candidate["match_label"] = _match_label(score)
        candidate["badges"] = _build_badges(signals, quality)
        rescored.append((score, candidate))
    rescored.sort(key=lambda pair: pair[0], reverse=True)

    ordered: list[dict[str, Any]] = []
    emitted: set[str] = set()
    for _, candidate in rescored + [(0.0, c) for c in rest]:
        if candidate["id"] in emitted:
            continue
        emitted.add(candidate["id"])
        ordered.append(candidate)
    return ordered[:limit]


_SEARCH_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_SEARCH_LOCK = threading.Lock()
_SEARCH_TTL = 600.0


def search_songs(query: str, limit: int = 12) -> dict[str, Any]:
    query = re.sub(r"\s+", " ", str(query or "")).strip()
    if len(query) < 2:
        raise EngineError("Bitte gib einen Songtitel, Künstler oder Link ein.")
    if len(query) > 180:
        raise EngineError("Die Eingabe ist zu lang. Bitte kürze sie.")

    cache_key = query.lower()
    now = time.time()
    with _SEARCH_LOCK:
        cached = _SEARCH_CACHE.get(cache_key)
        if cached and now - cached[0] < _SEARCH_TTL:
            results = [dict(item) for item in cached[1]]
            return {
                "query": query,
                "results": results,
                "warning": _result_warning(results),
                "cached": True,
            }

    try:
        results = _search_songs_uncached(query, limit)
    except EngineError:
        raise
    except Exception as exc:
        log.warning("Search failed for %r: %s", query, exc)
        raise EngineError(friendly_error(exc)) from exc

    with _SEARCH_LOCK:
        _SEARCH_CACHE[cache_key] = (time.time(), [dict(item) for item in results])

    return {
        "query": query,
        "results": results,
        "warning": _result_warning(results),
        "cached": False,
    }


def _result_warning(results: list[dict[str, Any]]) -> str | None:
    if not results:
        return None
    if results[0].get("direct"):
        return None
    if results[0].get("match", 0) < 64:
        return "Kein exakter Treffer. Prüfe die Vorschläge oder schreibe Künstler und Titel."
    return None


# ---------------------------------------------------------------------------
# Download and conversion
# ---------------------------------------------------------------------------

def _fetch_cover(info: dict[str, Any], video_id: str, destination: Path) -> Path | None:
    urls = []
    if info.get("thumbnail"):
        urls.append(str(info["thumbnail"]))
    urls.extend([
        f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
        f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
    ])
    seen: set[str] = set()
    for url in urls:
        if url in seen:
            continue
        seen.add(url)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=6) as response:
                data = response.read(6_000_000)
            if len(data) > 1000:
                destination.write_bytes(data)
                return destination
        except Exception:
            continue
    return None


def _target_extension(fmt_key: str, source: dict[str, Any]) -> tuple[str, str]:
    if fmt_key == "original":
        codec = str(source.get("codec") or "").lower()
        ext = str(source.get("ext") or "").lower()
        if codec == "opus":
            return "opus", "audio/ogg"
        if ext in ("m4a", "mp4"):
            return "m4a", "audio/mp4"
        if ext == "webm":
            return "opus", "audio/ogg"
        return ext or "m4a", "audio/mp4"
    spec = FORMATS[fmt_key]
    return str(spec["ext"]), str(spec["mime"])


def _format_label(fmt_key: str, kbps: int | None, target_ext: str) -> str:
    if fmt_key == "original":
        return f"Original · {target_ext.upper()}"
    label = FORMATS[fmt_key]["label"]
    if FORMATS[fmt_key]["lossy"] and kbps:
        return f"{label} · {kbps} kbps"
    return f"{label} · Lossless-Container"


def download_track(
    video_id: str,
    fmt_key: str,
    kbps: int | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Download the best audio stream and convert it to the requested format."""
    def emit(payload: dict[str, Any]) -> None:
        if progress_cb:
            try:
                progress_cb(payload)
            except Exception:
                log.exception("Progress callback failed")

    if not VIDEO_ID_RE.match(str(video_id or "")):
        raise EngineError("Ungültige Video-ID.")
    fmt_key = str(fmt_key or "").lower()
    if fmt_key not in FORMATS:
        raise EngineError("Dieses Format wird nicht unterstützt.")

    spec = FORMATS[fmt_key]
    if spec["lossy"]:
        allowed = spec["qualities"]
        try:
            kbps = int(kbps) if kbps is not None else allowed[0]
        except (TypeError, ValueError):
            kbps = allowed[0]
        if kbps not in allowed:
            kbps = allowed[0]
    else:
        kbps = None

    workdir = Path(tempfile.mkdtemp(prefix=f"aura_{video_id}_", dir=str(WORK_DIR)))
    emit({"status": "connecting", "stage": "Verbinde mit der Audioquelle …", "progress": 1})

    try:
        def hook(data: dict[str, Any]) -> None:
            status = data.get("status")
            if status == "downloading":
                total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                downloaded = data.get("downloaded_bytes") or 0
                fraction = min(1.0, downloaded / total) if total else 0.0
                emit({
                    "status": "downloading",
                    "stage": "Audio wird geladen …",
                    "progress": round(3 + fraction * 67, 1),
                    "downloaded_bytes": int(downloaded),
                    "total_bytes": int(total) if total else None,
                    "speed": data.get("speed"),
                    "eta": data.get("eta"),
                })
            elif status == "finished":
                emit({
                    "status": "processing",
                    "stage": "Audio geladen – wird aufbereitet …",
                    "progress": 72,
                    "speed": None,
                    "eta": None,
                })

        ydl_opts = {
            **ydl_base(),
            "skip_download": False,
            "format": "bestaudio[ext=webm]/bestaudio",
            "outtmpl": str(workdir / "source.%(ext)s"),
            "progress_hooks": [hook],
            "noprogress": True,
            "overwrites": True,
            "retries": 3,
            "socket_timeout": 25,
            "cachedir": str(WORK_DIR / "cache"),
        }

        info: dict[str, Any] | None = None
        source_path: Path | None = None
        last_download_error: Exception | None = None
        watch_url = f"https://www.youtube.com/watch?v={video_id}"

        # YouTube occasionally answers a media URL with 403. A fresh extraction
        # gets a new URL, so retry the whole fetch up to three times.
        for attempt in range(1, 4):
            if attempt > 1:
                for child in workdir.iterdir():
                    if child.is_file():
                        try:
                            child.unlink()
                        except OSError:
                            pass
                emit({
                    "status": "connecting",
                    "stage": "Quelle wird erneut angefragt …",
                    "progress": 2,
                    "speed": None,
                    "eta": None,
                })
                time.sleep(1.2 * (attempt - 1))
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(watch_url, download=True)
                    candidate_path: Path | None = None
                    if isinstance(info, dict):
                        requested = info.get("requested_downloads") or []
                        if requested and requested[0].get("filepath"):
                            candidate_path = Path(requested[0]["filepath"])
                        if not candidate_path or not candidate_path.exists():
                            candidate_path = Path(ydl.prepare_filename(info))
                if not isinstance(info, dict):
                    raise EngineError("Die Audioquelle konnte nicht gelesen werden.")
                if not candidate_path or not candidate_path.exists():
                    files = [
                        path for path in workdir.glob("source.*")
                        if path.suffix not in (".part", ".ytdl") and path.is_file()
                    ]
                    if not files:
                        raise EngineError("Die Audiodatei wurde nicht gefunden.")
                    candidate_path = files[0]
                source_path = candidate_path
                last_download_error = None
                break
            except EngineError:
                raise
            except Exception as exc:
                last_download_error = exc
                log.warning("Download attempt %d/3 failed for %s: %s", attempt, video_id, exc)

        if info is None or source_path is None:
            raise last_download_error or EngineError("Die Audiodatei konnte nicht geladen werden.")

        source_quality = pick_best_audio(info) or {
            "format_id": None, "codec": "Audio", "kbps": None, "ext": source_path.suffix.lstrip("."), "acodec": None,
        }
        source_ext = source_path.suffix.lstrip(".").lower() or str(source_quality.get("ext") or "")
        source_quality["ext"] = source_ext
        target_ext, mime = _target_extension(fmt_key, source_quality)
        target_kbps = kbps if fmt_key in ("mp3", "m4a") else None

        artist, track = split_artist_track(info.get("title") or "Unbekannter Titel", info.get("channel") or info.get("uploader") or "")
        file_stem = safe_filename(f"{artist} - {track}")
        output_path = DOWNLOAD_DIR / f"{file_stem}.{target_ext}"

        emit({"status": "processing", "stage": "Cover und Metadaten werden vorbereitet …", "progress": 76, "speed": None, "eta": None})
        cover_path = _fetch_cover(info, video_id, workdir / "cover.jpg") if fmt_key in ("mp3", "flac", "m4a") else None

        emit({"status": "processing", "stage": "Audio wird konvertiert …", "progress": 82, "speed": None, "eta": None})

        use_cover = cover_path is not None and fmt_key in ("mp3", "flac", "m4a")
        cmd: list[str] = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source_path)]
        if use_cover:
            cmd += ["-i", str(cover_path), "-map", "0:a:0", "-map", "1:v:0"]
        else:
            cmd += ["-map", "0:a:0"]

        for meta_key, meta_value in (
            ("title", track),
            ("artist", artist),
            ("album", "AURA"),
            ("comment", "Mit AURA geladen"),
        ):
            cmd += ["-metadata", f"{meta_key}={meta_value}"]

        if fmt_key == "mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", f"{target_kbps}k", "-id3v2_version", "3"]
        elif fmt_key == "m4a":
            cmd += ["-c:a", "aac", "-b:a", f"{target_kbps}k", "-movflags", "+faststart"]
        elif fmt_key == "flac":
            cmd += ["-c:a", "flac", "-compression_level", "8"]
        elif fmt_key == "wav":
            cmd += ["-c:a", "pcm_s16le"]
        else:  # original
            cmd += ["-c:a", "copy"]

        if use_cover:
            if fmt_key == "flac":
                cmd += ["-c:v", "png", "-disposition:v:0", "attached_pic"]
            else:
                cmd += [
                    "-c:v", "mjpeg", "-disposition:v:0", "attached_pic",
                    "-metadata:s:v:0", "title=Cover",
                    "-metadata:s:v:0", "comment=Cover (front)",
                ]
        if fmt_key == "wav":
            # Keep WAV clean: no cover stream, standard PCM.
            pass

        cmd.append(str(output_path))

        emit({"status": "processing", "stage": "Audio wird konvertiert …", "progress": 90, "speed": None, "eta": None})
        try:
            process = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=240,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as exc:
            raise EngineError("FFmpeg wurde nicht gefunden. Bitte installiere die Abhängigkeiten neu.") from exc
        except subprocess.TimeoutExpired as exc:
            raise EngineError("Die Umwandlung hat zu lange gedauert. Bitte versuche es noch einmal.") from exc

        if process.returncode != 0 or not output_path.exists() or output_path.stat().st_size < 10_000:
            log.error("FFmpeg failed (%s): %s", process.returncode, (process.stderr or "")[-1500:])
            if output_path.exists():
                try:
                    output_path.unlink()
                except OSError:
                    pass
            raise EngineError("Die Audiodatei konnte nicht erstellt werden. Bitte wähle ein anderes Format.")

        duration = info.get("duration")
        emit({"status": "finishing", "stage": "Fertig!", "progress": 100, "speed": None, "eta": None})

        return {
            "file_path": str(output_path),
            "file_name": output_path.name,
            "file_size": output_path.stat().st_size,
            "mime": mime,
            "ext": target_ext,
            "title": track,
            "artist": artist,
            "duration": int(duration) if isinstance(duration, (int, float)) else None,
            "format": fmt_key,
            "bitrate": target_kbps,
            "quality_label": _format_label(fmt_key, target_kbps, target_ext),
            "source": {
                "codec": source_quality.get("codec"),
                "kbps": source_quality.get("kbps"),
                "ext": source_ext,
                "label": (
                    f"{source_quality.get('codec')} · {source_quality.get('kbps')} kbps"
                    if source_quality.get("kbps")
                    else f"{str(source_quality.get('codec') or 'Audio')} · {source_ext.upper()}"
                ),
            },
        }
    except EngineError:
        raise
    except Exception as exc:
        log.exception("Download failed for %s", video_id)
        raise EngineError(friendly_error(exc)) from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def engine_status() -> dict[str, Any]:
    _cookie_opts()
    ffmpeg_ok = bool(shutil.which(FFMPEG) or Path(FFMPEG).exists())
    return {
        "yt_dlp": getattr(yt_dlp.version, "__version__", "unbekannt"),
        "ffmpeg": ffmpeg_ok,
        "ffmpeg_path": FFMPEG,
        "js_runtimes": sorted(JS_RUNTIMES.keys()),
        "cookies": COOKIES.get("label"),
    }
