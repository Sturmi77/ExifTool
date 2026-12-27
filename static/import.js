// Fortschritt der Importprüfung und Übergabe an Immich.
const $ = (id) => document.getElementById(id);
const buttons = [$("check"), $("upload")];

function showError(text) {
  $("message").textContent = text;
  $("message").hidden = !text;
}

function render(job) {
  buttons.forEach((button) => { button.disabled = job.running; });
  $("cancel").disabled = !job.running;
  $("progress").hidden = !job.running;
  if (job.total) {
    $("progress").max = job.total;
    $("progress").value = job.done;
  } else {
    $("progress").removeAttribute("value");
  }
  const count = `${job.done} / ${job.total}`;
  const failed = job.failed ? `, ${job.failed} fehlgeschlagen` : "";
  let text = "";
  if (job.running) text = job.phase === "upload" ? `Übergebe ${count}${failed}` : `Prüfe ${count}`;
  else if (job.phase === "error") text = "Mit Fehler beendet.";
  else if (job.phase) text = `${job.cancelled ? "Abgebrochen" : "Fertig"}. ${job.sent} übergeben${failed}.`;
  $("progress-text").textContent = text;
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
      include_undated: $("include-undated").checked,
      include_changed: Boolean($("include-changed")?.checked),
    } }));
    setTimeout(poll, 800);
  } catch (error) {
    showError(error.message);
    buttons.forEach((button) => { button.disabled = false; });
  }
}

$("check").addEventListener("click", () => start(false));
$("upload").addEventListener("click", () => start(true));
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
