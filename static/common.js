// Gemeinsame Helfer aller Seiten.
async function api(url, options = {}) {
  if (options.body) {
    options = {
      method: "POST",
      ...options,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(options.body),
    };
  }
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    throw new Error("Server nicht erreichbar.");
  }
  if (response.status === 401) {
    const here = window.location.pathname + window.location.search;
    window.location.href = `/login?${new URLSearchParams({ next: here })}`;
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(data.detail) ? "Ungültige Eingabe." : data.detail;
    throw new Error(data.error || detail || `Fehler ${response.status}`);
  }
  return data;
}

// Große Vorgänge laufen in Portionen, damit kein Proxy-Timeout zuschlägt.
async function undoBatch(id, onProgress = () => {}) {
  let after = 0;
  let restored = 0;
  const skipped = [];
  do {
    const result = await api(`/api/undo/${id}?after=${after}`, { method: "POST" });
    restored += result.restored;
    skipped.push(...result.skipped);
    after = result.next;
    onProgress(restored + skipped.length);
  } while (after);
  let text = `${restored} Datei(en) zurückgesetzt.`;
  if (skipped.length) {
    text += ` ${skipped.length} übersprungen, z. B. ${skipped[0].name}: ${skipped[0].reason}.`;
  }
  return text;
}

const count = (n) => Number(n || 0).toLocaleString("de-DE");

function duration(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 60) return `${minutes} Min.`;
  return `${Math.floor(minutes / 60)} Std. ${minutes % 60} Min.`;
}

// Laufende Vorgänge erscheinen auf jeder Seite in der Navigation und im Tab.
const pageTitle = document.title;
let jobTimer;
async function watchJobs() {
  clearTimeout(jobTimer);
  let jobs = {};
  try {
    jobs = await api("/api/jobs");
  } catch {
    // Kurze Ausfälle übergehen.
  }
  const percent = (job) => (job.total ? `${Math.floor(100 * job.done / job.total)} %` : "…");
  document.querySelectorAll(".app-nav [data-job]").forEach((mark) => {
    const job = jobs[mark.dataset.job];
    const link = mark.closest("a");
    const label = link.querySelector("span").textContent;
    mark.hidden = !job;
    mark.textContent = job ? percent(job) : "";
    link.title = !job?.total ? label : `${label}: ${count(job.done)} von ${count(job.total)}` +
      (job.eta_seconds ? `, noch etwa ${duration(job.eta_seconds)}` : "");
  });
  const here = document.querySelector(".app-nav .current [data-job]")?.dataset.job;
  const shown = jobs[here] || Object.values(jobs)[0];
  document.title = shown ? pageTitle.replace("ExifTool", `ExifTool ${percent(shown)}`) : pageTitle;
  jobTimer = setTimeout(watchJobs, Object.keys(jobs).length ? 5000 : 60000);
}
watchJobs();

document.querySelectorAll("time[datetime]:not([data-group])").forEach((node) => {
  const date = new Date(node.getAttribute("datetime"));
  if (!Number.isNaN(date.getTime())) {
    node.textContent = date.toLocaleString("de-AT", { dateStyle: "medium", timeStyle: "short" });
  }
});

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
