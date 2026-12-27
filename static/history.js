// Zeitpunkte liegen in UTC vor und werden in der Zeitzone des Browsers angezeigt.
document.querySelectorAll("time[datetime]").forEach((node) => {
  const date = new Date(node.getAttribute("datetime"));
  if (!Number.isNaN(date.getTime())) node.textContent = date.toLocaleString("de-AT");
});

const historyMessage = document.getElementById("message");
const pending = sessionStorage.getItem("history-message");
if (pending) {
  sessionStorage.removeItem("history-message");
  historyMessage.textContent = pending;
  historyMessage.hidden = false;
}

document.querySelectorAll("[data-undo]").forEach((button) => {
  button.addEventListener("click", async () => {
    document.querySelectorAll("[data-undo]").forEach((b) => { b.disabled = true; });
    let text;
    try {
      text = await undoBatch(button.dataset.undo, (n) => { button.textContent = `${n} zurückgesetzt …`; });
    } catch (error) {
      text = error.message;
    }
    sessionStorage.setItem("history-message", text);
    window.location.reload();
  });
});
