// Zeitpunkte liegen in UTC vor und werden in der Zeitzone des Browsers angezeigt.
function dayLabel(date) {
  const day = new Date(date).setHours(0, 0, 0, 0);
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - day) / 86400000);
  if (days === 0) return "Heute";
  if (days === 1) return "Gestern";
  return date.toLocaleDateString("de-AT", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}

let lastDay = "";
document.querySelectorAll("time[datetime]").forEach((node) => {
  const date = new Date(node.getAttribute("datetime"));
  if (Number.isNaN(date.getTime())) return;
  if (!("group" in node.dataset)) {
    node.textContent = date.toLocaleString("de-AT", { dateStyle: "medium", timeStyle: "short" });
    return;
  }
  node.textContent = date.toLocaleTimeString("de-AT", { hour: "2-digit", minute: "2-digit" });
  const day = dayLabel(date);
  if (day !== lastDay) node.closest("li").before(el("li", { className: "day" }, el("h2", { textContent: day })));
  lastDay = day;
});

const historyMessage = document.getElementById("message");
const pending = sessionStorage.getItem("history-message");
if (pending) {
  sessionStorage.removeItem("history-message");
  historyMessage.textContent = pending;
  historyMessage.hidden = false;
}

async function undo(button) {
  document.querySelectorAll("[data-undo]").forEach((b) => { b.disabled = true; });
  let text;
  try {
    text = await undoBatch(button.dataset.undo, (n) => { button.textContent = `${n} zurückgesetzt …`; });
  } catch (error) {
    text = error.message;
  }
  sessionStorage.setItem("history-message", text);
  window.location.reload();
}

const dialog = document.getElementById("undo-dialog");
let chosen;
document.querySelectorAll("[data-undo]").forEach((button) => {
  button.addEventListener("click", () => {
    chosen = button;
    const n = Number(button.dataset.files);
    document.getElementById("undo-text").textContent =
      `${n === 1 ? "Ein Foto bekommt" : `${n} Fotos bekommen`} die Werte von vor der Änderung zurück.`;
    dialog.showModal();
  });
});
document.getElementById("undo-cancel").addEventListener("click", () => dialog.close());
document.getElementById("undo-start").addEventListener("click", () => {
  dialog.close();
  undo(chosen);
});
