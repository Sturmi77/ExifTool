// Editor: blättert, prüft und schreibt ohne Neuladen, damit Auswahl und
// Eingaben erhalten bleiben.
const $ = (id) => document.getElementById(id);
const subdir = document.body.dataset.subdir;
const writable = document.body.dataset.writable === "1";
const items = [...document.querySelectorAll("#file-list .file")];
const checks = items.map((item) => item.querySelector(".file-check"));
const APPLY_PORTION = 25;
const PREVIEW_PORTION = 200;

let current = Math.max(0, items.findIndex((item) => item.dataset.name === document.body.dataset.selected));
let currentMeta = {};
let metaRequest = 0;
let photoVersion = 0;
let zoom = null;
let map = null;
let marker = null;
let photoMarker = null;

// ── Meldungen ──────────────────────────────────────────────────────────────
function showMessage(text, { error = false, batch = null } = {}) {
  const box = $("message");
  box.hidden = false;
  box.classList.toggle("message-error", error);
  box.replaceChildren(text);
  if (batch) {
    const button = el("button", { type: "button", className: "button-link small", textContent: "Rückgängig machen" });
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        showMessage(await undoBatch(batch, (n) => { button.textContent = `${n} zurückgesetzt …`; }));
        reportImmich();
      } catch (error) {
        showMessage(error.message, { error: true, batch });
      }
      refreshPhotos();
    });
    box.append(" ", button);
  }
}

// ── Vorschau ───────────────────────────────────────────────────────────────
const LABELS = {
  DateTimeOriginal: "Aufnahmedatum", CreateDate: "Digitalisiert", ModifyDate: "Geändert",
  GPSLatitude: "Breite", GPSLongitude: "Länge", GPSAltitude: "Höhe",
  Make: "Hersteller", Model: "Kamera", LensModel: "Objektiv", FocalLength: "Brennweite",
  Aperture: "Blende", ExposureTime: "Belichtung", ISO: "ISO", ImageSize: "Bildgröße",
  FileSize: "Dateigröße", MIMEType: "Format",
};
const FORMATS = {
  GPSLatitude: (v) => Number(v).toFixed(6),
  GPSLongitude: (v) => Number(v).toFixed(6),
  GPSAltitude: (v) => `${Math.round(v)} m`,
  FocalLength: (v) => `${v} mm`,
  Aperture: (v) => `f/${Number(v).toFixed(1)}`,
  ExposureTime: (v) => (v > 0 && v < 0.5 ? `1/${Math.round(1 / v)} s` : `${v} s`),
  ImageSize: (v) => String(v).replace(" ", " × "),
  FileSize: (v) => `${(v / 1e6).toFixed(1)} MB`,
};

function photoUrl(name, size) {
  const query = new URLSearchParams({ subdir, file: name, size });
  if (photoVersion) query.set("v", photoVersion);
  return `/thumb?${query}`;
}

function photoPosition() {
  const { GPSLatitude: lat, GPSLongitude: lon } = currentMeta;
  return typeof lat === "number" && typeof lon === "number" ? [lat, lon] : null;
}

function renderMeta(meta) {
  $("meta").replaceChildren(...Object.entries(meta)
    .filter(([key]) => key !== "FileName")
    .map(([key, value]) => {
      const text = typeof value === "number" || key === "ImageSize" ? (FORMATS[key]?.(value) ?? value) : value;
      return el("tr", {}, el("th", { textContent: LABELS[key] || key }), el("td", { textContent: text }));
    }));
}

// Bis die Werte da sind, darf nichts vom vorigen Foto übernommen werden.
function clearMeta() {
  currentMeta = {};
  $("meta").classList.add("loading");
  document.querySelectorAll("[data-rotate], #take-gps, #take-date").forEach((b) => { b.disabled = true; });
  showPhotoOnMap();
}

async function loadMeta() {
  const name = items[current].dataset.name;
  const request = ++metaRequest;
  clearMeta();
  let data;
  let failure = null;
  try {
    data = await api(`/api/meta?${new URLSearchParams({ subdir, file: name })}`);
  } catch (error) {
    data = { meta: {}, can_rotate: false };
    failure = error.message;
  }
  if (request !== metaRequest) return; // schon weitergeblättert oder neu geladen
  currentMeta = data.meta;
  $("meta").classList.remove("loading");
  renderMeta(data.meta);
  if (failure) $("meta").append(el("tr", {}, el("td", { className: "error", textContent: failure })));
  document.querySelectorAll("[data-rotate]").forEach((b) => { b.disabled = !data.can_rotate; });
  if (writable) {
    $("take-gps").disabled = !photoPosition();
    $("take-date").disabled = !exifToInput(currentMeta.DateTimeOriginal);
  }
  showPhotoOnMap();
}

function loadImage() {
  const img = $("photo-preview");
  zoom.reset();
  $("preview-missing").hidden = true;
  img.hidden = false;
  img.dataset.size = "800";
  img.src = photoUrl(items[current].dataset.name, 800);
}

function show(index) {
  if (index < 0 || index >= items.length) return;
  items[current].classList.remove("current");
  current = index;
  const item = items[current];
  item.classList.add("current");
  item.scrollIntoView({ block: "nearest" });
  const name = item.dataset.name;
  $("preview-name").textContent = name;
  $("prev").disabled = current === 0;
  $("next").disabled = current === items.length - 1;
  history.replaceState(null, "", `/?${new URLSearchParams({ subdir, selected: name })}`);
  loadImage();
  loadMeta();
}

// Immich liest die geänderten Dateien im Hintergrund neu ein.
async function reportImmich() {
  if (document.body.dataset.immich !== "1") return;
  const note = el("span", { className: "hint", textContent: " Immich wird aktualisiert …" });
  $("message").append(note);
  try {
    let state;
    do {
      await new Promise((resolve) => setTimeout(resolve, 700));
      state = await api("/api/immich/refresh");
    } while (state.pending && note.isConnected);
    if (state.error) note.textContent = ` Immich: ${state.error}`;
    else if (state.updated + state.missing === 0) note.remove();
    else {
      note.textContent = ` Immich liest ${state.updated} Datei(en) neu ein` +
        (state.missing ? `, ${state.missing} dort nicht gefunden.` : ".");
    }
  } catch (error) {
    note.textContent = ` Immich: ${error.message}`;
  }
}

// Nach dem Schreiben Bild, Raster und Werte neu holen.
function refreshPhotos() {
  photoVersion = Date.now();
  loadImage();
  loadMeta();
  loadGridImages();
}

async function rotate(direction) {
  const buttons = [...document.querySelectorAll("[data-rotate]")];
  buttons.forEach((b) => { b.disabled = true; });
  const name = items[current].dataset.name;
  try {
    const result = await api("/rotate", { body: { subdir, file: name, direction } });
    showMessage(`${name} gedreht.`, { batch: result.batch });
    reportImmich();
  } catch (error) {
    showMessage(`Fehler beim Drehen: ${error.message}`, { error: true });
  }
  refreshPhotos();
}

// ── Dateiliste ─────────────────────────────────────────────────────────────
function loadGridImages() {
  if (!$("file-list").classList.contains("grid")) return;
  document.querySelectorAll(".file-thumb").forEach((img) => {
    img.src = img.dataset.src + (photoVersion ? `&v=${photoVersion}` : "");
  });
}

function setGrid(on) {
  $("file-list").classList.toggle("grid", on);
  $("view-toggle").textContent = on ? "Liste" : "Raster";
  $("view-toggle").setAttribute("aria-pressed", String(on));
  localStorage.setItem("view", on ? "grid" : "list");
  loadGridImages();
}

function selectedNames() {
  return items.filter((_, i) => checks[i]?.checked).map((item) => item.dataset.name);
}

function updateSelection() {
  if (!writable) return;
  const count = selectedNames().length;
  const all = $("select-all");
  all.checked = count === items.length;
  all.indeterminate = count > 0 && count < items.length;
  const badge = $("selected-count");
  badge.textContent = count === 0 ? "Keine Dateien ausgewählt"
    : count === 1 ? "1 Datei ausgewählt" : `${count} Dateien ausgewählt`;
  badge.className = `selected-count ${count ? "count-active" : "count-empty"}`;
  $("preview-btn").disabled = count === 0;
}

function initList() {
  let anchor = null;
  $("file-list").addEventListener("click", (event) => {
    const item = event.target.closest(".file");
    if (!item) return;
    const index = items.indexOf(item);
    if (event.target.matches(".file-check")) {
      if (event.shiftKey && anchor !== null) {
        const [from, to] = [Math.min(anchor, index), Math.max(anchor, index)];
        for (let i = from; i <= to; i++) checks[i].checked = event.target.checked;
      }
      anchor = index;
      updateSelection();
    } else if (event.target.closest(".file-link") && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      event.preventDefault();
      show(index);
    }
  });
  $("select-all")?.addEventListener("change", (event) => {
    checks.forEach((check) => { check.checked = event.target.checked; });
    updateSelection();
  });
  $("view-toggle").addEventListener("click", () => setGrid(!$("file-list").classList.contains("grid")));
  setGrid(localStorage.getItem("view") === "grid");

  document.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey || $("review").open) return;
    if (event.target.closest("input:not(.file-check), select, textarea, button, #map")) return;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") show(current + 1);
    else if (event.key === "ArrowLeft" || event.key === "ArrowUp") show(current - 1);
    else if (event.key === " " && writable) {
      checks[current].checked = !checks[current].checked;
      updateSelection();
    } else return;
    event.preventDefault();
  });
}

// ── Eingaben ───────────────────────────────────────────────────────────────
function exifToInput(value) {
  const match = /^(\d{4}):(\d\d):(\d\d) (\d\d:\d\d:\d\d)/.exec(value || "");
  return match && match[1] !== "0000" ? `${match[1]}-${match[2]}-${match[3]}T${match[4]}` : "";
}

function coordinate(id, label) {
  const text = $(id).value.trim().replace(",", ".");
  if (!text) return null;
  const number = Number(text);
  const limit = id === "lat" ? 90 : 180;
  if (!Number.isFinite(number) || Math.abs(number) > limit) throw new Error(`${label} ist ungültig.`);
  return number;
}

function readChange() {
  const mode = $("date-mode").value;
  const change = {
    subdir,
    date_mode: mode,
    keep_date: $("keep-date").checked,
    lat: coordinate("lat", "Breite"),
    lon: coordinate("lon", "Länge"),
    keep_gps: $("keep-gps").checked,
  };
  if (mode === "set") {
    const value = $("dt-picker").value;
    if (!value) throw new Error("Bitte ein gültiges Datum eingeben.");
    const [date, time] = value.split("T");
    change.date = `${date.replaceAll("-", ":")} ${time.length === 5 ? `${time}:00` : time.slice(0, 8)}`;
  }
  if (mode === "shift") {
    const part = (id) => Math.trunc(Number($(id).value) || 0);
    change.shift_seconds = Number($("shift-sign").value) *
      (part("shift-days") * 86400 + part("shift-hours") * 3600 + part("shift-minutes") * 60 + part("shift-seconds"));
  }
  return change;
}

function setDateMode(mode) {
  $("date-mode").value = mode;
  document.querySelectorAll("[data-mode]").forEach((node) => {
    node.hidden = !node.dataset.mode.split(" ").includes(mode);
  });
}

// ── Prüfen und Schreiben ───────────────────────────────────────────────────
const portions = (list, size) =>
  Array.from({ length: Math.ceil(list.length / size) }, (_, i) => list.slice(i * size, (i + 1) * size));
const dateText = (iso) => (iso ? new Date(iso).toLocaleString("de-AT") : "—");
const gpsText = (gps) => (gps ? gps.map((v) => v.toFixed(5)).join(", ") : "—");

async function review(event) {
  event.preventDefault();
  const button = $("preview-btn");
  button.disabled = true;
  button.textContent = "Lese Werte …";
  try {
    const change = readChange();
    const rows = [];
    for (const files of portions(selectedNames(), PREVIEW_PORTION)) {
      rows.push(...(await api("/api/preview", { body: { ...change, files } })).items);
    }
    openReview(change, rows);
  } catch (error) {
    showMessage(error.message, { error: true });
    window.scrollTo({ top: 0 });
  }
  button.textContent = "Änderungen prüfen …";
  updateSelection();
}

function openReview(change, rows) {
  const changed = rows.filter((row) => row.changed);
  $("review-rows").replaceChildren(...rows.map((row) => el(
    "tr", { className: row.changed ? "" : "muted" },
    el("td", { textContent: row.name }),
    el("td", { textContent: dateText(row.old_date) }),
    el("td", { textContent: row.new_date ? dateText(row.new_date) : "unverändert", className: row.new_date ? "value-new" : "muted" }),
    el("td", { textContent: gpsText(row.old_gps) }),
    el("td", { textContent: row.new_gps ? gpsText(row.new_gps) : "unverändert", className: row.new_gps ? "value-new" : "muted" }),
    el("td", { textContent: row.notes.join(", ") }),
  )));
  $("review-summary").textContent =
    `${changed.length} von ${rows.length} Datei(en) werden geändert.`;
  const apply = $("review-apply");
  apply.disabled = changed.length === 0;
  apply.textContent = `${changed.length} Datei(en) schreiben`;
  apply.onclick = () => write(change, changed.map((row) => row.name));
  $("review-cancel").disabled = false;
  $("review-progress").hidden = true;
  $("review").showModal();
}

async function write(change, names) {
  const progress = $("review-progress");
  $("review-apply").disabled = true;
  $("review-cancel").disabled = true;
  Object.assign(progress, { hidden: false, max: names.length, value: 0 });
  let batch = null;
  let changed = 0;
  const errors = [];
  try {
    for (const files of portions(names, APPLY_PORTION)) {
      const result = await api("/api/apply", { body: { ...change, files, batch } });
      batch = result.batch;
      changed += result.changed;
      if (result.error) errors.push(result.error);
      progress.value += files.length;
    }
  } catch (error) {
    errors.push(error.message);
  }
  $("review").close();
  if (errors.length) {
    showMessage(`Fehler: ${changed} von ${names.length} Datei(en) geändert. ${errors[0]}`, { error: true, batch });
  } else {
    showMessage(`${changed} Datei(en) aktualisiert.`, { batch });
  }
  if (changed) reportImmich();
  window.scrollTo({ top: 0 });
  refreshPhotos();
}

// ── Orte und Karte ─────────────────────────────────────────────────────────
function setPosition(lat, lon, zoomLevel) {
  $("lat").value = lat.toFixed(6);
  $("lon").value = lon.toFixed(6);
  syncMarker();
  if (map && zoomLevel) map.setView([lat, lon], zoomLevel);
}

function syncMarker() {
  if (!map) return;
  let position = null;
  try {
    const [lat, lon] = [coordinate("lat", ""), coordinate("lon", "")];
    if (lat !== null && lon !== null) position = [lat, lon];
  } catch { /* noch unvollständig getippt */ }
  if (position) marker.setLatLng(position).addTo(map);
  else marker.remove();
}

function showPhotoOnMap() {
  if (!map) return;
  const position = photoPosition();
  if (!position) {
    photoMarker.remove();
    return;
  }
  photoMarker.setLatLng(position).addTo(map);
  if (!map.hasLayer(marker)) map.setView(position, Math.max(map.getZoom(), 12));
}

function initMap() {
  if (!window.L) {
    $("map").textContent = "Karte nicht verfügbar (keine Internetverbindung?).";
    return;
  }
  map = L.map("map").setView([48.401, 16.168], 10);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap-Mitwirkende",
  }).addTo(map);
  marker = L.marker([48.401, 16.168], { draggable: true });
  photoMarker = L.circleMarker([0, 0], { radius: 7, color: "#b3261e" }).bindTooltip("Angezeigtes Foto");
  map.on("click", (e) => setPosition(e.latlng.lat, e.latlng.wrap().lng));
  marker.on("dragend", () => {
    const { lat, lng } = marker.getLatLng().wrap();
    setPosition(lat, lng);
  });
}

async function searchPlace() {
  const query = $("place-search").value.trim();
  if (!query) return;
  try {
    const [hit] = await api(`https://nominatim.openstreetmap.org/search?${new URLSearchParams({ format: "json", limit: 1, q: query })}`);
    if (!hit) throw new Error("Kein Ort gefunden.");
    setPosition(Number(hit.lat), Number(hit.lon), 14);
  } catch (error) {
    showMessage(`Ortssuche: ${error.message}`, { error: true });
  }
}

function renderPlaces(list, selected = "") {
  $("place-select").replaceChildren(
    el("option", { value: "", textContent: list.length ? "wählen …" : "noch keine gemerkt" }),
    ...list.map((place) => {
      const option = el("option", { value: place.name, textContent: place.name });
      Object.assign(option.dataset, { lat: place.lat, lon: place.lon });
      return option;
    }),
  );
  $("place-select").value = selected;
  $("place-delete").disabled = !selected;
}

function initPlaces() {
  const guard = (action) => async () => {
    try {
      await action();
    } catch (error) {
      showMessage(error.message, { error: true });
    }
  };
  guard(async () => renderPlaces(await api("/api/places")))();
  $("place-select").addEventListener("change", (event) => {
    const option = event.target.selectedOptions[0];
    $("place-delete").disabled = !option.value;
    if (option.value) setPosition(Number(option.dataset.lat), Number(option.dataset.lon), 14);
  });
  $("place-save").addEventListener("click", guard(async () => {
    const name = $("place-name").value.trim();
    const [lat, lon] = [coordinate("lat", "Breite"), coordinate("lon", "Länge")];
    if (!name || lat === null || lon === null) throw new Error("Bitte Position und Namen angeben.");
    renderPlaces(await api("/api/places", { body: { name, lat, lon } }), name);
    $("place-name").value = "";
  }));
  $("place-delete").addEventListener("click", guard(async () => {
    const query = new URLSearchParams({ name: $("place-select").value });
    renderPlaces(await api(`/api/places?${query}`, { method: "DELETE" }));
  }));
}

function initForm() {
  initMap();
  initPlaces();
  setDateMode("none");
  $("date-mode").addEventListener("change", (event) => {
    setDateMode(event.target.value);
    // Dateiname ist ungenauer als ein echtes Aufnahmedatum.
    $("keep-date").checked = event.target.value === "filename";
  });
  $("lat").addEventListener("input", syncMarker);
  $("lon").addEventListener("input", syncMarker);
  $("gps-clear").addEventListener("click", () => {
    $("lat").value = $("lon").value = "";
    syncMarker();
  });
  $("place-search-btn").addEventListener("click", searchPlace);
  for (const [id, button] of [["place-search", "place-search-btn"], ["place-name", "place-save"]]) {
    $(id).addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      $(button).click();
    });
  }
  $("take-gps").addEventListener("click", () => setPosition(...photoPosition(), 14));
  $("take-date").addEventListener("click", () => {
    setDateMode("set");
    $("keep-date").checked = false;
    $("dt-picker").value = exifToInput(currentMeta.DateTimeOriginal);
  });
  $("edit-form").addEventListener("submit", review);
  $("review-cancel").addEventListener("click", () => $("review").close());
  $("review").addEventListener("cancel", (event) => {
    if ($("review-cancel").disabled) event.preventDefault(); // Schreiben läuft
  });
}

if (items.length) {
  const img = $("photo-preview");
  zoom = createZoom($("zoom"), img, $("zoom-reset"), () => {
    if (img.dataset.size === "2400") return;
    img.dataset.size = "2400";
    img.src = photoUrl(items[current].dataset.name, 2400);
  });
  img.addEventListener("error", () => {
    img.hidden = true;
    $("preview-missing").hidden = false;
  });
  $("prev").addEventListener("click", () => show(current - 1));
  $("next").addEventListener("click", () => show(current + 1));
  document.querySelectorAll("[data-rotate]").forEach((button) => {
    button.addEventListener("click", () => rotate(button.dataset.rotate));
  });
  initList();
  if (writable) initForm();
  if (writable && document.body.dataset.gap === "date") {
    setDateMode("filename");
    $("keep-date").checked = true;
  }
  updateSelection();
  show(current);
}
