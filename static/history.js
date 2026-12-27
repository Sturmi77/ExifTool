// Zeitpunkte liegen in UTC vor und werden in der Zeitzone des Browsers angezeigt.
document.querySelectorAll("time[datetime]").forEach((el) => {
  const date = new Date(el.getAttribute("datetime"));
  if (!Number.isNaN(date.getTime())) el.textContent = date.toLocaleString("de-AT");
});
