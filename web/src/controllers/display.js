export function setText(id, value, tone = "") {
  const element = document.getElementById(id);
  if (element.textContent !== value) element.textContent = value;
  for (const style of ["ok", "warn", "err"]) element.classList.toggle(style, tone === style);
}

export function setZoneBadge(element, value) {
  const zone = ["BAC", "TRUNG", "NAM", "ERROR"].includes(value) ? value : null;
  element.textContent = zone || "Chưa xác định";
  element.className = zone ? "badge zone-" + zone : "badge";
}
