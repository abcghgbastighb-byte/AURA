/* AURA song page — analysis, mix suggestions and downloads in any format */
(() => {
  "use strict";

  const FORMATS = [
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
  const DEFAULT_FORMAT = "mp3:320";
  const KEY_NAMES = { C: "C", "C#": "C#", D: "D", "D#": "D#", E: "E", F: "F", "F#": "F#", G: "G", "G#": "G#", A: "A", "A#": "A#", B: "B" };
  const ICON_DOWNLOAD = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5M5 19h14"/></svg>';
  const ICON_CLOCK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>';
  const ICON_EYE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6Z"/><circle cx="12" cy="12" r="2.6"/></svg>';

  const compactDE = new Intl.NumberFormat("de-DE", { notation: "compact", maximumFractionDigits: 1 });
  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  }

  function fmtDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const minutes = Math.floor(total / 60);
    const secs = total % 60;
    return `${minutes}:${String(secs).padStart(2, "0")}`;
  }

  function fmtViews(views) {
    if (views === null || views === undefined) return "";
    return `${compactDE.format(Number(views))} Aufrufe`;
  }

  function keyLabel(key) {
    if (!key) return "–";
    const name = key.name ? String(key.name) : "";
    const tonic = KEY_NAMES[key.tonic] || key.tonic || "";
    const mode = key.mode === "minor" ? "Moll" : key.mode === "major" ? "Dur" : "";
    return name || [tonic, mode].filter(Boolean).join(" ") || "–";
  }

  function fmtOptions(selected) {
    return FORMATS.map((item) => `<option value="${item.value}"${item.value === selected ? " selected" : ""}>${escapeHtml(item.label)}</option>`).join("");
  }

  function trackOf(item) {
    return item.track || item.title || "Unbekannter Titel";
  }

  function artistOf(item) {
    return item.artist || item.channel || "Unbekannter Künstler";
  }

  function triggerSave(url, fileName) {
    try {
      const link = document.createElement("a");
      link.href = url;
      if (fileName) link.download = fileName;
      document.body.appendChild(link);
      link.click();
      link.remove();
    } catch (error) { /* ignore */ }
  }

  const app = $("song-app");
  const videoId = app ? app.dataset.videoId : "";

  const state = {
    record: null,
    mix: null, mixing: false, mixError: "", mixJobId: null, mixTimer: null, mixStage: "", mixProgress: 0,
    formats: {},
    downloads: [],
    dlSeq: 0,
  };

  /* ---------- Head ---------- */

  function showError(message) {
    const loading = $("song-loading");
    if (loading) loading.hidden = true;
    $("song-error").hidden = false;
    $("song-error-text").textContent = message || "Der Song konnte nicht geladen werden.";
  }

  function renderHead() {
    const record = state.record;
    const head = $("song-head");
    if (!record || !head) return;
    const an = record.analysis || {};
    const key = an.key || {};
    const bpm = Math.round(Number(an.bpm) || 0);
    const track = trackOf(record);
    const artist = artistOf(record);
    const stats = [];
    if (record.duration) stats.push(`<span>${ICON_CLOCK}${fmtDuration(record.duration)}</span>`);
    if (record.views !== null && record.views !== undefined) stats.push(`<span>${ICON_EYE}${fmtViews(record.views)}</span>`);
    head.innerHTML = `
      <div class="song__cover">
        <img src="${escapeHtml(record.thumbnail)}" alt="Cover von ${escapeHtml(track)}" loading="eager" onerror="this.classList.add('is-broken')">
      </div>
      <div class="song__info">
        <span class="section-kicker">Song</span>
        <h1 class="song__title">${escapeHtml(track)}</h1>
        <p class="song__artist">${escapeHtml(artist)}${record.channel ? ` <span>· ${escapeHtml(record.channel)}</span>` : ""}</p>
        ${stats.length ? `<div class="match__stats">${stats.join("")}</div>` : ""}
        <div class="dj-stats song__stats">
          <div class="dj-stat">
            <span class="dj-stat__label">BPM</span>
            <b class="dj-stat__value">${bpm || "–"}</b>
            <span class="dj-stat__hint">Schläge pro Minute</span>
          </div>
          <div class="dj-stat">
            <span class="dj-stat__label">Tonart</span>
            <b class="dj-stat__value">${escapeHtml(key.camelot || "–")}</b>
            <span class="dj-stat__hint">${escapeHtml(keyLabel(key))}${key.camelot ? ` · Camelot ${escapeHtml(key.camelot)}` : ""}</span>
          </div>
          <div class="dj-stat">
            <span class="dj-stat__label">Genre</span>
            <b class="dj-stat__value dj-stat__value--sm">${escapeHtml(record.genre || "Unbekannt")}</b>
            <span class="dj-stat__hint">aus Titel und Tags geschätzt</span>
          </div>
        </div>
      </div>
    `;
  }

  /* ---------- Downloads ---------- */

  function renderDownloads() {
    const box = $("song-downloads");
    if (!box) return;
    if (!state.downloads.length) {
      box.innerHTML = `<p class="dj-status">Noch kein Download gestartet. Wähle ein Format und klicke auf „Herunterladen“.</p>`;
      return;
    }
    box.innerHTML = state.downloads.map((row) => {
      const pct = Math.max(0, Math.min(100, Number(row.progress) || 0));
      let foot;
      let bar = "";
      if (row.status === "done") {
        foot = `<span class="dj-status">Fertig${row.fileName ? `: ${escapeHtml(row.fileName)}` : ""}</span><a class="ghost-btn dl-save" href="${escapeHtml(row.url)}" download>Nochmal speichern</a>`;
      } else if (row.status === "error") {
        foot = `<span class="dj-status dj-status--error">${escapeHtml(row.error || "Der Download ist fehlgeschlagen.")}</span>`;
      } else {
        foot = `<span class="dj-status">${escapeHtml(row.stage || "Wird vorbereitet …")}</span><b>${Math.round(pct)} %</b>`;
        bar = `<div class="dj-progress__track"><span style="width:${pct}%"></span></div>`;
      }
      return `
        <div class="dl-row">
          <div class="dl-row__head"><b>${escapeHtml(row.title)}</b><span>${escapeHtml(row.formatLabel)}</span></div>
          ${bar}
          <div class="dl-row__foot">${foot}</div>
        </div>
      `;
    }).join("");
  }

  async function startDownload(candidate, fmtValue) {
    if (!candidate || !candidate.id) return;
    const choice = FORMATS.find((item) => item.value === fmtValue) || FORMATS[0];
    const row = {
      key: ++state.dlSeq, id: "", title: trackOf(candidate), formatLabel: choice.label,
      status: "queued", progress: 0, stage: "Download wird gestartet …", url: "", fileName: "", error: "",
    };
    state.downloads.unshift(row);
    renderDownloads();
    try {
      const response = await fetch("/api/download", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ video_id: candidate.id, format: choice.format, quality: choice.quality }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.id) throw new Error(data.error || "Der Download konnte nicht gestartet werden.");
      row.id = data.id;
      row.status = data.status || "queued";
      row.stage = data.stage || row.stage;
      renderDownloads();
      pollDownload(row);
    } catch (error) {
      row.status = "error";
      row.error = (error && error.message) || "Der Download konnte nicht gestartet werden.";
      renderDownloads();
    }
  }

  async function pollDownload(row) {
    try {
      const response = await fetch(`/api/job/${encodeURIComponent(row.id)}`, { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || "Der Download ist fehlgeschlagen.");
      row.status = data.status || row.status;
      row.stage = data.stage || row.stage;
      row.progress = Number(data.progress) || row.progress;
      if (data.status === "done") {
        row.status = "done";
        row.progress = 100;
        row.url = data.download_url || "";
        row.fileName = data.file_name || "";
        renderDownloads();
        if (row.url) triggerSave(row.url, row.fileName);
        return;
      }
      if (data.status === "error") throw new Error(data.error || "Der Download ist fehlgeschlagen.");
      renderDownloads();
      window.setTimeout(() => pollDownload(row), 900);
    } catch (error) {
      row.status = "error";
      row.error = (error && error.message) || "Der Download ist fehlgeschlagen.";
      renderDownloads();
    }
  }

  /* ---------- Mix suggestions ---------- */

  function renderMix() {
    const body = $("song-mix-body");
    const button = $("song-mix-btn");
    if (!body) return;
    if (button) {
      button.disabled = state.mixing;
      button.textContent = state.mixing ? "Suche Mix-Partner …" : (state.mix ? "Neu suchen" : "Mix-Vorschläge finden");
    }

    let html = "";
    if (state.mixing) {
      const pct = Math.max(0, Math.min(100, Number(state.mixProgress) || 0));
      html += `
        <div class="dj-progress">
          <div class="dj-progress__head"><span>${escapeHtml(state.mixStage || "Suche ähnliche Songs …")}</span><b>${Math.round(pct)} %</b></div>
          <div class="dj-progress__track"><span style="width:${pct}%"></span></div>
        </div>
      `;
    } else if (state.mixError) {
      html += `<p class="dj-status dj-status--error">${escapeHtml(state.mixError)}</p>`;
    }

    if (state.mix && !state.mixing) {
      const results = state.mix.results || [];
      if (!results.length) {
        html += `<p class="dj-status">${escapeHtml(state.mix.message || "Keine passenden Songs für einen Mix gefunden.")}</p>`;
      } else {
        html += `<div class="dj-mix-grid">`;
        results.forEach((item, index) => {
          const key = item.key || {};
          const bpm = Math.round(Number(item.bpm) || 0);
          const reasons = (item.mix && item.mix.reasons) || [];
          const selected = state.formats[item.id] || DEFAULT_FORMAT;
          const songUrl = `/song/${encodeURIComponent(item.id)}`;
          html += `
            <article class="dj-mix-card">
              <a class="dj-mix-card__media" href="${songUrl}" target="_blank" rel="noopener" title="In neuem Tab öffnen" aria-label="${escapeHtml(trackOf(item))} in neuem Tab öffnen">
                <img src="${escapeHtml(item.thumbnail)}" alt="Cover von ${escapeHtml(trackOf(item))}" loading="lazy" onerror="this.classList.add('is-broken')">
                <span class="dj-mix-card__score" title="Mix-Passung"><b>${Number(item.mix && item.mix.score) || 0}</b><small>Punkte</small></span>
                <span class="dj-mix-card__open">Im Tab öffnen ↗</span>
              </a>
              <div class="dj-mix-card__body">
                <a class="dj-mix-card__title" href="${songUrl}" target="_blank" rel="noopener">${escapeHtml(trackOf(item))}</a>
                <span class="dj-mix-card__artist">${escapeHtml(artistOf(item))}</span>
                <div class="dj-mix-card__tags">
                  <span class="badge">${bpm || "–"} BPM</span>
                  <span class="badge badge--accent">${escapeHtml(key.camelot || "–")}${key.name ? " · " + escapeHtml(keyLabel(key)) : ""}</span>
                  ${item.genre ? `<span class="badge">${escapeHtml(item.genre)}</span>` : ""}
                </div>
                ${reasons.length ? `<p class="dj-mix-card__why">${escapeHtml(reasons.join(" · "))}</p>` : ""}
                <div class="dj-mix-card__load">
                  <select class="dj-select" data-mix-format="${index}" aria-label="Format für ${escapeHtml(trackOf(item))} wählen">${fmtOptions(selected)}</select>
                  <button class="btn btn--primary dj-load-btn" type="button" data-mix-load="${index}">Laden${ICON_DOWNLOAD}</button>
                </div>
              </div>
            </article>
          `;
        });
        html += `</div>`;
        html += `<p class="dj-hint">Tipp: Cover oder Titel mit der mittleren Maustaste anklicken, um den Song in einem eigenen Tab zu öffnen.</p>`;
      }
    }

    body.innerHTML = html;

    body.querySelectorAll("[data-mix-format]").forEach((select) => {
      select.addEventListener("change", () => {
        const items = (state.mix && state.mix.results) || [];
        const pick = items[Number(select.dataset.mixFormat)];
        if (pick) state.formats[pick.id] = select.value;
      });
    });
    body.querySelectorAll("[data-mix-load]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const items = (state.mix && state.mix.results) || [];
        const pick = items[Number(btn.dataset.mixLoad)];
        const select = body.querySelector(`[data-mix-format="${btn.dataset.mixLoad}"]`);
        if (pick) startDownload(pick, select ? select.value : DEFAULT_FORMAT);
      });
    });
  }

  async function runMix() {
    if (state.mixing) return;
    if (state.mixTimer) { window.clearTimeout(state.mixTimer); state.mixTimer = null; }
    state.mixing = true;
    state.mixError = "";
    state.mix = null;
    state.mixStage = "Analyse wird vorbereitet …";
    state.mixProgress = 0;
    state.mixJobId = null;
    renderMix();
    try {
      const response = await fetch("/api/mix", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ video_id: videoId }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.id) throw new Error(data.error || "Die Mix-Suche konnte nicht gestartet werden.");
      state.mixJobId = data.id;
      state.mixStage = data.stage || state.mixStage;
      state.mixProgress = Number(data.progress) || 0;
      renderMix();
      pollMix(data.id);
    } catch (error) {
      state.mixing = false;
      state.mixError = (error && error.message) || "Die Mix-Suche konnte nicht gestartet werden.";
      renderMix();
    }
  }

  async function pollMix(jobId) {
    if (state.mixJobId !== jobId) return;
    try {
      const response = await fetch(`/api/mix/${encodeURIComponent(jobId)}`, { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (state.mixJobId !== jobId) return;
      if (!response.ok) throw new Error(data.error || "Die Analyse ist fehlgeschlagen.");
      state.mixStage = data.stage || state.mixStage;
      state.mixProgress = Number(data.progress) || state.mixProgress;
      if (data.status === "done") {
        state.mixing = false;
        state.mix = data;
        state.mixJobId = null;
        renderMix();
        return;
      }
      if (data.status === "error") throw new Error(data.error || "Die Analyse ist fehlgeschlagen.");
      renderMix();
      state.mixTimer = window.setTimeout(() => pollMix(jobId), 1200);
    } catch (error) {
      if (state.mixJobId !== jobId) return;
      state.mixing = false;
      state.mixJobId = null;
      state.mixError = (error && error.message) || "Die Analyse ist fehlgeschlagen.";
      renderMix();
    }
  }

  /* ---------- Startup ---------- */

  async function init() {
    if (!app) return;
    renderDownloads();
    renderMix();
    if (!/^[A-Za-z0-9_-]{11}$/.test(videoId)) {
      showError("Dieser Song-Link ist ungültig.");
      return;
    }
    $("song-mix-btn").addEventListener("click", runMix);
    try {
      const response = await fetch("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ video_id: videoId }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || "Die Analyse ist fehlgeschlagen.");
      state.record = data;
      $("song-loading").hidden = true;
      $("song-content").hidden = false;
      renderHead();
      document.title = `${trackOf(data)} — AURA`;
      const select = $("song-format");
      select.innerHTML = fmtOptions(state.formats[videoId] || DEFAULT_FORMAT);
      select.value = state.formats[videoId] || DEFAULT_FORMAT;
      select.addEventListener("change", () => { state.formats[videoId] = select.value; });
      $("song-download-btn").addEventListener("click", () => startDownload(state.record, select.value));
    } catch (error) {
      showError((error && error.message) || "Der Song konnte nicht geladen werden.");
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
