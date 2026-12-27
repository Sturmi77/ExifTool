// Lückenfinder: Scan starten und verfolgen, Auswahl an den Editor geben.
const $ = (id) => document.getElementById(id);
const scanButtons = [...document.querySelectorAll("[data-scan], #scan-full")];
let polling = false;

function duration(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 60) return `${minutes} Min.`;
  return `${Math.floor(minutes / 60)} Std. ${minutes % 60} Min.`;
}

function when(iso) {
  const date = new Date(iso);
  const time = date.toLocaleTimeString("de-AT", { hour: "2-digit", minute: "2-digit" });
  const today = date.toDateString() === new Date().toDateString();
  return `${today ? "heute" : `am ${date.toLocaleDateString("de-AT")}`} um ${time} Uhr`;
}

const count = (n) => Number(n || 0).toLocaleString("de-DE");

function describe(job) {
  if (!job.id) return "Noch kein Scan";
  const scope = job.folder ? ` (nur ${job.folder_label})` : "";
  if (job.running) {
    const eta = job.eta_seconds ? `, noch etwa ${duration(job.eta_seconds)}` : "";
    return job.total ? `${count(job.done)} von ${count(job.total)} geprüft${eta}${scope}` : `Suche Fotos …${scope}`;
  }
  if (job.status === "error") return `Scan fehlgeschlagen${scope}`;
  if (job.status !== "done") return `Abgebrochen nach ${count(job.done)} von ${count(job.total)} Fotos${scope}`;
  return `Zuletzt geprüft ${when(job.finished_at)}${scope}: ` +
    `${count(job.done - job.skipped)} gelesen, ${count(job.skipped)} unverändert`;
}

function render(job) {
  $("scan-label").textContent = describe(job);
  const progress = $("scan-progress");
  progress.hidden = !job.running;
  if (job.total) Object.assign(progress, { max: job.total, value: job.done });
  else progress.removeAttribute("value"); // läuft ohne bekanntes Ende
  $("scan-cancel").hidden = !job.running;
  scanButtons.forEach((button) => { button.disabled = Boolean(job.running); });
  showError(job.running ? "" : job.error);
}

function showError(text) {
  $("scan-error").textContent = text || "";
  $("scan-error").hidden = !text;
}

async function poll() {
  if (polling) return;
  polling = true;
  let job;
  do {
    try {
      job = await api("/gaps/status");
      render(job);
    } catch (error) {
      // Kurze Ausfälle übergehen, der Scan läuft am Server weiter.
      job = { running: true };
      showError(error.message);
    }
    if (job.running) await new Promise((resolve) => setTimeout(resolve, 1500));
  } while (job.running);
  polling = false;
  if (job.status !== "error") window.location.reload();
}

async function scan(folder, full = false) {
  try {
    await api("/gaps/scan", { body: { folder, full } });
  } catch (error) {
    const job = await api("/gaps/status").catch(() => ({}));
    if (!job.running) {
      showError(error.message);
      return;
    }
  }
  poll();
}

function openSelected() {
  const boxes = [...document.querySelectorAll(".gap-select:checked")];
  const folders = new Set(boxes.map((box) => box.dataset.subdir));
  if (folders.size !== 1) {
    showError(boxes.length ? "Bitte nur Dateien aus demselben Ordner auswählen." : "Bitte Dateien auswählen.");
    return;
  }
  const params = new URLSearchParams({ subdir: boxes[0].dataset.subdir, selected: boxes[0].dataset.name });
  boxes.forEach((box) => params.append("checked", box.dataset.name));
  window.location.href = `/?${params}`;
}

document.querySelectorAll("[data-scan]").forEach((button) => {
  button.addEventListener("click", () => scan(button.dataset.scan));
});
$("scan-full").addEventListener("click", () => $("full-dialog").showModal());
$("full-cancel").addEventListener("click", () => $("full-dialog").close());
$("full-start").addEventListener("click", () => {
  $("full-dialog").close();
  scan("", true);
});
$("scan-cancel").addEventListener("click", async () => {
  $("scan-cancel").disabled = true;
  await api("/gaps/scan/cancel", { method: "POST" }).catch(() => {}); // schon fertig
  $("scan-cancel").disabled = false;
});
$("open-selected")?.addEventListener("click", openSelected);
document.addEventListener("click", (event) => {
  const menu = document.querySelector(".menu");
  if (!menu.contains(event.target) || event.target.closest(".menu div")) menu.open = false;
});

const job = JSON.parse($("scan").dataset.job);
render(job);
if (job.running) poll();
