// Drehung prüfen: Lauf starten und verfolgen, Vorschläge annehmen oder verwerfen.
const $ = (id) => document.getElementById(id);
const TURN_PORTION = 10;
const KEEP_PORTION = 100; // der Server nimmt höchstens 200 Dateien je Anfrage
const { checked, folder } = $("check-bar").dataset;
const photos = (n) => (n === 1 ? "1 Foto" : `${count(n)} Fotos`);

let shownFound; // Vorschläge des Laufs beim Laden der Seite

// ── Prüflauf ───────────────────────────────────────────────────────────────
function describe(job) {
  const scope = job.folder_label ? ` (nur ${job.folder_label})` : "";
  const found = job.open === 1 ? "1 Vorschlag offen" : `${count(job.open)} Vorschläge offen`;
  if (job.running) {
    if (job.phase !== "check") return `Suche Fotos …${scope}`;
    const eta = job.eta_seconds ? `, noch etwa ${duration(job.eta_seconds)}` : "";
    return `${count(job.done)} von ${count(job.total)} geprüft${eta}, ${found}${scope}`;
  }
  if (job.phase === "done") {
    const failed = job.failed ? `, ${photos(job.failed)} nicht lesbar` : "";
    return job.total ? `Fertig: ${photos(job.total)} geprüft, ${found}${failed}${scope}` : `Fertig: keine neuen Fotos${scope}`;
  }
  if (job.phase === "cancelled") return `Abgebrochen nach ${count(job.done)} von ${count(job.total)} Fotos${scope}`;
  if (job.phase === "error") return `Prüfung fehlgeschlagen${scope}`;
  return Number(checked) ? `${photos(Number(checked))} bisher geprüft` : "Noch nichts geprüft";
}

function showError(text) {
  $("check-error").textContent = text || "";
  $("check-error").hidden = !text;
}

function render(job) {
  $("check-label").textContent = describe(job);
  const progress = $("check-progress");
  progress.hidden = !job.running;
  if (job.total) Object.assign(progress, { max: job.total, value: job.done });
  else progress.removeAttribute("value");
  $("check-cancel").hidden = !job.running;
  // Der Lauf dauert lange, erste Vorschläge lassen sich schon erledigen.
  shownFound ??= job.found;
  $("check-show").hidden = !job.running || job.found <= shownFound;
  $("check-start").disabled = job.running;
  showError(job.running ? "" : job.error);
}

async function poll() {
  watchJobs();
  let job;
  do {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    try {
      job = await api("/api/rotation");
      render(job);
    } catch (error) {
      job = { running: true }; // kurze Ausfälle übergehen
      showError(error.message);
    }
  } while (job.running);
  // Wer schon auswählt, soll seine Auswahl nicht verlieren.
  if (job.phase !== "error" && !selected().length) window.location.reload();
}

$("check-start").addEventListener("click", async () => {
  try {
    render(await api("/api/rotation/check", { body: { folder } }));
    poll();
  } catch (error) {
    showError(error.message);
  }
});
$("check-show").addEventListener("click", () => window.location.reload());
$("check-cancel").addEventListener("click", async () => {
  $("check-cancel").disabled = true;
  await api("/api/rotation/cancel", { method: "POST" }).catch((error) => showError(error.message));
  $("check-cancel").disabled = false;
});

// ── Vorschläge ─────────────────────────────────────────────────────────────
const cards = () => [...document.querySelectorAll(".turn-list li")];
const box = (card) => card.querySelector(".file-check");
const filesOf = (card) => [card.dataset.file, ...($("with-copies")?.checked ? JSON.parse(card.dataset.copies) : [])];
const selected = () => cards().filter((card) => box(card).checked);

function updateSelection() {
  if (!$("turn")) return;
  const chosen = selected();
  const n = chosen.length;
  $("turn").disabled = $("keep").disabled = !n;
  $("turn").textContent = n ? `${photos(chosen.flatMap(filesOf).length)} drehen` : "Drehen";
  $("selected-count").textContent = n ? "" : "Nichts ausgewählt";
  $("select-all").checked = n > 0 && n === cards().length;
  $("select-all").indeterminate = n > 0 && n < cards().length;
}

function showMessage(text, { error = false, undo = null } = {}) {
  const message = $("message");
  message.hidden = false;
  message.classList.toggle("message-error", error);
  message.replaceChildren(el("span", { textContent: text }));
  const close = el("button", { type: "button", className: "toast-close", textContent: "Schließen" });
  close.addEventListener("click", () => { message.hidden = true; });
  message.append(close);
  if (!undo) return;
  const button = el("button", { type: "button", textContent: "Rückgängig machen" });
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await undo(button);
      window.location.reload();
    } catch (failure) {
      showMessage(failure.message, { error: true });
    }
  });
  message.append(button);
}

function remove(done) {
  // Ohne „Kopien mitnehmen“ bleibt der Vorschlag für die Kopien offen.
  const finished = done.filter((card) => filesOf(card).length > JSON.parse(card.dataset.copies).length);
  done.forEach((card) => card.remove());
  $("total").textContent = Number($("total").textContent) - finished.length;
  updateSelection();
}

function busy(on) {
  [$("turn"), $("keep"), $("select-all"), $("with-copies"), ...cards().map(box)].forEach((node) => { if (node) node.disabled = on; });
  if (!on) updateSelection();
}

// Ist die Seite abgearbeitet, bleibt die Meldung mit „Rückgängig machen“ stehen.
function offerMore() {
  loadFaces();
  api("/api/rotation").then(render).catch(() => {}); // offene Vorschläge neu zählen
  if (cards().length) return;
  const rest = Number($("total").textContent);
  const link = el("a", { className: "button", href: window.location.href, textContent: rest ? "Weitere Vorschläge zeigen" : "Zur Übersicht" });
  document.querySelector(".turn-list").replaceWith(el("p", {}, link));
  $("turn-hint").textContent = rest ? `Diese Seite ist erledigt, noch ${count(rest)} offen.` : "Alle Vorschläge erledigt.";
  document.querySelector(".turn-bar").hidden = true;
}

async function turn() {
  const chosen = selected();
  const all = chosen.flatMap(filesOf);
  // Liegt eine Kopie woanders, gehört die Änderung nicht nur zu diesem Ordner.
  const scope = all.every((file) => file.startsWith(`${folder}/`)) ? folder : "";
  let batch = null;
  let turned = 0;
  const problems = [];
  busy(true);
  try {
    for (let i = 0; i < all.length; i += TURN_PORTION) {
      const files = all.slice(i, i + TURN_PORTION);
      const result = await api("/api/rotation/turn", { body: { files, folder: scope, batch } });
      batch = result.batch;
      turned += result.changed;
      problems.push(...result.skipped.map((s) => `${s.file.split("/").pop()}: ${s.reason}`));
      if (result.error) problems.push(result.error);
      const open = new Set(all.slice(i + TURN_PORTION));
      remove(chosen.filter((card) => card.isConnected && !filesOf(card).some((file) => open.has(file))));
      $("turn").textContent = `${turned} von ${all.length} gedreht …`;
    }
  } catch (error) {
    problems.push(error.message);
  }
  busy(false);
  const text = `${photos(turned)} gedreht.${problems.length ? ` ${problems.length} Problem(e), z. B. ${problems[0]}` : ""}`;
  showMessage(text, {
    error: problems.length > 0,
    undo: batch && ((button) => undoBatch(batch, (n) => { button.textContent = `${n} zurückgesetzt …`; })),
  });
  offerMore();
}

async function saveKeep(files, on) {
  for (let i = 0; i < files.length; i += KEEP_PORTION) {
    await api("/api/rotation/keep", { body: { files: files.slice(i, i + KEEP_PORTION), keep: on } });
  }
}

async function keep() {
  const chosen = selected();
  const files = chosen.flatMap(filesOf);
  busy(true);
  try {
    await saveKeep(files, true);
    remove(chosen);
    showMessage(`${photos(files.length)} als richtig gemerkt.`, {
      undo: () => saveKeep(files, false),
    });
  } catch (error) {
    showMessage(error.message, { error: true });
  }
  busy(false);
  offerMore();
}

if ($("turn")) {
  document.querySelector(".turn-list").addEventListener("change", updateSelection);
  $("select-all").addEventListener("change", (event) => {
    cards().forEach((card) => { box(card).checked = event.target.checked; });
    updateSelection();
  });
  $("with-copies")?.addEventListener("change", updateSelection);
  $("turn").addEventListener("click", turn);
  $("keep").addEventListener("click", keep);
  updateSelection();
}

// ── Gesichter in Immich ────────────────────────────────────────────────────
let facesTimer;
function renderFaces(state) {
  const parts = [];
  if (state.waiting) parts.push(`${photos(state.waiting)} in Arbeit`);
  if (state.done) parts.push(`${count(state.done)} erledigt`);
  if (state.missing) parts.push(`${count(state.missing)} dort nicht gefunden`);
  const again = state.todo + state.missing;
  $("faces").hidden = !parts.length && !again && !state.error;
  $("faces").querySelector("span").textContent = `Gesichter in Immich nach dem Drehen: ${parts.join(", ") || "noch nichts gemeldet"}.` +
    (state.error ? ` ${state.error} Neuer Versuch in einer Minute.` : "");
  $("faces-start").hidden = !again;
  $("faces-start").disabled = false;
  $("faces-start").textContent = state.todo ? `Frühere Drehungen nachholen (${count(again)})` : "Nicht gefundene erneut suchen";
  clearTimeout(facesTimer);
  if (state.waiting) facesTimer = setTimeout(loadFaces, 5000);
}

async function loadFaces(options) {
  if (!$("faces")) return;
  try {
    renderFaces(await api("/api/immich/faces", options));
  } catch {
    clearTimeout(facesTimer);
    $("faces-start").disabled = false;
    facesTimer = setTimeout(loadFaces, 30000); // kurze Ausfälle übergehen
  }
}
$("faces-start")?.addEventListener("click", () => {
  $("faces-start").disabled = true;
  loadFaces({ method: "POST" });
});
loadFaces();

const job = JSON.parse($("check-bar").dataset.job);
render(job);
if (job.running) poll();
