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

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}
