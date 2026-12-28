// Editor: blättert, prüft und schreibt ohne Neuladen, damit Auswahl und
// Eingaben erhalten bleiben.
const $ = (id) => document.getElementById(id);
const subdir = document.body.dataset.subdir;
const writable = document.body.dataset.writable === "1";
const items = [...document.querySelectorAll("#file-list .file")];
const checks = items.map((item) => item.querySelector(".file-check"));
const itemByName = new Map(items.map((item) => [item.dataset.name, item]));
const APPLY_PORTION = 25;
const PREVIEW_PORTION = 200;
const GAP_PORTION = 50;
const GAPS = { date: ["Ohne Datum", "kein Datum"], gps: ["Ohne Ort", "kein Ort"] };

let current = Math.max(0, items.findIndex((item) => item.dataset.name === document.body.dataset.selected));
let currentMeta = {};
let metaRequest = 0;
let photoVersion = 0;
let zoom = null;
let map = null;
let marker = null;
let photoMarker = null;
let places = [];
let placeName = "";
let nameRequest = 0;
let filter = "";
let gapRequest = 0;
const gaps = new Map(); // Dateiname -> { date, gps, request }
const phone = window.matchMedia("(max-width: 760px)");

// ── Meldungen ──────────────────────────────────────────────────────────────
function showMessage(text, { error = false, batch = null, inImmich = null } = {}) {
  const box = $("message");
  box.hidden = false;
  box.classList.toggle("message-error", error);
  const close = el("button", { type: "button", className: "toast-close", textContent: "Schließen" });
  close.addEventListener("click", () => { box.hidden = true; box.replaceChildren(); });
  box.replaceChildren(el("span", { textContent: text }), close);
  if (batch) {
    const button = el("button", { type: "button", textContent: "Rückgängig machen" });
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        showMessage(await undoBatch(batch, (n) => { button.textContent = `${n} zurückgesetzt …`; }));
        // Nach dem Drehen gibt es keinen Stand zum Abwarten, nur einen Hinweis.
        if (inImmich === null) reportImmich();
        else if (inImmich) noteFaces();
      } catch (error) {
        showMessage(error.message, { error: true, batch, inImmich });
      }
      refreshPhotos();
      loadGaps();
      loadFolderMarks();
    });
    box.append(button);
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
  // 0/0 schreiben Kameras ohne GPS-Empfang.
  return typeof lat === "number" && typeof lon === "number" && (lat || lon) ? [lat, lon] : null;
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
  $("photo-facts").classList.add("loading");
  document.querySelectorAll("[data-rotate], #take-gps, #take-date").forEach((b) => { b.disabled = true; });
  showPhotoOnMap();
}

function renderFacts(failure) {
  const date = exifToInput(currentMeta.DateTimeOriginal) || exifToInput(currentMeta.CreateDate);
  const position = photoPosition();
  $("photo-facts").textContent = failure ? "Werte nicht lesbar"
    : `${date ? dateText(date) : "Kein Aufnahmedatum"} · ${position ? gpsText(position) : "kein Ort"}`;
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
  $("photo-facts").classList.remove("loading");
  renderFacts(failure);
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
  const size = isLarge() ? 2400 : 800;
  img.dataset.size = size;
  img.src = photoUrl(items[current].dataset.name, size);
}

function loadLargeImage() {
  const img = $("photo-preview");
  if (img.dataset.size === "2400") return;
  img.dataset.size = "2400";
  img.src = photoUrl(items[current].dataset.name, 2400);
}

const isLarge = () => $("photo").classList.contains("large");

function setLarge(on) {
  $("photo").classList.toggle("large", on);
  const button = $("large");
  button.setAttribute("aria-pressed", String(on));
  button.title = on ? "Großansicht schließen" : "Groß ansehen";
  button.setAttribute("aria-label", button.title);
  zoom.reset();
  if (on) loadLargeImage();
}

// Auf dem Handy liegen Foto und Eingaben in einem eigenen Blatt.
function openSheet(on) {
  const toggle = $("sheet-toggle");
  toggle.dataset.label ??= toggle.textContent;
  $("insp").classList.toggle("open", on);
  toggle.textContent = on ? "Zurück" : toggle.dataset.label;
  toggle.setAttribute("aria-expanded", String(on));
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
  updateSteps();
  history.replaceState(null, "", `/?${new URLSearchParams({ subdir, selected: name })}`);
  loadImage();
  loadMeta();
  showNameDate();
}

const isShown = (index) => !items[index].hidden;

// Nächstes sichtbares Foto in dieser Richtung, sonst -1.
function neighbour(step) {
  let index = current + step;
  while (index >= 0 && index < items.length && !isShown(index)) index += step;
  return index < items.length ? index : -1;
}

function updateSteps() {
  $("prev").disabled = neighbour(-1) < 0;
  $("next").disabled = neighbour(1) < 0;
}

// ── Lücken ─────────────────────────────────────────────────────────────────
// Portionen, damit große Ordner die übrigen Abfragen nicht aufhalten. Eine
// gescheiterte Portion wird wiederholt und dann übersprungen.
async function loadGaps(names = items.map((item) => item.dataset.name)) {
  const request = ++gapRequest;
  // Eine neuere Abfrage nach dem Schreiben hat Vorrang.
  const store = (name, gap) => {
    if (gaps.get(name).request === request) gaps.set(name, { ...gap, request });
  };
  names.forEach((name) => gaps.set(name, { ...gaps.get(name), request }));
  let done = 0;
  let failures = 0;
  for (const files of portions(names, GAP_PORTION)) {
    const found = new Map();
    // Nach drei Ausfällen in Folge ist der Server weg, nicht nur eine Datei.
    if (failures < 3) {
      try {
        (await fetchGaps(files)).forEach((gap) => found.set(gap.name, gap));
        failures = 0;
      } catch {
        failures++;
      }
    }
    files.forEach((name) => {
      const gap = found.get(name);
      store(name, gap ? { date: gap.date, gps: gap.gps } : { failed: true });
    });
    renderFlags(files);
    done += files.length;
    if (names.length > GAP_PORTION) renderNote(`${done} von ${names.length} gelesen …`);
  }
  if (items.every((item) => gaps.get(item.dataset.name).failed)) filter = "";
  renderFilters();
  applyFilter();
}

async function fetchGaps(files) {
  const request = () => api("/api/gaps", { body: { subdir, files }, signal: AbortSignal.timeout(120000) });
  try {
    return (await request()).items;
  } catch {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return (await request()).items;
  }
}

function renderFlags(names) {
  names.forEach((name) => {
    const gap = gaps.get(name);
    itemByName.get(name).querySelector(".flags").replaceChildren(...Object.entries(GAPS)
      .filter(([key]) => gap[key])
      .map(([key, [, text]]) => el("span", { className: "badge", title: text },
        $(`flag-${key}`).content.cloneNode(true), el("b", { textContent: text }))));
    const missing = Object.entries(GAPS).filter(([key]) => gap[key]).map(([, [, text]]) => text);
    itemByName.get(name).querySelector(".file-link").title = [name, missing.join(", ")].filter(Boolean).join(": ");
  });
}

function renderFilters() {
  document.querySelectorAll("[data-filter]").forEach((button) => {
    const key = button.dataset.filter;
    if (!key) return;
    const count = [...gaps.values()].filter((gap) => gap[key]).length;
    button.querySelector("span").textContent = `${GAPS[key][0]} ${count}`;
    button.disabled = count === 0 && filter !== key;
  });
}

function renderNote(progress = "") {
  const failed = [...gaps.values()].filter((gap) => gap.failed).length;
  const empty = items.every((item) => item.hidden);
  $("filter-note").textContent = progress
    || (failed ? `${failed} ${failed === 1 ? "Foto" : "Fotos"} nicht gelesen.` : "")
    || (empty ? "Hier fehlt nichts mehr." : "");
  $("filter-retry").hidden = Boolean(progress) || !failed;
}

// Ausgeblendete Fotos werden abgewählt, damit nichts Unsichtbares geschrieben wird.
function applyFilter() {
  document.querySelectorAll("[data-filter]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.filter === filter));
  });
  items.forEach((item, i) => {
    item.hidden = Boolean(filter) && !gaps.get(item.dataset.name)?.[filter];
    if (item.hidden && checks[i]) checks[i].checked = false;
  });
  updateSelection();
  updateSteps();
  renderNote();
  if (!isShown(current)) show(neighbour(1) >= 0 ? neighbour(1) : neighbour(-1));
}

function initFilters() {
  $("filters").addEventListener("click", (event) => {
    const button = event.target.closest("[data-filter]");
    if (!button) return;
    filter = button.dataset.filter;
    renderFilters();
    applyFilter();
  });
  $("filter-retry").addEventListener("click", () => {
    $("filter-retry").hidden = true;
    loadGaps(items.map((item) => item.dataset.name).filter((name) => gaps.get(name).failed));
  });
}

// ── Ordner mit offenen Lücken ──────────────────────────────────────────────
async function loadFolderMarks() {
  let folders;
  try {
    ({ folders } = await api(`/api/folders?${new URLSearchParams({ subdir })}`));
  } catch {
    return; // nur ein Hinweis, die Ordner bleiben benutzbar
  }
  const scanned = Object.values(folders).some(Boolean);
  $("marks-note").hidden = scanned;
  document.querySelectorAll(".marks").forEach((marks) => {
    const gap = folders[marks.dataset.folder];
    const link = marks.closest("a");
    const label = link.querySelector("span").textContent;
    const parts = Object.entries(GAPS)
      .filter(([key]) => gap?.[key])
      .map(([key, [text]]) => `${gap[key].toLocaleString("de-DE")} ${text.replace("Ohne", "ohne")}`);
    marks.querySelectorAll("[data-gap]").forEach((mark) => {
      const count = gap?.[mark.dataset.gap] || 0;
      mark.hidden = !count;
      mark.querySelector("b").textContent = count.toLocaleString("de-DE");
    });
    const unknown = scanned && !gap;
    marks.classList.toggle("unknown", unknown);
    marks.hidden = !parts.length && !unknown;
    link.title = unknown ? `${label}: noch nicht gescannt` : [label, parts.join(", ")].filter(Boolean).join(": ");
  });
}

async function openNextFolder(gap) {
  try {
    const { folder } = await api(`/api/folders/next?${new URLSearchParams({ subdir, gap })}`);
    if (folder !== null) window.location.href = `/?${new URLSearchParams({ subdir: folder, ...(gap && { gap }) })}`;
    else showMessage("Kein weiterer Ordner mit Lücken. Neue Fotos findet ein Scan im Lückenfinder.");
  } catch (error) {
    showMessage(error.message, { error: true });
  }
}

// Immich liest die geänderten Dateien im Hintergrund neu ein.
async function reportImmich() {
  if (document.body.dataset.immich !== "1") return;
  const note = el("span", { textContent: "Immich wird aktualisiert …" });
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

function noteFaces() {
  $("message").append(el("span", { textContent: " Immich erneuert Vorschau und Gesichter im Hintergrund." }));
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
    showMessage(`${name} gedreht.`, { batch: result.batch, inImmich: result.immich });
    if (result.immich) noteFaces();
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
  localStorage.setItem("editor-view", on ? "grid" : "list");
  loadGridImages();
}

function selectedNames() {
  return items.filter((_, i) => checks[i]?.checked).map((item) => item.dataset.name);
}

function updateSelection() {
  if (!writable) return;
  const count = selectedNames().length;
  const all = $("select-all");
  const shown = items.filter((item) => !item.hidden).length;
  all.checked = count > 0 && count === shown;
  all.indeterminate = count > 0 && count < shown;
  all.disabled = shown === 0;
  const badge = $("selected-count");
  badge.textContent = count === 0 ? "Nichts ausgewählt"
    : count === 1 ? "1 Foto ausgewählt" : `${count} Fotos ausgewählt`;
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
        for (let i = from; i <= to; i++) if (isShown(i)) checks[i].checked = event.target.checked;
      }
      anchor = index;
      updateSelection();
    } else if (event.target.closest(".file-link") && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      event.preventDefault();
      show(index);
      if (phone.matches) openSheet(true);
    }
  });
  $("select-all")?.addEventListener("change", (event) => {
    checks.forEach((check, i) => { check.checked = event.target.checked && isShown(i); });
    updateSelection();
  });
  $("view-toggle").addEventListener("click", () => setGrid(!$("file-list").classList.contains("grid")));
  setGrid(localStorage.getItem("editor-view") !== "list");

  document.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey || $("review").open) return;
    if (event.key === "Escape" && isLarge()) {
      setLarge(false);
      return;
    }
    if (event.target.closest("input:not(.file-check), select, textarea, #map")) return;
    if (event.key === " " && event.target.closest("button, summary")) return;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") show(neighbour(1));
    else if (event.key === "ArrowLeft" || event.key === "ArrowUp") show(neighbour(-1));
    else if (event.key === " " && writable && isShown(current)) {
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

const dateMode = () => document.querySelector("[name=date-mode]:checked").value;

function readChange() {
  const mode = dateMode();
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
  document.querySelector(`[name=date-mode][value=${mode}]`).checked = true;
  document.querySelectorAll("[data-mode]").forEach((node) => {
    node.hidden = !node.dataset.mode.split(" ").includes(mode);
  });
  showNameDate();
}

// Zeigt am angezeigten Foto, was "Aus Name" bewirken würde.
async function showNameDate() {
  const request = ++nameRequest;
  if (!writable || dateMode() !== "filename") return;
  $("name-date").textContent = "…";
  let text;
  try {
    const body = { subdir, files: [items[current].dataset.name], date_mode: "filename", keep_date: $("keep-date").checked };
    const [row] = (await api("/api/preview", { body })).items;
    const notes = row.notes.join(", ");
    if (!row.new_date) text = `Dieses Foto: ${notes}.`;
    else text = `Dieses Foto bekommt ${dateText(row.new_date)}${notes && ` (${notes})`}.`;
  } catch (error) {
    text = error.message;
  }
  if (request === nameRequest) $("name-date").textContent = text;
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
  }
  button.textContent = "Änderungen prüfen";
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
  openSheet(false);
  refreshPhotos();
  loadGaps(names);
  loadFolderMarks();
  showNameDate();
}

// ── Orte und Karte ─────────────────────────────────────────────────────────
function setPosition(lat, lon, zoomLevel, name = "") {
  placeName = name;
  $("lat").value = lat.toFixed(6);
  $("lon").value = lon.toFixed(6);
  syncMarker();
  if (map && zoomLevel) map.setView([lat, lon], zoomLevel);
}

function syncMarker() {
  let position = null;
  try {
    const [lat, lon] = [coordinate("lat", ""), coordinate("lon", "")];
    if (lat !== null && lon !== null) position = [lat, lon];
  } catch { /* noch unvollständig getippt */ }
  $("place-new").hidden = !position || Boolean(placeName);
  renderPlaces();
  if (!map) return;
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
  // Auf dem Handy ist die Karte beim Laden noch ausgeblendet.
  new ResizeObserver(() => map.invalidateSize()).observe($("map"));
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

// "48.2, 16.3", "48,2 16,3" oder "48,2; 16,3", aber nicht das einzelne "48,2".
function parseCoordinates(text) {
  const match = /^(-?\d+(?:[.,]\d+)?)(?:\s*;\s*|,?\s+)(-?\d+(?:[.,]\d+)?)$/.exec(text)
    || /^(-?\d+\.\d+),(-?\d+\.\d+)$/.exec(text);
  if (!match) return null;
  const [lat, lon] = match.slice(1).map((part) => Number(part.replace(",", ".")));
  return Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? [lat, lon] : null;
}

async function searchPlace() {
  const query = $("place-search").value.trim();
  if (!query) return;
  const typed = parseCoordinates(query);
  if (typed) {
    setPosition(...typed, 14);
    return;
  }
  try {
    const [hit] = await api(`https://nominatim.openstreetmap.org/search?${new URLSearchParams({ format: "json", limit: 1, q: query })}`);
    if (!hit) throw new Error("Kein Ort gefunden.");
    setPosition(Number(hit.lat), Number(hit.lon), 14);
  } catch (error) {
    showMessage(`Ortssuche: ${error.message}`, { error: true });
  }
}

function renderPlaces() {
  const chips = places.map((place) => {
    const chip = el("button", { type: "button", textContent: place.name });
    chip.setAttribute("aria-pressed", String(place.name === placeName));
    chip.addEventListener("click", () => setPosition(place.lat, place.lon, 14, place.name));
    return chip;
  });
  if (placeName) {
    const remove = el("button", { type: "button", className: "link", textContent: `„${placeName}“ löschen` });
    remove.addEventListener("click", guarded(async () => {
      places = await api(`/api/places?${new URLSearchParams({ name: placeName })}`, { method: "DELETE" });
      placeName = "";
      syncMarker();
    }));
    chips.push(remove);
  }
  $("places").replaceChildren(...chips);
}

const guarded = (action) => async () => {
  try {
    await action();
  } catch (error) {
    showMessage(error.message, { error: true });
  }
};

function initPlaces() {
  guarded(async () => {
    places = await api("/api/places");
    renderPlaces();
  })();
  $("place-save").addEventListener("click", guarded(async () => {
    const name = $("place-name").value.trim();
    const [lat, lon] = [coordinate("lat", "Breite"), coordinate("lon", "Länge")];
    if (!name || lat === null || lon === null) throw new Error("Bitte Position und Namen angeben.");
    places = await api("/api/places", { body: { name, lat, lon } });
    placeName = name;
    $("place-name").value = "";
    syncMarker();
  }));
}

function initForm() {
  initMap();
  initPlaces();
  setDateMode("none");
  document.querySelectorAll("[name=date-mode]").forEach((radio) => {
    radio.addEventListener("change", () => {
      // Dateiname ist ungenauer als ein echtes Aufnahmedatum.
      $("keep-date").checked = radio.value === "filename";
      setDateMode(radio.value);
    });
  });
  $("keep-date").addEventListener("change", showNameDate);
  const typedPosition = () => {
    placeName = "";
    syncMarker();
  };
  $("lat").addEventListener("input", typedPosition);
  $("lon").addEventListener("input", typedPosition);
  $("gps-clear").addEventListener("click", () => {
    $("lat").value = $("lon").value = "";
    typedPosition();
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
    $("keep-date").checked = false;
    setDateMode("set");
    $("dt-picker").value = exifToInput(currentMeta.DateTimeOriginal);
  });
  $("edit-form").addEventListener("submit", review);
  $("review-cancel").addEventListener("click", () => $("review").close());
  $("review").addEventListener("cancel", (event) => {
    if ($("review-cancel").disabled) event.preventDefault(); // Schreiben läuft
  });
}

document.querySelectorAll("[data-next]").forEach((button) => {
  // Im Editor gilt der gewählte Filter.
  button.addEventListener("click", () => openNextFolder(button.dataset.next || filter));
});
if (items.length) {
  const img = $("photo-preview");
  zoom = createZoom($("zoom"), img, $("zoom-reset"), loadLargeImage);
  $("large").addEventListener("click", () => setLarge(!isLarge()));
  $("zoom").addEventListener("click", () => {
    if (!isLarge() && !$("zoom").classList.contains("zoomed")) setLarge(true);
  });
  $("sheet-toggle").addEventListener("click", () => openSheet(!$("insp").classList.contains("open")));
  img.addEventListener("error", () => {
    img.hidden = true;
    $("preview-missing").hidden = false;
  });
  $("prev").addEventListener("click", () => show(neighbour(-1)));
  $("next").addEventListener("click", () => show(neighbour(1)));
  document.querySelectorAll("[data-rotate]").forEach((button) => {
    button.addEventListener("click", () => rotate(button.dataset.rotate));
  });
  initList();
  if (writable) initForm();
  if (writable && document.body.dataset.gap === "date") {
    $("keep-date").checked = true;
    setDateMode("filename");
  }
  initFilters();
  updateSelection();
  show(current);
  // Aus dem Import kommend gleich nur die betroffenen Fotos zeigen.
  filter = document.body.dataset.gap;
  loadGaps();
}
loadFolderMarks();
