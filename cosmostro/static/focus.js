"use strict";
// The Focus tab. Uses $, api, act, element and say from app.js.
let focusFrame = 0;
let focusPosition = 0;

function options(select, names) {
  if (select.dataset.key === JSON.stringify(names)) return;
  const chosen = select.value;
  select.dataset.key = JSON.stringify(names);
  select.replaceChildren(...names.map((n) => new Option(n, n)));
  if (names.includes(chosen)) select.value = chosen;
}

function drawFocus(found) {
  const plot = $("#focus-plot");
  plot.hidden = !found.points.length;
  if (plot.hidden) return;
  const g = plot.getContext("2d");
  const xs = found.points.map((p) => p[0]);
  const low = Math.min(...xs), high = Math.max(...xs);
  const top = Math.max(...found.points.map((p) => p[1])) * 1.1;
  const x = (v) => 30 + (v - low) / (high - low || 1) * (plot.width - 45);
  const y = (v) => plot.height - 20 - v / top * (plot.height - 30);
  g.clearRect(0, 0, plot.width, plot.height);
  g.strokeStyle = g.fillStyle = "#c66";
  g.font = "11px sans-serif";
  g.fillText(low, 30, plot.height - 6);
  g.fillText(high, plot.width - 45, plot.height - 6);
  g.fillText(top.toFixed(0) + " px", 2, 12);
  g.beginPath();
  found.curve.forEach(([px, py], i) => (i ? g.lineTo(x(px), y(py)) : g.moveTo(x(px), y(py))));
  g.stroke();
  g.fillStyle = "#f99";
  for (const [px, py] of found.points) {
    g.beginPath();
    g.arc(x(px), y(py), 3, 0, 2 * Math.PI);
    g.fill();
  }
  if (found.best !== null) g.fillRect(x(found.best), 10, 1, plot.height - 30);
}

async function refreshFocus() {
  const found = await api("focus");
  options($("#focus-camera"), found.cameras);
  options($("#focus-focuser"), found.focusers.map((f) => f.name));
  const focuser = found.focusers.find((f) => f.name === $("#focus-focuser").value);
  focusPosition = focuser ? focuser.position : 0;
  $("#focus-position").textContent = focuser ? focuser.position : "–";
  const busy = found.state !== "idle";
  $("#focus-auto").disabled = busy || !focuser || !found.cameras.length;
  $("#focus-frame").disabled = busy || !found.cameras.length;
  for (const button of document.querySelectorAll("[data-focus]")) button.disabled = busy || !focuser;
  const doing = { focusing: "Focusing", exposing: "Exposing", moving: "Moving" }[found.state];
  $("#focus-message").textContent = [doing, found.message].filter(Boolean).join(": ");
  const last = found.last;
  $("#focus-size").textContent = !last ? "" : last.fwhm === null ? "No stars in the last frame"
    : `FWHM ${last.fwhm.toFixed(1)} px from ${last.stars} star${last.stars === 1 ? "" : "s"}`;
  drawFocus(found);
  if (found.frame !== focusFrame) {
    focusFrame = found.frame;
    const { image } = await api("focus/frame");
    $("#focus-image").src = image;
    $("#focus-image").hidden = !image;
  }
}

function focusDo(what, body) {
  act(async () => { await api("focus/" + what, body); await refreshFocus(); });
}
const focusChoice = () => ({ camera: $("#focus-camera").value, focuser: $("#focus-focuser").value,
  seconds: Number($("#focus-seconds").value) });
$("#focus-auto").onclick = () => focusDo("auto", focusChoice());
$("#focus-frame").onclick = () => focusDo("frame", focusChoice());
$("#focus-stop").onclick = () => focusDo("stop", {});
for (const button of document.querySelectorAll("[data-focus]")) {
  button.onclick = () => focusDo("move", { focuser: $("#focus-focuser").value,
    position: Math.max(0, focusPosition + Number(button.dataset.focus) * Number($("#focus-step").value)) });
}
document.querySelector('[data-tab="focus"]').addEventListener("click", () => act(refreshFocus));
setInterval(() => { if ($("#focus-tab").offsetParent) refreshFocus().catch(() => {}); }, 1000);
