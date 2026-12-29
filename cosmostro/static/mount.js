"use strict";
// The mount's controls on the Mount tab, guide logs and settings backup. Uses $, api, act, element, say, show and redraw.
let mountData = null;

const clockTime = (epoch) => new Date(epoch * 1000)
  .toLocaleTimeString([], { hour: "numeric", minute: "2-digit", hour12: true });
const dayWord = (epoch) => new Date(epoch * 1000).toDateString() === new Date().toDateString() ? "today" : "tomorrow";

function chosenMount() {
  return $("#mount-pick").value;
}

// Where the mount stands against the meridian, in words.
function meridianWords(m) {
  if (m.hour_angle === null) return "Meridian: unknown until the time and location are set";
  const minutes = Math.round(Math.abs(m.hour_angle) * 4);
  const when = `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  return m.hour_angle < 0 ? `${when} before the meridian`
    : `${m.hour_angle.toFixed(1)}° (${when}) past the meridian`;
}

function mountWords(m) {
  const doing = m.parking ? "Parking" : m.parked ? "Parked" : m.slewing ? "Slewing"
    : m.tracking ? "Tracking" : "Not tracking";
  const side = m.pier ? `, ${m.pier} of the pier` : "";
  return [doing + side, meridianWords(m)];
}

// Half hours in the phone's own time zone, the next 24 hours of them.
function timeChoices(chosen) {
  const first = new Date();
  first.setMinutes(first.getMinutes() < 30 ? 30 : 60, 0, 0);
  const times = [];
  for (let i = 0; i < 48; i++) times.push(first.getTime() / 1000 + i * 1800);
  if (chosen && !times.includes(chosen)) times.unshift(chosen);
  return times;
}

function drawGuard(guard, clients) {
  const select = $("#park-at");
  if (document.activeElement !== select) {
    const times = timeChoices(guard.at);
    redraw(select, JSON.stringify(times), () => [new Option("Choose a time", ""),
      ...times.map((t) => new Option(`${clockTime(t)} ${dayWord(t)}`, t))]);
    select.value = guard.at || "";
  }
  $("#limit-on").checked = guard.limit_on;
  $("#at-on").checked = guard.at_on;
  select.disabled = !guard.at_on;
  if (document.activeElement !== $("#limit-deg")) $("#limit-deg").value = guard.limit_deg;
  $("#at-note").textContent = !guard.at_on ? "Off" : !guard.at ? "Choose a time: nothing is set yet"
    : `Will park at ${clockTime(guard.at)} ${dayWord(guard.at)}`
      + (clients.length ? ", unless a program is still connected" : "");
}

function drawMountTab(found) {
  mountData = found;
  const names = found.mounts.map((m) => m.name);
  options($("#mount-pick"), names);
  $("#mount-pick-row").hidden = names.length < 2;
  const m = found.mounts.find((one) => one.name === chosenMount());
  lamp($("#mount-now"), !m ? "bad" : m.parked || m.tracking ? "ok" : "wait",
    m ? `${m.name}: ${mountWords(m)[0]}` : "No mount connected",
    m ? mountWords(m)[1] : "Connect it on the Devices tab.");
  $("#mount-stop").disabled = !m;
  $("#mount-park").disabled = !m || !m.can_park || m.parked || m.parking;
  $("#mount-unpark").disabled = !m || !m.can_park || !(m.parked || m.parking);
  $("#mount-flip").disabled = !m || m.parked || m.parking || m.slewing || !!found.flipping;
  const held = found.clients.length ? `a program is connected (${found.clients.join(", ")})` : "";
  // Green with a tick while the mount is on its way for that button.
  $("#mount-park").classList.toggle("done", !!m && m.parking);
  $("#mount-unpark").classList.toggle("done", !!m && m.unparking);
  $("#mount-flip").classList.toggle("done", !!m && found.flipping === m.name);
  $("#limit-state").textContent = !found.guard.limit_on ? "Off"
    : found.blocked ? `NOT WATCHING: ${found.blocked}` : held ? `Will not park: ${held}` : "Watching";
  $("#limit-state").className = found.guard.limit_on && (found.blocked || held) ? "bad" : "hint";
  drawGuard(found.guard, found.clients);
  redraw($("#mount-events"), JSON.stringify(found.events), () => found.events.slice().reverse().map((e) => {
    const line = element("li", `${clockTime(e.time)}  ${e.text}`);
    line.className = e.bad ? "warn" : "";
    return line;
  }));
}

async function refreshMount() {
  drawMountTab(await api("mount"));
}

async function refreshGuideLogs() {
  const found = await api("guidelogs");
  const link = $("#guidelogs");
  link.hidden = !found.files.length;
  $("#guidelogs-note").textContent = found.files.length
    ? `Night of ${new Date(found.night + "T12:00").toLocaleDateString([], { month: "long", day: "numeric" })}: `
      + `${found.files.length} log${found.files.length === 1 ? "" : "s"}, in one zip file.`
    : "No guide logs yet. PHD2 writes one when it calibrates or guides.";
}

function mountDo(what, body) {
  act(async () => { try { await api("mount/" + what, body); } finally { await refreshMount(); } });
}

$("#mount-stop").onclick = () => mountDo("stop", {});
$("#mount-park").onclick = () => mountDo("park", { mount: chosenMount() });
$("#mount-unpark").onclick = () => mountDo("unpark", { mount: chosenMount() });
$("#mount-flip").onclick = () => {
  if (confirm("Flip now? The mount will swing to the other side of the pier. Check that cables and "
    + "the tripod are clear.")) mountDo("flip", { mount: chosenMount() });
};
$("#mount-pick").onchange = () => drawMountTab(mountData);
$("#limit-on").onchange = () => mountDo("guard", { limit_on: $("#limit-on").checked });
$("#limit-deg").onchange = () => mountDo("guard", { limit_deg: Number($("#limit-deg").value || NaN) });
$("#at-on").onchange = () => mountDo("guard", { at_on: $("#at-on").checked });
$("#park-at").onchange = () => {
  const at = Number($("#park-at").value);
  $("#park-at").blur();
  if (at) mountDo("guard", { at });
};
document.querySelector('[data-tab="mount"]').addEventListener("click", () => act(refreshMount));
for (const selector of ['[data-tab="guide"]', '[data-sub="log"]', "#chip-guide"]) {
  document.querySelector(selector).addEventListener("click", () => refreshGuideLogs().catch((e) => say(e.message, true)));
}
setInterval(() => { if ($("#mount-tab").offsetParent) refreshMount().catch(() => {}); }, 1000);

// -- backup ----------------------------------------------------------

async function downloadBackup(current) {
  const response = await fetch("/api/backup", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Cosmostro": "1" },
    body: JSON.stringify({ current }),
  });
  if (!response.ok) throw new Error((await response.json()).error);
  const link = element("a", "");
  link.href = URL.createObjectURL(await response.blob());
  link.download = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition"))[1];
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}

$("#backup").onsubmit = (event) => {
  event.preventDefault();
  const form = event.target;
  act(async () => { await downloadBackup(form.current.value); form.reset(); }, "Backup downloaded. Keep it private.");
};

const base64 = (file) => new Promise((done, failed) => {
  const reader = new FileReader();
  reader.onload = () => done(reader.result.slice(reader.result.indexOf(",") + 1));
  reader.onerror = () => failed(new Error("That file could not be read"));
  reader.readAsDataURL(file);
});

for (const form of document.querySelectorAll("form.restore-backup")) {
  form.onsubmit = (event) => {
    event.preventDefault();
    if (!confirm("Restore this backup and restart?\n\nThe settings, passwords, saved networks, guiding "
      + "profiles and driver settings now on the unit are replaced by those in the file.")) return;
    act(async () => {
      await api("backup/restore", { current: form.current.value, data: await base64(form.file.files[0]) });
      form.reset();
      clearInterval(timer);
      clearInterval(siteTimer);
      tabChosen = false;
      show("login");
    }, "Restoring and restarting. In a minute or two, join the hotspot or network the backup had, "
      + "reload this page and log in with the backup's admin password.");
  };
}
