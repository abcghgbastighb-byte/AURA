/* AURA frontend — search, selection, download studio and player */
(() => {
  "use strict";

  const FORMAT_ORDER = ["mp3", "wav", "flac", "m4a", "original"];
  const FORMATS = {
    mp3: {
      label: "MP3", tag: "320 kbps", lossy: true, qualities: [320, 256, 192, 128],
      staticText: null, summary: (q) => `MP3 · ${q} kbps`,
    },
    wav: {
      label: "WAV", tag: "PCM 16 Bit", lossy: false, qualities: [],
      staticText: "PCM · 16 Bit", summary: () => "WAV · PCM 16 Bit",
    },
    flac: {
      label: "FLAC", tag: "Lossless", lossy: false, qualities: [],
      staticText: "Verlustfrei · ohne Neucodierung", summary: () => "FLAC · verlustfrei",
    },
    m4a: {
      label: "M4A", tag: "AAC", lossy: true, qualities: [256, 192, 128],
      staticText: null, summary: (q) => `M4A · AAC ${q} kbps`,
    },
    original: {
      label: "Original", tag: "Beste Quelle", lossy: false, qualities: [],
      staticText: "Original · kein Re-Encoding", summary: () => "Original · nicht neu codiert",
    },
  };

  const LOADING_STEPS = [
    "Suche nach dem besten Treffer …",
    "Vergleiche Titel, Künstler und Kanäle …",
    "Prüfe die Audioqualität der Quellen …",
    "Sortiere die besten Treffer …",
  ];

  const state = {
    results: [],
    selectedIndex: 0,
    format: "mp3",
    quality: 320,
    query: "",
    lastQuery: "",
    controller: null,
    searchSeq: 0,
    loadingTimer: null,
    loadingStep: 0,
    jobId: null,
    pollTimer: null,
    lastRequest: null,
    autoSavedJob: null,
    starting: false,
    dockHideTimer: null,
    previewLoading: false,
    dj: {},
  };

  const $ = (id) => document.getElementById(id);

  const icons = {
    clock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
    eye: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6Z"/><circle cx="12" cy="12" r="2.6"/></svg>',
    verified: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l2.2 1.6 2.7-.1.8 2.6 2.2 1.6-1 2.6 1 2.6-2.2 1.6-.8 2.6-2.7-.1L12 21l-2.2-1.6-2.7.1-.8-2.6L4.1 15l1-2.6-1-2.6 2.2-1.6.8-2.6 2.7.1z"/><path d="m8.8 12.2 2.1 2.1 4.3-4.6"/></svg>',
    youtube: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="4"/><path d="m10 9 5 3-5 3z"/></svg>',
    download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5M5 19h14"/></svg>',
  };

  const numberDE = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 1 });
  const compactDE = new Intl.NumberFormat("de-DE", { notation: "compact", maximumFractionDigits: 1 });

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[char]));
  }

  function fmtDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (hours > 0) return `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    return `${minutes}:${String(secs).padStart(2, "0")}`;
  }

  function fmtViews(views) {
    if (views === null || views === undefined) return "";
    return `${compactDE.format(Number(views))} Aufrufe`;
  }

  function fmtBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${numberDE.format(value / 1024)} KB`;
    if (value < 1024 * 1024 * 1024) return `${numberDE.format(value / (1024 * 1024))} MB`;
    return `${numberDE.format(value / (1024 * 1024 * 1024))} GB`;
  }

  function fmtSpeed(bytesPerSecond) {
    const value = Number(bytesPerSecond) || 0;
    if (value <= 0) return "";
    if (value >= 1024 * 1024) return `${numberDE.format(value / (1024 * 1024))} MB/s`;
    return `${numberDE.format(value / 1024)} KB/s`;
  }

  function fmtEta(seconds) {
    const value = Number(seconds);
    if (!Number.isFinite(value) || value < 0) return "";
    if (value < 1) return "gleich fertig";
    if (value >= 60) return `noch ca. ${Math.ceil(value / 60)} Min.`;
    return `noch ca. ${Math.ceil(value)} Sek.`;
  }

  function showToast(message, type = "info") {
    const stack = $("toasts");
    if (!stack) return;
    const toast = document.createElement("div");
    toast.className = `toast toast--${type}`;
    toast.textContent = message;
    stack.appendChild(toast);
    window.setTimeout(() => {
      toast.classList.add("is-leaving");
      window.setTimeout(() => toast.remove(), 320);
    }, type === "error" ? 5200 : 3800);
  }

  async function checkHealth() {
    const status = $("engine-status");
    const label = $("engine-label");
    try {
      const response = await fetch("/api/health", { cache: "no-store" });
      const data = await response.json();
      if (!response.ok || !data.ok || !data.ffmpeg) throw new Error("Engine nicht bereit");
      label.textContent = "Audio-Engine bereit";
      status.classList.remove("is-offline");
      status.title = `yt-dlp ${data.yt_dlp} · FFmpeg bereit · Cookies: ${data.cookies || "keine"}`;
    } catch (error) {
      label.textContent = "Engine nicht erreichbar";
      status.classList.add("is-offline");
      status.title = "Der lokale Server antwortet nicht.";
    }
  }

  /* ---------- Search state ---------- */

  function updateClearButton() {
    const input = $("search-input");
    $("search-clear").hidden = input.value.length === 0;
  }

  function setSearching(isLoading) {
    const form = $("search-form");
    const button = $("search-submit");
    form.classList.toggle("is-loading", isLoading);
    button.disabled = isLoading;
    button.setAttribute("aria-busy", String(isLoading));
    document.body.classList.toggle("is-searching", isLoading);
    const results = $("results");
    results.setAttribute("aria-busy", String(isLoading));

    if (isLoading) {
      state.loadingStep = 0;
      $("loading-step").textContent = LOADING_STEPS[0];
      window.clearInterval(state.loadingTimer);
      state.loadingTimer = window.setInterval(() => {
        state.loadingStep = (state.loadingStep + 1) % LOADING_STEPS.length;
        const step = $("loading-step");
        if (!step) return;
        step.style.opacity = "0";
        window.setTimeout(() => {
          step.textContent = LOADING_STEPS[state.loadingStep];
          step.style.opacity = "1";
        }, 160);
      }, 1700);
    } else {
      window.clearInterval(state.loadingTimer);
      state.loadingTimer = null;
    }
  }

  function showLoading(query) {
    $("results").hidden = false;
    $("results-query").textContent = `„${query}“`;
    $("results-loading").hidden = false;
    $("results-content").hidden = true;
    $("results-empty").hidden = true;
    $("results-warning").hidden = true;
    $("loading-step").style.opacity = "1";
  }

  function showEmpty(title, text, canRetry = true) {
    $("results").hidden = false;
    $("results-loading").hidden = true;
    $("results-content").hidden = true;
    $("results-warning").hidden = true;
    $("empty-title").textContent = title;
    $("empty-text").textContent = text;
    $("empty-retry").hidden = !canRetry;
    $("results-empty").hidden = false;
  }

  function resetSearchView() {
    resetPreview();
    state.searchSeq += 1;
    if (state.controller) {
      state.controller.abort();
      state.controller = null;
    }
    setSearching(false);
    $("results").hidden = true;
    $("results-content").hidden = true;
    $("results-loading").hidden = true;
    $("results-empty").hidden = true;
    $("results-warning").hidden = true;
  }

  async function runSearch(rawQuery) {
    const query = String(rawQuery || "").replace(/\s+/g, " ").trim();
    const input = $("search-input");
    input.value = query;
    updateClearButton();

    if (query.length < 2) {
      showToast("Bitte gib mindestens 2 Zeichen ein.", "error");
      input.focus();
      return;
    }

    const seq = ++state.searchSeq;
    resetPreview();
    if (state.controller) state.controller.abort();
    state.controller = new AbortController();
    state.lastQuery = query;

    setSearching(true);
    showLoading(query);
    window.requestAnimationFrame(() => {
      $("results").scrollIntoView({ behavior: "smooth", block: "start" });
    });

    try {
      const response = await fetch(`/api/search?q=${encodeURIComponent(query)}`, {
        signal: state.controller.signal,
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      const data = await response.json().catch(() => ({}));
      if (seq !== state.searchSeq) return;
      if (!response.ok || data.error) {
        throw new Error(data.error || "Die Suche ist fehlgeschlagen. Bitte versuche es noch einmal.");
      }

      state.results = Array.isArray(data.results) ? data.results : [];
      state.query = data.query || query;
      state.selectedIndex = 0;
      input.value = state.query;
      updateClearButton();

      if (!state.results.length) {
        showEmpty("Nichts gefunden", "Prüfe die Schreibweise oder versuche es mit Künstler und Titel.");
        return;
      }

      $("results-loading").hidden = true;
      $("results-empty").hidden = true;
      if (data.warning) {
        $("results-warning").textContent = data.warning;
        $("results-warning").hidden = false;
      } else {
        $("results-warning").hidden = true;
      }
      renderResults(true);
    } catch (error) {
      if (error && error.name === "AbortError") return;
      if (seq !== state.searchSeq) return;
      const message = (error && error.message) || "Die Suche ist fehlgeschlagen. Bitte versuche es noch einmal.";
      $("results-query").textContent = `„${query}“`;
      showEmpty("Suche fehlgeschlagen", message, true);
      showToast(message, "error");
    } finally {
      if (seq === state.searchSeq) {
        $("results-loading").hidden = true;
        setSearching(false);
      }
    }
  }

  /* ---------- Result rendering ---------- */

  function displayTrack(candidate) {
    return candidate.track || candidate.title || "Unbekannter Titel";
  }

  function displayArtist(candidate) {
    return candidate.artist || candidate.channel || "Unbekannter Künstler";
  }

  function showChannel(candidate) {
    const channel = String(candidate.channel || "").trim();
    if (!channel) return false;
    const normal = channel.toLowerCase().replace(/\s*-\s*topic$/, "").trim();
    return normal !== String(candidate.artist || "").toLowerCase().trim();
  }

  function estimateBytes(candidate, formatKey, kbps) {
    const seconds = Number(candidate.duration);
    if (!Number.isFinite(seconds) || seconds <= 0) return null;
    if (formatKey === "mp3" || formatKey === "m4a") return (kbps * 1000 / 8) * seconds * 1.01;
    if (formatKey === "wav") return 48000 * 2 * 2 * seconds + 44;
    if (formatKey === "flac") return 48000 * 2 * 2 * seconds * 0.6;
    const sourceKbps = candidate.audio && candidate.audio.kbps ? candidate.audio.kbps : 160;
    return (sourceKbps * 1000 / 8) * seconds;
  }

  function studioSummary(candidate) {
    const info = FORMATS[state.format];
    const parts = [info.summary(state.quality)];
    const bytes = estimateBytes(candidate, state.format, state.quality);
    if (bytes) parts.push(`ca. ${fmtBytes(bytes)}`);
    return parts.join(" · ");
  }

  function fineNote(candidate) {
    const key = state.format;
    const info = FORMATS[key];
    const sourceKbps = candidate.audio && candidate.audio.kbps ? candidate.audio.kbps : null;
    if (key === "mp3" || key === "m4a") {
      if (sourceKbps && state.quality > sourceKbps) {
        return `Hinweis: Die Quelle liefert ${sourceKbps} kbps. ${info.label} ${state.quality} kbps sorgt für maximale Kompatibilität – mehr Klangdetails als in der Quelle entstehen dabei nicht.`;
      }
      return `Aus der besten verfügbaren Audioquelle konvertiert${sourceKbps ? ` (${sourceKbps} kbps)` : ""}.`;
    }
    if (key === "wav") {
      return "WAV ist unkomprimiert (PCM 16 Bit). Die Datei ist verlustfrei verpackt, klingt aber nicht besser als die Quelle.";
    }
    if (key === "flac") {
      return "FLAC speichert die Audioquelle verlustfrei. Die Detailtiefe bleibt die der Quelle.";
    }
    return "Die beste Audiospur wird nicht neu codiert – das ist die höchste mögliche Qualität.";
  }

  function downloadButtonText() {
    if (state.format === "mp3") return `In MP3 ${state.quality} kbps laden`;
    if (state.format === "m4a") return `Als M4A ${state.quality} kbps laden`;
    if (state.format === "wav") return "Als WAV laden";
    if (state.format === "flac") return "Als FLAC laden";
    return "Original laden";
  }

  /* ---------- Quick preview ---------- */

  const PREVIEW_HINTS = {
    idle: "Kurz reinhören, bevor du lädst",
    loading: "Vorschau wird geladen …",
    playing: "Läuft – nochmal klicken zum Pausieren",
    paused: "Weiterhören",
  };

  function updatePreviewButton() {
    const button = $("preview-btn");
    const audio = $("preview-audio");
    if (!button || !audio) return;
    const candidate = state.results[state.selectedIndex];
    const loaded = !!(candidate && audio.dataset.video === candidate.id && audio.getAttribute("src"));
    const playing = loaded && !audio.paused && !audio.ended;
    const loading = loaded && state.previewLoading;
    let mode = "idle";
    if (loading) mode = "loading";
    else if (playing) mode = "playing";
    else if (loaded && audio.currentTime > 0 && !audio.ended) mode = "paused";
    button.classList.toggle("is-playing", playing);
    button.classList.toggle("is-loading", loading);
    button.setAttribute("aria-pressed", String(playing));
    const hint = button.querySelector(".preview-btn__hint");
    if (hint) hint.textContent = PREVIEW_HINTS[mode];
  }

  function resetPreview() {
    const audio = $("preview-audio");
    if (!audio) return;
    try { audio.pause(); } catch (error) { /* ignore */ }
    audio.removeAttribute("src");
    delete audio.dataset.video;
    try { audio.load(); } catch (error) { /* ignore */ }
    state.previewLoading = false;
    updatePreviewButton();
  }

  function togglePreview() {
    const candidate = state.results[state.selectedIndex];
    const audio = $("preview-audio");
    if (!candidate || !audio) return;
    if (audio.dataset.video === candidate.id && audio.getAttribute("src")) {
      if (audio.paused) {
        state.previewLoading = true;
        updatePreviewButton();
        const attempt = audio.play();
        if (attempt && typeof attempt.catch === "function") {
          attempt.catch(() => { state.previewLoading = false; updatePreviewButton(); });
        }
      } else {
        audio.pause();
      }
      return;
    }
    resetPreview();
    audio.dataset.video = candidate.id;
    audio.src = `/api/preview/${encodeURIComponent(candidate.id)}`;
    state.previewLoading = true;
    updatePreviewButton();
    try { audio.load(); } catch (error) { /* ignore */ }
    const attempt = audio.play();
    if (attempt && typeof attempt.catch === "function") {
      attempt.catch(() => { state.previewLoading = false; updatePreviewButton(); });
    }
  }

  function setupPreview() {
    const audio = $("preview-audio");
    if (!audio) return;
    const settle = () => { state.previewLoading = false; updatePreviewButton(); };
    audio.addEventListener("playing", settle);
    audio.addEventListener("play", settle);
    audio.addEventListener("pause", updatePreviewButton);
    audio.addEventListener("ended", () => { state.previewLoading = false; updatePreviewButton(); });
    audio.addEventListener("waiting", () => {
      if (!audio.paused) { state.previewLoading = true; updatePreviewButton(); }
    });
    audio.addEventListener("error", () => {
      if (!audio.getAttribute("src")) return;
      resetPreview();
      showToast("Die Hörprobe konnte nicht geladen werden. Bitte versuche es noch einmal.", "error");
    });
  }

  function renderMatch(candidate, animate = true) {
    const card = $("match-card");
    if (!card || !candidate) return;

    const track = displayTrack(candidate);
    const artist = displayArtist(candidate);
    const hasChannel = showChannel(candidate);
    const formatInfo = FORMATS[state.format];
    const score = Math.max(0, Math.min(100, Number(candidate.match) || 0));
    const circumference = 2 * Math.PI * 28;
    const dash = ((score / 100) * circumference).toFixed(2);
    const rankLabel = state.selectedIndex === 0 ? "Bester Treffer" : "Deine Auswahl";

    const sourceBadge = candidate.audio && candidate.audio.kbps
      ? `<span class="badge badge--source">${escapeHtml(candidate.audio.codec || "Audio")} · ${escapeHtml(candidate.audio.kbps)} kbps</span>`
      : "";
    const badges = (candidate.badges || [])
      .filter((badge) => !/kbps/i.test(String(badge)))
      .map((badge) => `<span class="badge">${escapeHtml(badge)}</span>`)
      .join("");

    const stats = [];
    if (candidate.duration) stats.push(`<span>${icons.clock}${fmtDuration(candidate.duration)}</span>`);
    if (candidate.views !== null && candidate.views !== undefined) stats.push(`<span>${icons.eye}${fmtViews(candidate.views)}</span>`);
    if (candidate.verified) stats.push(`<span>${icons.verified}Verifiziert</span>`);

    const formatButtons = FORMAT_ORDER.map((key) => {
      const info = FORMATS[key];
      const active = key === state.format;
      return `<button type="button" class="pill-btn${active ? " is-active" : ""}" data-format="${key}" role="radio" aria-checked="${active}" title="${escapeHtml(info.label)} · ${escapeHtml(info.tag)}"><b>${escapeHtml(info.label)}</b><small>${escapeHtml(info.tag)}</small></button>`;
    }).join("");

    let qualityControls;
    if (formatInfo.lossy) {
      qualityControls = formatInfo.qualities.map((value) => {
        const active = value === state.quality;
        return `<button type="button" class="q-btn${active ? " is-active" : ""}" data-quality="${value}" role="radio" aria-checked="${active}">${value} kbps</button>`;
      }).join("");
    } else {
      qualityControls = `<span class="q-static">${escapeHtml(formatInfo.staticText)}</span>`;
    }

    const sourceText = candidate.audio && candidate.audio.kbps
      ? `Quelle: ${candidate.audio.codec || "Audio"} · ${candidate.audio.kbps} kbps`
      : "Quelle: beste verfügbare Audiospur";

    card.style.animation = animate ? "" : "none";
    card.innerHTML = `
      <div class="match__cover">
        <img src="${escapeHtml(candidate.thumbnail)}" alt="Cover von ${escapeHtml(track)}" loading="eager" onerror="this.classList.add('is-broken')">
        <span class="match__rank"><span>#${state.selectedIndex + 1}</span> ${escapeHtml(rankLabel)}</span>
        <span class="match__source">${icons.youtube} YouTube</span>
      </div>
      <div class="match__body">
        <div class="match__top">
          <div class="match__info">
            <div class="match__eyebrow">
              <span class="badge badge--accent">${escapeHtml(candidate.match_label || "Treffer")}</span>
              ${sourceBadge}
            </div>
            <h3 class="match__title">${escapeHtml(track)}</h3>
            <p class="match__artist">${escapeHtml(artist)}${hasChannel ? ` <span>· ${escapeHtml(candidate.channel)}</span>` : ""}</p>
            <div class="match__stats">${stats.join("")}</div>
            <div class="match__preview">
              <button class="preview-btn" id="preview-btn" type="button" aria-pressed="false" title="Kurze Hörprobe abspielen">
                <span class="preview-btn__icon" aria-hidden="true">
                  <svg class="preview-icon-play" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.5v13l11-6.5z"/></svg>
                  <svg class="preview-icon-pause" viewBox="0 0 24 24" fill="currentColor"><path d="M7 5h3.5v14H7zM13.5 5H17v14h-3.5z"/></svg>
                  <span class="preview-btn__spinner"></span>
                </span>
                <span class="preview-btn__text">
                  <b class="preview-btn__label">Hörprobe</b>
                  <small class="preview-btn__hint">${PREVIEW_HINTS.idle}</small>
                </span>
                <span class="preview-btn__bars" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>
              </button>
            </div>
            ${badges ? `<div class="match__badges">${badges}</div>` : ""}
          </div>
          <div class="score" title="Übereinstimmung: ${score} %" aria-label="Übereinstimmung ${score} Prozent">
            <svg viewBox="0 0 68 68" aria-hidden="true">
              <defs>
                <linearGradient id="scoreGrad" x1="0" y1="0" x2="1" y2="1">
                  <stop offset="0" stop-color="#ff8ca1"/>
                  <stop offset=".5" stop-color="#c9a8ff"/>
                  <stop offset="1" stop-color="#7ee8ff"/>
                </linearGradient>
              </defs>
              <circle cx="34" cy="34" r="28"/>
              <circle class="score__bar" cx="34" cy="34" r="28" stroke-dasharray="${dash} ${circumference.toFixed(2)}"/>
            </svg>
            <div class="score__text"><b>${score}<small>%</small></b><span>Match</span></div>
          </div>
        </div>
        <div class="studio">
          <div class="studio__head">
            <span class="studio__title">Download-Studio</span>
            <span class="studio__source">${escapeHtml(sourceText)}</span>
          </div>
          <div class="format-pills" role="radiogroup" aria-label="Format wählen">${formatButtons}</div>
          <div class="studio__row">
            <div class="quality-pills" role="radiogroup" aria-label="Qualität wählen">${qualityControls}</div>
            <span class="studio__summary">${escapeHtml(studioSummary(candidate))}</span>
          </div>
          <button class="btn btn--primary btn--download" id="download-btn" type="button">${escapeHtml(downloadButtonText())}${icons.download}</button>
          <p class="studio__fine">${escapeHtml(fineNote(candidate))}</p>
        </div>
      </div>
    `;

    card.querySelectorAll("[data-format]").forEach((button) => {
      button.addEventListener("click", () => changeFormat(button.dataset.format));
    });
    card.querySelectorAll("[data-quality]").forEach((button) => {
      button.addEventListener("click", () => changeQuality(Number(button.dataset.quality)));
    });
    const downloadButton = $("download-btn");
    if (downloadButton) downloadButton.addEventListener("click", () => startDownload());
    const previewButton = $("preview-btn");
    if (previewButton) previewButton.addEventListener("click", togglePreview);
    updatePreviewButton();
    renderDj(candidate);
    renderPlaylist(candidate);
  }

  /* ---------- DJ analysis ---------- */

  const KEY_NAMES = { C: "C", "C#": "C#", D: "D", "D#": "D#", E: "E", F: "F", "F#": "F#", G: "G", "G#": "G#", A: "A", "A#": "A#", B: "B" };

  const DJ_FORMATS = [
    { value: "mp3:320", label: "MP3 · 320 kbps", format: "mp3", quality: 320 },
    { value: "mp3:256", label: "MP3 · 256 kbps", format: "mp3", quality: 256 },
    { value: "mp3:192", label: "MP3 · 192 kbps", format: "mp3", quality: 192 },
    { value: "mp3:128", label: "MP3 · 128 kbps", format: "mp3", quality: 128 },
    { value: "m4a:256", label: "M4A · 256 kbps", format: "m4a", quality: 256 },
    { value: "m4a:192", label: "M4A · 192 kbps", format: "m4a", quality: 192 },
    { value: "m4a:128", label: "M4A · 128 kbps", format: "m4a", quality: 128 },
    { value: "wav", label: "WAV · PCM 16 Bit", format: "wav", quality: null },
    { value: "flac", label: "FLAC · verlustfrei", format: "flac", quality: null },
    { value: "original", label: "Original · beste Quelle", format: "original", quality: null },
  ];
  const DJ_DEFAULT_FORMAT = "mp3:320";

  function djFormatOptions(selected) {
    return DJ_FORMATS.map((item) => `<option value="${item.value}"${item.value === selected ? " selected" : ""}>${escapeHtml(item.label)}</option>`).join("");
  }

  function djFor(id) {
    if (!state.dj[id]) {
      state.dj[id] = {
        analysis: null, analyzing: false, analyzeError: "",
        mix: null, mixing: false, mixError: "", stage: "", progress: 0, jobId: null, pollTimer: null,
        loadFormats: {},
        playlist: null, playlistBuilding: false, playlistError: "", playlistStage: "", playlistProgress: 0,
        playlistJobId: null, playlistTimer: null, playlistCount: 10, playlistFormat: DJ_DEFAULT_FORMAT,
        playlistDl: null, playlistDlRunning: false, playlistDlJobId: null, playlistDlTimer: null,
      };
    }
    return state.dj[id];
  }

  function djKeyLabel(key) {
    if (!key) return "–";
    const name = key.name ? String(key.name) : "";
    const tonic = KEY_NAMES[key.tonic] || key.tonic || "";
    const mode = (key.mode === "minor" || key.mode === "moll") ? "Moll" : (key.mode === "major" || key.mode === "dur") ? "Dur" : "";
    const plain = name || [tonic, mode].filter(Boolean).join(" ");
    return plain || "–";
  }

  function updateDjView(id) {
    const candidate = state.results[state.selectedIndex];
    if (!candidate || candidate.id !== id) return;
    renderDj(candidate);
    renderPlaylist(candidate);
  }

  function renderDj(candidate) {
    const panel = $("dj-panel");
    const body = $("dj-body");
    if (!panel || !body || !candidate || !candidate.id) return;
    const id = candidate.id;
    const dj = djFor(id);
    panel.hidden = false;

    const analyzeBtn = $("dj-analyze-btn");
    const mixBtn = $("dj-mix-btn");
    const playlistBtn = $("dj-playlist-btn");
    if (playlistBtn) {
      playlistBtn.disabled = dj.playlistBuilding;
      playlistBtn.textContent = dj.playlistBuilding ? "Baue Playlist …" : "Playlist erstellen";
    }
    if (analyzeBtn) {
      analyzeBtn.disabled = dj.analyzing;
      analyzeBtn.textContent = dj.analyzing ? "Analysiere …" : (dj.analysis ? "Neu analysieren" : "Analysieren");
    }
    if (mixBtn) {
      mixBtn.disabled = dj.mixing || dj.analyzing;
      mixBtn.textContent = dj.mixing ? "Suche Mix-Partner …" : "Mix-Vorschläge finden";
    }

    let html = "";

    const a = dj.analysis;
    if (a && a.analysis) {
      const bpm = Math.round(Number(a.analysis.bpm) || 0);
      const key = a.analysis.key || {};
      const genre = a.genre || "Unbekannt";
      const keyText = djKeyLabel(key);
      const camelotText = key.camelot ? `Camelot ${key.camelot}` : "";
      html += `
        <div class="dj-stats">
          <div class="dj-stat">
            <span class="dj-stat__label">BPM</span>
            <b class="dj-stat__value">${bpm || "–"}</b>
            <span class="dj-stat__hint">Schläge pro Minute</span>
          </div>
          <div class="dj-stat">
            <span class="dj-stat__label">Tonart</span>
            <b class="dj-stat__value">${escapeHtml(key.camelot || "–")}</b>
            <span class="dj-stat__hint">${escapeHtml(keyText)}${camelotText ? " · " + escapeHtml(camelotText) : ""}</span>
          </div>
          <div class="dj-stat">
            <span class="dj-stat__label">Genre</span>
            <b class="dj-stat__value dj-stat__value--sm">${escapeHtml(genre)}</b>
            <span class="dj-stat__hint">über die iTunes-Suche</span>
          </div>
        </div>
      `;
    } else if (dj.analyzing) {
      html += `<p class="dj-status"><span class="mini-spinner" aria-hidden="true"></span>Song wird analysiert. Das dauert ein paar Sekunden …</p>`;
    } else if (dj.analyzeError) {
      html += `<p class="dj-status dj-status--error">${escapeHtml(dj.analyzeError)}</p>`;
    } else {
      html += `<p class="dj-status">Noch nicht analysiert. Mit „Analysieren“ bekommst du BPM, Tonart (Camelot) und Genre.</p>`;
    }

    if (dj.mixing) {
      const pct = Math.max(0, Math.min(100, Number(dj.progress) || 0));
      html += `
        <div class="dj-progress">
          <div class="dj-progress__head"><span>${escapeHtml(dj.stage || "Suche ähnliche Songs …")}</span><b>${Math.round(pct)} %</b></div>
          <div class="dj-progress__track"><span style="width:${pct}%"></span></div>
        </div>
      `;
    } else if (dj.mixError) {
      html += `<p class="dj-status dj-status--error">${escapeHtml(dj.mixError)}</p>`;
    }

    if (dj.mix && !dj.mixing) {
      const results = dj.mix.results || [];
      const seedKey = dj.mix.seed && dj.mix.seed.analysis && dj.mix.seed.analysis.key ? dj.mix.seed.analysis.key.camelot : "";
      if (!results.length) {
        html += `<p class="dj-status">${escapeHtml(dj.mix.message || "Keine passenden Songs für einen Mix gefunden.")}</p>`;
      } else {
        html += `<div class="dj-mix-head"><h4>Passt gut dazu${seedKey ? ` (Ausgangs-Tonart ${escapeHtml(seedKey)})` : ""}</h4><span>${results.length} ${results.length === 1 ? "Vorschlag" : "Vorschläge"}</span></div>`;
        html += `<div class="dj-mix-grid">`;
        results.forEach((item, index) => {
          const key = item.key || {};
          const bpm = Math.round(Number(item.bpm) || 0);
          const reasons = (item.mix && item.mix.reasons) || [];
          const selectedFormat = dj.loadFormats[item.id] || DJ_DEFAULT_FORMAT;
          const songUrl = `/song/${encodeURIComponent(item.id)}`;
          html += `
            <article class="dj-mix-card">
              <a class="dj-mix-card__media" href="${songUrl}" target="_blank" rel="noopener" title="In neuem Tab öffnen (oder mittlere Maustaste)" aria-label="${escapeHtml(displayTrack(item))} in neuem Tab öffnen">
                <img src="${escapeHtml(item.thumbnail)}" alt="Cover von ${escapeHtml(displayTrack(item))}" loading="lazy" onerror="this.classList.add('is-broken')">
                <span class="dj-mix-card__score" title="Mix-Passung"><b>${Number(item.mix && item.mix.score) || 0}</b><small>Punkte</small></span>
                <span class="dj-mix-card__open">Im Tab öffnen ↗</span>
              </a>
              <div class="dj-mix-card__body">
                <a class="dj-mix-card__title" href="${songUrl}" target="_blank" rel="noopener">${escapeHtml(displayTrack(item))}</a>
                <span class="dj-mix-card__artist">${escapeHtml(displayArtist(item))}</span>
                <div class="dj-mix-card__tags">
                  <span class="badge">${bpm || "–"} BPM</span>
                  <span class="badge badge--accent">${escapeHtml(key.camelot || "–")}${key.name ? " · " + escapeHtml(djKeyLabel(key)) : ""}</span>
                  ${item.genre ? `<span class="badge">${escapeHtml(item.genre)}</span>` : ""}
                </div>
                ${reasons.length ? `<p class="dj-mix-card__why">${escapeHtml(reasons.join(" · "))}</p>` : ""}
                <div class="dj-mix-card__load">
                  <select class="dj-select" data-dj-format="${index}" aria-label="Format für ${escapeHtml(displayTrack(item))} wählen">${djFormatOptions(selectedFormat)}</select>
                  <button class="btn btn--primary dj-load-btn" type="button" data-dj-load="${index}">Laden${icons.download}</button>
                </div>
              </div>
            </article>
          `;
        });
        html += `</div>`;
        html += `<p class="dj-hint">Tipp: Cover oder Titel mit der mittleren Maustaste anklicken, um den Song in einem eigenen Tab zu öffnen. Dort gibt es auch die volle Mix-Suche.</p>`;
      }
    }

    body.innerHTML = html;

    if (analyzeBtn) analyzeBtn.onclick = () => runAnalyze(id);
    if (mixBtn) mixBtn.onclick = () => runMix(id);
    if (playlistBtn) playlistBtn.onclick = () => {
      const panel = $("playlist-panel");
      if (panel) {
        panel.hidden = false;
        panel.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      runPlaylist(id);
    };
    body.querySelectorAll("[data-dj-format]").forEach((select) => {
      select.addEventListener("change", () => {
        const items = (djFor(id).mix && djFor(id).mix.results) || [];
        const pick = items[Number(select.dataset.djFormat)];
        if (pick) djFor(id).loadFormats[pick.id] = select.value;
      });
    });
    body.querySelectorAll("[data-dj-load]").forEach((button) => {
      button.addEventListener("click", () => {
        const items = (djFor(id).mix && djFor(id).mix.results) || [];
        const pick = items[Number(button.dataset.djLoad)];
        if (!pick) return;
        const select = body.querySelector(`[data-dj-format="${button.dataset.djLoad}"]`);
        const choice = DJ_FORMATS.find((item) => item.value === (select ? select.value : DJ_DEFAULT_FORMAT)) || DJ_FORMATS[0];
        startDownload({ candidate: pick, format: choice.format, quality: choice.quality });
      });
    });
  }

  async function runAnalyze(id) {
    const dj = djFor(id);
    if (dj.analyzing) return;
    dj.analyzing = true;
    dj.analyzeError = "";
    updateDjView(id);
    try {
      const response = await fetch("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ video_id: id }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || "Die Analyse ist fehlgeschlagen.");
      dj.analysis = data;
    } catch (error) {
      dj.analyzeError = (error && error.message) || "Die Analyse ist fehlgeschlagen.";
    } finally {
      dj.analyzing = false;
      updateDjView(id);
    }
  }

  async function runMix(id) {
    const dj = djFor(id);
    if (dj.mixing) return;
    if (dj.pollTimer) { window.clearTimeout(dj.pollTimer); dj.pollTimer = null; }
    dj.mixing = true;
    dj.mixError = "";
    dj.mix = null;
    dj.stage = "Analyse wird vorbereitet …";
    dj.progress = 0;
    dj.jobId = null;
    updateDjView(id);
    try {
      const response = await fetch("/api/mix", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ video_id: id }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.id) throw new Error(data.error || "Die Mix-Suche konnte nicht gestartet werden.");
      const jobId = data.id;
      dj.jobId = jobId;
      dj.stage = data.stage || dj.stage;
      dj.progress = Number(data.progress) || 0;
      updateDjView(id);
      pollMix(id, jobId);
    } catch (error) {
      dj.mixing = false;
      dj.mixError = (error && error.message) || "Die Mix-Suche konnte nicht gestartet werden.";
      updateDjView(id);
    }
  }

  async function pollMix(id, jobId) {
    const dj = djFor(id);
    if (dj.jobId !== jobId) return;
    try {
      const response = await fetch(`/api/mix/${encodeURIComponent(jobId)}`, { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (dj.jobId !== jobId) return;
      if (!response.ok) throw new Error(data.error || "Die Analyse ist fehlgeschlagen.");
      dj.stage = data.stage || dj.stage;
      dj.progress = Number(data.progress) || dj.progress;
      if (data.status === "done") {
        dj.mixing = false;
        dj.mix = data;
        dj.jobId = null;
        updateDjView(id);
        return;
      }
      if (data.status === "error") throw new Error(data.error || "Die Analyse ist fehlgeschlagen.");
      updateDjView(id);
      dj.pollTimer = window.setTimeout(() => pollMix(id, jobId), 1200);
    } catch (error) {
      if (dj.jobId !== jobId) return;
      dj.mixing = false;
      dj.jobId = null;
      dj.mixError = (error && error.message) || "Die Analyse ist fehlgeschlagen.";
      updateDjView(id);
    }
  }

  /* ---------- Mix playlist ---------- */

  const PLAYLIST_MAX = 25;

  function playlistTransitionHtml(item) {
    if (!item || !item.mix) return "";
    const reasons = item.mix.reasons || [];
    const score = Number(item.mix.score) || 0;
    const text = reasons.length ? `${reasons.join(" · ")} · ${score} Punkte` : `${score} Punkte`;
    return `<p class="pl-item__transition">↳ Übergang: ${escapeHtml(text)}</p>`;
  }

  function renderPlaylist(candidate) {
    const panel = $("playlist-panel");
    const body = $("playlist-body");
    if (!panel || !body || !candidate || !candidate.id) return;
    const id = candidate.id;
    const dj = djFor(id);
    panel.hidden = false;

    const buildBtn = $("playlist-build-btn");
    const countInput = $("playlist-count");
    if (countInput && document.activeElement !== countInput) countInput.value = String(dj.playlistCount || 10);
    if (buildBtn) {
      buildBtn.disabled = dj.playlistBuilding;
      buildBtn.textContent = dj.playlistBuilding ? "Baue Playlist …" : "Playlist erstellen";
    }

    let html = "";
    if (dj.playlistBuilding) {
      const pct = Math.max(0, Math.min(100, Number(dj.playlistProgress) || 0));
      html += `
        <div class="dj-progress">
          <div class="dj-progress__head"><span>${escapeHtml(dj.playlistStage || "Playlist wird gesucht …")}</span><b>${Math.round(pct)} %</b></div>
          <div class="dj-progress__track"><span style="width:${pct}%"></span></div>
        </div>
      `;
    } else if (dj.playlistError) {
      html += `<p class="dj-status dj-status--error">${escapeHtml(dj.playlistError)}</p>`;
    }

    if (dj.playlist && !dj.playlistBuilding) {
      const items = dj.playlist.items || [];
      const firstKey = items[0] && items[0].key && items[0].key.camelot ? items[0].key.camelot : "";
      const last = items[items.length - 1];
      const lastKey = last && last.key && last.key.camelot ? last.key.camelot : "";
      if (items.length) {
        const route = firstKey && lastKey ? ` · ${escapeHtml(firstKey)} → ${escapeHtml(lastKey)}` : "";
        html += `
          <div class="pl-summary">
            <h4>${items.length} ${items.length === 1 ? "Lied" : "Lieder"} in Mix-Reihenfolge${route}</h4>
            <span>Jedes Lied passt zum vorherigen</span>
          </div>
        `;
        if (dj.playlist.message) html += `<p class="pl-note">${escapeHtml(dj.playlist.message)}</p>`;
        html += `<ol class="pl-list">`;
        items.forEach((item, index) => {
          const key = item.key || {};
          const bpm = Math.round(Number(item.bpm) || 0);
          const songUrl = `/song/${encodeURIComponent(item.id)}`;
          html += `
            <li class="pl-item">
              <span class="pl-item__num">${index + 1}</span>
              <a class="pl-item__cover" href="${songUrl}" target="_blank" rel="noopener" title="In neuem Tab öffnen" aria-label="${escapeHtml(displayTrack(item))} in neuem Tab öffnen">
                <img src="${escapeHtml(item.thumbnail)}" alt="Cover von ${escapeHtml(displayTrack(item))}" loading="lazy" onerror="this.classList.add('is-broken')">
              </a>
              <div class="pl-item__info">
                <a class="pl-item__title" href="${songUrl}" target="_blank" rel="noopener">${escapeHtml(displayTrack(item))}</a>
                <span class="pl-item__artist">${escapeHtml(displayArtist(item))}</span>
                <div class="pl-item__tags">
                  <span class="badge">${bpm || "–"} BPM</span>
                  <span class="badge badge--accent">${escapeHtml(key.camelot || "–")}${key.name ? " · " + escapeHtml(djKeyLabel(key)) : ""}</span>
                  ${item.genre ? `<span class="badge">${escapeHtml(item.genre)}</span>` : ""}
                </div>
                ${playlistTransitionHtml(item)}
              </div>
            </li>
          `;
        });
        html += `</ol>`;
        html += `
          <div class="pl-actions">
            <select class="dj-select" id="playlist-format" aria-label="Format für die Playlist wählen">${djFormatOptions(dj.playlistFormat || DJ_DEFAULT_FORMAT)}</select>
            <button class="btn btn--primary dj__mix-btn" id="playlist-download-btn" type="button"${dj.playlistDlRunning ? " disabled" : ""}>${icons.download}Playlist herunterladen (${items.length} ${items.length === 1 ? "Lied" : "Lieder"})</button>
          </div>
        `;
        const dl = dj.playlistDl;
        if (dl) {
          if (dl.status === "done") {
            html += `
              <div class="pl-download">
                <div class="pl-download__row">
                  <span class="dj-status">Fertig: ${escapeHtml(dl.fileName || "AURA Playlist.zip")}${dl.fileSize ? ` · ${fmtBytes(dl.fileSize)}` : ""}</span>
                  <a class="ghost-btn dl-save" href="${escapeHtml(dl.url)}" download>Nochmal speichern</a>
                </div>
              </div>
            `;
          } else if (dl.status === "error") {
            html += `<div class="pl-download"><span class="dj-status dj-status--error">${escapeHtml(dl.error || "Der Playlist-Download ist fehlgeschlagen.")}</span></div>`;
          } else {
            const pct = Math.max(0, Math.min(100, Number(dl.progress) || 0));
            html += `
              <div class="pl-download">
                <div class="pl-download__row"><span class="dj-status">${escapeHtml(dl.stage || "Playlist wird geladen …")}</span><b>${Math.round(pct)} %</b></div>
                <div class="dj-progress"><div class="dj-progress__track"><span style="width:${pct}%"></span></div></div>
              </div>
            `;
          }
        }
        html += `<p class="dj-hint">Der Download enthält alle Lieder als ZIP in der Reihenfolge dieser Playlist, plus eine Playlist.m3u.</p>`;
      } else {
        html += `<p class="dj-status">${escapeHtml(dj.playlist.message || "Keine passende Playlist gefunden.")}</p>`;
      }
    } else if (!dj.playlistBuilding) {
      html += `<p class="dj-status">Wähle eine Anzahl und erstelle eine Playlist: jedes Lied passt harmonisch und vom Tempo her zum vorherigen. Am Ende lädst du alle Lieder zusammen in deinem Format herunter.</p>`;
    }

    body.innerHTML = html;

    if (buildBtn) buildBtn.onclick = () => runPlaylist(id);
    if (countInput) {
      countInput.onchange = () => {
        const value = Math.round(Number(countInput.value) || dj.playlistCount || 10);
        dj.playlistCount = Math.max(2, Math.min(PLAYLIST_MAX, value));
        countInput.value = String(dj.playlistCount);
      };
    }
    const formatSelect = $("playlist-format");
    if (formatSelect) {
      formatSelect.onchange = () => { dj.playlistFormat = formatSelect.value; };
    }
    const downloadBtn = $("playlist-download-btn");
    if (downloadBtn) downloadBtn.onclick = () => startPlaylistDownload(id);
  }

  async function runPlaylist(id) {
    const dj = djFor(id);
    if (dj.playlistBuilding) return;
    if (dj.playlistTimer) { window.clearTimeout(dj.playlistTimer); dj.playlistTimer = null; }
    const countInput = $("playlist-count");
    let count = Number(dj.playlistCount) || 10;
    if (countInput) count = Number(countInput.value) || count;
    count = Math.max(2, Math.min(PLAYLIST_MAX, Math.round(count)));
    dj.playlistCount = count;
    dj.playlistBuilding = true;
    dj.playlistError = "";
    dj.playlist = null;
    dj.playlistDl = null;
    dj.playlistStage = "Playlist wird vorbereitet …";
    dj.playlistProgress = 0;
    dj.playlistJobId = null;
    updateDjView(id);
    try {
      const response = await fetch("/api/playlist", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ video_id: id, count }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.id) throw new Error(data.error || "Die Playlist konnte nicht gestartet werden.");
      dj.playlistJobId = data.id;
      dj.playlistStage = data.stage || dj.playlistStage;
      dj.playlistProgress = Number(data.progress) || 0;
      updateDjView(id);
      pollPlaylist(id, data.id);
    } catch (error) {
      dj.playlistBuilding = false;
      dj.playlistError = (error && error.message) || "Die Playlist konnte nicht gestartet werden.";
      updateDjView(id);
    }
  }

  async function pollPlaylist(id, jobId) {
    const dj = djFor(id);
    if (dj.playlistJobId !== jobId) return;
    try {
      const response = await fetch(`/api/playlist/${encodeURIComponent(jobId)}`, { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (dj.playlistJobId !== jobId) return;
      if (!response.ok) throw new Error(data.error || "Die Playlist konnte nicht erstellt werden.");
      dj.playlistStage = data.stage || dj.playlistStage;
      dj.playlistProgress = Number(data.progress) || dj.playlistProgress;
      if (data.status === "done") {
        dj.playlistBuilding = false;
        dj.playlist = data;
        dj.playlistJobId = null;
        updateDjView(id);
        return;
      }
      if (data.status === "error") throw new Error(data.error || "Die Playlist konnte nicht erstellt werden.");
      updateDjView(id);
      dj.playlistTimer = window.setTimeout(() => pollPlaylist(id, jobId), 1200);
    } catch (error) {
      if (dj.playlistJobId !== jobId) return;
      dj.playlistBuilding = false;
      dj.playlistJobId = null;
      dj.playlistError = (error && error.message) || "Die Playlist konnte nicht erstellt werden.";
      updateDjView(id);
    }
  }

  async function startPlaylistDownload(id) {
    const dj = djFor(id);
    const items = (dj.playlist && dj.playlist.items) || [];
    if (!items.length || dj.playlistDlRunning) return;
    const choice = DJ_FORMATS.find((item) => item.value === (dj.playlistFormat || DJ_DEFAULT_FORMAT)) || DJ_FORMATS[0];
    const seedTrack = items[0] ? displayTrack(items[0]) : "AURA";
    dj.playlistDlRunning = true;
    dj.playlistDl = { status: "queued", stage: "Playlist-Download wird vorbereitet …", progress: 0, url: "", fileName: "", fileSize: 0, error: "" };
    dj.playlistDlJobId = null;
    updateDjView(id);
    try {
      const response = await fetch("/api/playlist/download", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({
          video_ids: items.map((item) => item.id),
          format: choice.format,
          quality: choice.quality,
          name: `AURA Playlist - ${seedTrack}`,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.id) throw new Error(data.error || "Der Playlist-Download konnte nicht gestartet werden.");
      dj.playlistDlJobId = data.id;
      dj.playlistDl.stage = data.stage || dj.playlistDl.stage;
      updateDjView(id);
      pollPlaylistDownload(id, data.id);
    } catch (error) {
      dj.playlistDlRunning = false;
      dj.playlistDl = { status: "error", error: (error && error.message) || "Der Playlist-Download konnte nicht gestartet werden." };
      updateDjView(id);
    }
  }

  async function pollPlaylistDownload(id, jobId) {
    const dj = djFor(id);
    if (dj.playlistDlJobId !== jobId) return;
    try {
      const response = await fetch(`/api/playlist/download/${encodeURIComponent(jobId)}`, { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (dj.playlistDlJobId !== jobId) return;
      if (!response.ok) throw new Error(data.error || "Der Playlist-Download ist fehlgeschlagen.");
      if (data.status === "done") {
        dj.playlistDlRunning = false;
        dj.playlistDlJobId = null;
        dj.playlistDl = {
          status: "done",
          url: data.download_url || "",
          fileName: data.file_name || "AURA Playlist.zip",
          fileSize: Number(data.file_size) || 0,
        };
        updateDjView(id);
        triggerSave({ download_url: data.download_url, file_name: data.file_name });
        showToast(`Playlist fertig: ${data.file_name || "AURA Playlist.zip"}`, "success");
        return;
      }
      if (data.status === "error") throw new Error(data.error || "Der Playlist-Download ist fehlgeschlagen.");
      dj.playlistDl = {
        status: data.status || "running",
        stage: data.stage || dj.playlistDl.stage,
        progress: Number(data.progress) || 0,
        url: "", fileName: "", fileSize: 0, error: "",
      };
      updateDjView(id);
      dj.playlistDlTimer = window.setTimeout(() => pollPlaylistDownload(id, jobId), 900);
    } catch (error) {
      if (dj.playlistDlJobId !== jobId) return;
      dj.playlistDlRunning = false;
      dj.playlistDlJobId = null;
      dj.playlistDl = { status: "error", error: (error && error.message) || "Der Playlist-Download ist fehlgeschlagen." };
      updateDjView(id);
    }
  }

  function renderAlternatives() {
    const head = $("alt-head");
    const grid = $("alt-grid");
    const alternatives = state.results
      .map((candidate, index) => ({ candidate, index }))
      .filter((item) => item.index !== state.selectedIndex);

    if (!alternatives.length) {
      head.hidden = true;
      grid.hidden = true;
      grid.innerHTML = "";
      return;
    }

    head.hidden = false;
    grid.hidden = false;
    $("alt-count").textContent = `${alternatives.length} weitere ${alternatives.length === 1 ? "Quelle" : "Quellen"}`;

    grid.innerHTML = alternatives.map(({ candidate, index }, order) => {
      const track = displayTrack(candidate);
      const artist = displayArtist(candidate);
      const sub = showChannel(candidate) ? `${artist} · ${candidate.channel}` : artist;
      const duration = candidate.duration ? `<span class="alt-card__dur">${fmtDuration(candidate.duration)}</span>` : "";
      const views = candidate.views !== null && candidate.views !== undefined ? fmtViews(candidate.views) : "";
      return `
        <button class="alt-card glass" type="button" data-index="${index}" style="--i:${Math.min(order, 9)}" aria-label="${escapeHtml(track)} von ${escapeHtml(artist)} auswählen">
          <span class="alt-card__media">
            <img src="${escapeHtml(candidate.thumbnail)}" alt="" loading="lazy" onerror="this.classList.add('is-broken')">
            <span class="alt-card__match"><b>${Number(candidate.match) || 0}%</b> Match</span>
            ${duration}
            <span class="alt-card__pick">Auswählen →</span>
          </span>
          <span class="alt-card__body">
            <span class="alt-card__title">${escapeHtml(track)}</span>
            <span class="alt-card__sub">${escapeHtml(sub)}</span>
            <span class="alt-card__meta">
              <span class="badge">${escapeHtml(candidate.match_label || "Alternative")}</span>
              <span class="alt-card__views">${escapeHtml(views)}</span>
            </span>
          </span>
        </button>
      `;
    }).join("");

    grid.querySelectorAll("[data-index]").forEach((button) => {
      button.addEventListener("click", () => selectCandidate(Number(button.dataset.index)));
    });
  }

  function renderResults(animate = true) {
    const candidate = state.results[state.selectedIndex];
    if (!candidate) return;
    $("results").hidden = false;
    $("results-loading").hidden = true;
    $("results-empty").hidden = true;
    $("results-content").hidden = false;
    $("results-query").textContent = `„${state.query}“`;
    renderMatch(candidate, animate);
    renderAlternatives();
  }

  function selectCandidate(index) {
    if (index === state.selectedIndex || !state.results[index]) return;
    resetPreview();
    state.selectedIndex = index;
    renderResults(true);
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const card = $("match-card");
    if (card) card.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
  }

  function changeFormat(key) {
    const info = FORMATS[key];
    if (!info) return;
    state.format = key;
    if (info.lossy && !info.qualities.includes(state.quality)) {
      state.quality = info.qualities[0];
    }
    renderMatch(state.results[state.selectedIndex], false);
  }

  function changeQuality(value) {
    const info = FORMATS[state.format];
    if (!info || !info.lossy || !info.qualities.includes(value)) return;
    state.quality = value;
    renderMatch(state.results[state.selectedIndex], false);
  }

  /* ---------- Download dock ---------- */

  function setDockOpen(open) {
    const dock = $("dock");
    if (!dock) return;
    window.clearTimeout(state.dockHideTimer);
    if (open) {
      dock.hidden = false;
      window.requestAnimationFrame(() => {
        window.requestAnimationFrame(() => dock.classList.add("is-open"));
      });
    } else {
      dock.classList.remove("is-open");
      state.dockHideTimer = window.setTimeout(() => {
        if (!dock.classList.contains("is-open")) dock.hidden = true;
      }, 420);
    }
  }

  function stopPolling() {
    if (state.pollTimer) {
      window.clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function resetPlayer() {
    const audio = $("dock-audio");
    const player = $("dock-player");
    const play = $("play-btn");
    const seek = $("seek");
    if (audio) {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
    }
    if (player) {
      player.classList.remove("is-playing");
      player.hidden = true;
    }
    if (play) {
      play.classList.remove("is-playing");
      play.setAttribute("aria-label", "Vorschau abspielen");
    }
    if (seek) {
      seek.value = "0";
      seek.style.setProperty("--seek", "0%");
    }
    const time = $("time");
    if (time) time.textContent = "0:00 / 0:00";
  }

  function restoreDownloadButton() {
    const candidate = state.results[state.selectedIndex];
    if (candidate) renderMatch(candidate, false);
  }

  function triggerSave(job) {
    if (!job || !job.download_url) return;
    window.setTimeout(() => {
      try {
        const link = document.createElement("a");
        link.href = job.download_url;
        link.download = job.file_name || "musik";
        link.rel = "noopener";
        link.style.display = "none";
        document.body.appendChild(link);
        link.click();
        link.remove();
      } catch (error) {
        // The visible save button remains available as a fallback.
      }
    }, 250);
  }

  function updateDock(job) {
    if (!job) return;
    const rawStatus = job.status || "running";
    const isFinal = rawStatus === "done" || rawStatus === "error";
    const dock = $("dock");
    dock.dataset.state = isFinal ? rawStatus : "running";

    const pct = Math.max(0, Math.min(100, Number(job.progress) || 0));
    $("dock-pct").textContent = `${Math.round(pct)} %`;
    $("dock-bar").style.width = `${pct}%`;
    $("dock-progress").setAttribute("aria-valuenow", String(Math.round(pct)));
    if (job.stage) $("dock-stage").textContent = job.stage;

    if (rawStatus === "queued") {
      $("dock-kicker").textContent = "Kurz warten";
      $("dock-meta").textContent = "";
    } else if (rawStatus === "connecting") {
      $("dock-kicker").textContent = "Verbindung";
      $("dock-meta").textContent = "";
    } else if (rawStatus === "downloading") {
      $("dock-kicker").textContent = "Download läuft";
      const bits = [];
      if (job.total_bytes && job.downloaded_bytes !== null && job.downloaded_bytes !== undefined) {
        bits.push(`${fmtBytes(job.downloaded_bytes)} / ${fmtBytes(job.total_bytes)}`);
      }
      if (job.speed) bits.push(fmtSpeed(job.speed));
      if (job.eta !== null && job.eta !== undefined) bits.push(fmtEta(job.eta));
      $("dock-meta").textContent = bits.filter(Boolean).join(" · ");
    } else if (rawStatus === "processing" || rawStatus === "finishing") {
      $("dock-kicker").textContent = "Aufbereitung";
      $("dock-meta").textContent = "";
    } else if (rawStatus === "running") {
      $("dock-kicker").textContent = "Download läuft";
    }
  }

  function finishJob(job) {
    const dock = $("dock");
    state.jobId = null;
    stopPolling();
    updateDock(job);
    dock.dataset.state = "done";
    $("dock-kicker").textContent = "Fertig – viel Spaß!";
    $("dock-pct").textContent = "100 %";
    $("dock-bar").style.width = "100%";
    $("dock-progress").setAttribute("aria-valuenow", "100");
    $("dock-meta").textContent = [fmtBytes(job.file_size), job.quality_label].filter(Boolean).join(" · ");

    const save = $("dock-save");
    save.href = job.download_url;
    save.download = job.file_name || "musik";
    save.hidden = false;
    $("dock-retry").hidden = true;

    resetPlayer();
    const player = $("dock-player");
    const audio = $("dock-audio");
    player.hidden = false;
    if (audio && job.stream_url) {
      audio.src = job.stream_url;
      audio.load();
    }

    let autoSaved = false;
    if (state.autoSavedJob !== job.id) {
      state.autoSavedJob = job.id;
      triggerSave(job);
      autoSaved = true;
    }
    $("dock-stage").textContent = autoSaved
      ? "Automatisch gespeichert – du kannst die Datei auch erneut speichern."
      : "Bereit – du kannst die Datei erneut speichern.";
    setDockOpen(true);
    showToast(`Fertig: ${job.file_name}`, "success");
    restoreDownloadButton();
  }

  function finishJobError(message, openDock = true) {
    state.jobId = null;
    state.starting = false;
    stopPolling();
    resetPlayer();

    const dock = $("dock");
    dock.dataset.state = "error";
    $("dock-kicker").textContent = "Das hat nicht geklappt";
    $("dock-pct").textContent = "Fehler";
    $("dock-bar").style.width = "100%";
    $("dock-progress").setAttribute("aria-valuenow", "0");
    $("dock-stage").textContent = message || "Der Download ist fehlgeschlagen.";
    $("dock-meta").textContent = "";
    $("dock-save").hidden = true;
    $("dock-retry").hidden = !state.lastRequest;
    if (openDock) setDockOpen(true);
    showToast(message || "Der Download ist fehlgeschlagen.", "error");
  }

  function pollJob(jobId) {
    const tick = async () => {
      if (state.jobId !== jobId) return;
      try {
        const response = await fetch(`/api/job/${encodeURIComponent(jobId)}`, {
          cache: "no-store",
          headers: { Accept: "application/json" },
        });
        const job = await response.json().catch(() => ({}));
        if (state.jobId !== jobId) return;
        if (!response.ok) throw new Error(job.error || "Der Download-Job wurde nicht gefunden.");
        if (job.status === "done") {
          finishJob(job);
          return;
        }
        if (job.status === "error") {
          finishJobError(job.error || "Der Download ist fehlgeschlagen.", true);
          restoreDownloadButton();
          return;
        }
        updateDock(job);
        state.pollTimer = window.setTimeout(tick, 450);
      } catch (error) {
        if (state.jobId !== jobId) return;
        finishJobError((error && error.message) || "Die Verbindung zum Download ist verloren gegangen.", true);
        restoreDownloadButton();
      }
    };
    tick();
  }

  async function startDownload(request) {
    if (state.starting) return;
    const candidate = request ? request.candidate : state.results[state.selectedIndex];
    const formatKey = request ? request.format : state.format;
    const formatInfo = FORMATS[formatKey];
    if (!candidate || !formatInfo) return;

    const quality = formatInfo.lossy ? (request ? request.quality : state.quality) : null;
    state.lastRequest = { video_id: candidate.id, format: formatKey, quality, candidate };
    state.starting = true;
    state.jobId = null;
    stopPolling();
    resetPreview();
    resetPlayer();

    const dock = $("dock");
    dock.dataset.state = "queued";
    $("dock-kicker").textContent = "Download wird gestartet";
    $("dock-title").textContent = displayTrack(candidate);
    const cover = $("dock-cover");
    cover.src = candidate.thumbnail;
    cover.alt = `Cover von ${displayTrack(candidate)}`;
    cover.classList.remove("is-broken");
    $("dock-pct").textContent = "0 %";
    $("dock-bar").style.width = "0%";
    $("dock-progress").setAttribute("aria-valuenow", "0");
    $("dock-stage").textContent = "Verbindung wird aufgebaut …";
    $("dock-meta").textContent = formatInfo.lossy ? `${formatInfo.label} · ${quality} kbps` : formatInfo.label;
    $("dock-save").hidden = true;
    $("dock-retry").hidden = true;
    setDockOpen(true);

    const button = $("download-btn");
    if (button) {
      button.disabled = true;
      button.textContent = "Wird vorbereitet …";
    }

    try {
      const response = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ video_id: candidate.id, format: formatKey, quality }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.id) throw new Error(data.error || "Der Download konnte nicht gestartet werden.");
      state.jobId = data.id;
      updateDock(data);
      pollJob(data.id);
    } catch (error) {
      finishJobError((error && error.message) || "Der Download konnte nicht gestartet werden.", true);
    } finally {
      state.starting = false;
      restoreDownloadButton();
    }
  }

  function setupPlayer() {
    const audio = $("dock-audio");
    const play = $("play-btn");
    const seek = $("seek");
    const time = $("time");
    const player = $("dock-player");
    if (!audio || !play || !seek || !time || !player) return;

    const updateTime = () => {
      const current = Number.isFinite(audio.currentTime) ? audio.currentTime : 0;
      const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
      time.textContent = `${fmtDuration(current)} / ${fmtDuration(duration)}`;
    };
    const updateSeek = (percent) => {
      const value = Math.max(0, Math.min(100, Number(percent) || 0));
      seek.value = String(value);
      seek.style.setProperty("--seek", `${value}%`);
    };

    play.addEventListener("click", async () => {
      if (!audio.getAttribute("src")) return;
      if (audio.paused) {
        try {
          await audio.play();
        } catch (error) {
          showToast("Die Vorschau konnte nicht abgespielt werden.", "error");
        }
      } else {
        audio.pause();
      }
    });
    audio.addEventListener("play", () => {
      player.classList.add("is-playing");
      play.classList.add("is-playing");
      play.setAttribute("aria-label", "Vorschau pausieren");
    });
    audio.addEventListener("pause", () => {
      player.classList.remove("is-playing");
      play.classList.remove("is-playing");
      play.setAttribute("aria-label", "Vorschau abspielen");
    });
    audio.addEventListener("ended", () => {
      player.classList.remove("is-playing");
      play.classList.remove("is-playing");
      play.setAttribute("aria-label", "Vorschau abspielen");
      try { audio.currentTime = 0; } catch (error) { /* ignore */ }
      updateSeek(0);
      updateTime();
    });
    audio.addEventListener("loadedmetadata", updateTime);
    audio.addEventListener("timeupdate", () => {
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        updateSeek((audio.currentTime / audio.duration) * 100);
      }
      updateTime();
    });
    seek.addEventListener("input", () => {
      if (!Number.isFinite(audio.duration) || audio.duration <= 0) return;
      const percent = Math.max(0, Math.min(100, Number(seek.value) || 0));
      try { audio.currentTime = (percent / 100) * audio.duration; } catch (error) { return; }
      updateSeek(percent);
      updateTime();
    });
  }

  /* ---------- Startup ---------- */

  function init() {
    const input = $("search-input");
    const form = $("search-form");
    const year = $("year");
    if (year) year.textContent = String(new Date().getFullYear());

    setupPlayer();
    setupPreview();
    updateClearButton();
    checkHealth();

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      runSearch(input.value);
    });
    input.addEventListener("input", updateClearButton);
    $("search-clear").addEventListener("click", () => {
      input.value = "";
      updateClearButton();
      input.focus();
    });
    document.querySelectorAll(".chip[data-query]").forEach((chip) => {
      chip.addEventListener("click", () => {
        input.value = chip.dataset.query || "";
        updateClearButton();
        runSearch(input.value);
      });
    });

    $("new-search-btn").addEventListener("click", () => {
      resetSearchView();
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      $("suche").scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
      input.focus({ preventScroll: true });
      input.select();
    });
    $("empty-retry").addEventListener("click", () => runSearch(state.lastQuery || input.value));

    $("dock-close").addEventListener("click", () => {
      const audio = $("dock-audio");
      if (audio) audio.pause();
      setDockOpen(false);
    });
    $("dock-retry").addEventListener("click", () => {
      if (state.lastRequest) startDownload(state.lastRequest);
    });

    document.addEventListener("keydown", (event) => {
      const target = event.target;
      const isTyping = target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable);
      if (event.key === "/" && !isTyping && !event.ctrlKey && !event.metaKey && !event.altKey) {
        event.preventDefault();
        input.focus();
        input.select();
      }
      if (event.key === "Escape" && target === input && input.value) {
        input.value = "";
        updateClearButton();
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
