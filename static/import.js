// Fortschritt der Importprüfung und Übergabe an Immich.
const $ = (id) => document.getElementById(id);
const buttons = [$("check"), $("upload")].filter(Boolean);
const files = (n) => (n === 1 ? "1 Datei" : `${n} Dateien`);

// Der Knopf nennt die Anzahl, solange keine Datei ungeprüft ist.
function renderUpload(running) {
  if (!$("upload")) return;
  const { ready, undated, changed, changedUndated, open } = $("handover").dataset;
  const withUndated = $("include-undated")?.checked;
  let total = Number(ready) + (withUndated ? Number(undated) : 0);
  if ($("include-changed")?.checked) total += Number(changed) - (withUndated ? 0 : Number(changedUndated));
  let label = "Prüfen und übergeben";
  if (!Number(open)) label = total ? `${files(total)} übergeben` : "Nichts zu übergeben";
  $("upload").textContent = label;
  $("upload").disabled = running || !(total || Number(open));
}

function showError(text) {
  $("message").textContent = text;
  $("message").hidden = !text;
}

function render(job) {
  $("check").disabled = job.running;
  renderUpload(job.running);
  $("cancel").hidden = !job.running;
  $("cancel").disabled = false;
  $("progress").hidden = !job.running;
  if (job.total) {
    $("progress").max = job.total;
    $("progress").value = job.done;
  } else {
    $("progress").removeAttribute("value");
  }
  const count = `${job.done} von ${job.total}`;
  const failed = job.failed ? `, ${job.failed} fehlgeschlagen` : "";
  let text = "";
  if (job.running) text = job.phase === "upload" ? `Übergebe ${count}${failed}` : `Prüfe ${count}`;
  else if (job.phase === "error") text = `Mit Fehler beendet, ${files(job.sent)} übergeben.`;
  else if (job.cancelled) text = `Abgebrochen, ${files(job.sent)} übergeben${failed}.`;
  else if (job.phase) text = job.upload ? `Fertig, ${files(job.sent)} übergeben${failed}.` : "Fertig geprüft, nichts übertragen.";
  if (text) $("progress-text").textContent = text;
  if (job.error) showError(job.error);
}

async function poll() {
  try {
    const job = await api("/api/import");
    render(job);
    if (job.running) setTimeout(poll, 1500);
    else window.location.reload(); // Tabelle neu aufbauen
  } catch (error) {
    showError(error.message);
    setTimeout(poll, 5000);
  }
}

async function start(upload) {
  showError("");
  buttons.forEach((button) => { button.disabled = true; });
  try {
    render(await api("/api/import", { body: {
      upload,
      include_undated: Boolean($("include-undated")?.checked),
      include_changed: Boolean($("include-changed")?.checked),
    } }));
    setTimeout(poll, 800);
    watchJobs();
  } catch (error) {
    showError(error.message);
    $("check").disabled = false;
    renderUpload(false);
  }
}

$("check").addEventListener("click", () => start(false));
$("upload")?.addEventListener("click", () => start(true));
document.querySelectorAll("#handover input").forEach((box) => {
  box.addEventListener("change", () => renderUpload(false));
});
renderUpload(false);
$("cancel").addEventListener("click", () => {
  $("cancel").disabled = true;
  api("/api/import/cancel", { method: "POST" }).catch((error) => showError(error.message));
});

api("/api/import").then((job) => {
  render(job);
  if (job.running) setTimeout(poll, 1500);
}).catch((error) => showError(error.message));
api("/api/immich").then((status) => {
  if (status.error) showError(status.error);
}).catch((error) => showError(error.message));
