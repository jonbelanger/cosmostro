"use strict";
// The Guide tab. Uses $, api, act, element, fill and say from app.js.
let frameStep = 1;

async function openGuide() {
  shownFrame = -1;
  await refreshGuide();
  const { devices } = await api("indi");
  const names = devices.map((d) => [d.name, d.name]);
  const form = $("#guide-setup");
  fill(form.camera, names, form.camera.value);
  fill(form.mount, names, form.mount.value);
  await showProfiles();
  showLink();
  await readPixelSize();
  await chooseDarkCamera(devices);
}

// Gain and offset change what a dark looks like, and PHD2 takes them from the driver.
async function cameraNumbers(device) {
  const { properties } = await api("indi/properties", { device });
  return properties.filter((p) => p.kind === "Number" && p.perm !== "ro").flatMap((p) =>
    Object.entries(p.elements).filter(([name]) => /gain|offset/i.test(name))
      .map(([name, item]) => ({ property: p.name, name, item })));
}

async function chooseDarkCamera(devices) {
  const select = $("#dark-camera");
  const found = [];
  for (const { name } of devices) {
    if ((await cameraNumbers(name)).length) found.push(name);
  }
  fill(select, found.map((n) => [n, n]), found.includes(select.value) ? select.value : found[0]);
  await showCameraSettings();
}

let profiles = [];

// The form shows the profile in use, ready to be changed.
async function showProfiles() {
  const found = await api("guide/profiles");
  profiles = found.profiles;
  const current = profiles.find((p) => p.id === found.current);
  fill($("#profile"), profiles.length ? profiles.map((p) => [String(p.id), p.name])
    : [[String(found.current), "Not saved yet"]], String(found.current));
  $("#profile").value = String(found.current);
  $("#profile-delete").disabled = profiles.length < 2;
  if (!current) return;
  const form = $("#guide-setup");
  form.elements.name.value = current.name;
  for (const [field, value] of [["camera", current.camera], ["mount", current.mount]]) {
    if ([...form[field].options].some((o) => o.value === value)) form[field].value = value;
  }
  form.link.value = current.st4 ? "st4" : "pulse";
  if (current.focal_length) form.focal_length.value = current.focal_length;
  if (current.pixel_size) form.pixel_size.value = current.pixel_size;
  form.dataset.binning = current.binning;
}

async function changeProfile(button, action, name) {
  const id = Number($("#profile").value);
  const done = await act(() => press(button, () => api("guide/profile", { action, id, name: name || "" })),
    "Done. PHD2 is restarting.");
  await showProfiles().catch((e) => say(e.message, true));
  showLink();
  await readPixelSize();
  return done;
}

$("#profile").onchange = (event) => changeProfile(event.target, "select");
for (const action of ["new", "copy"]) {
  $("#profile-" + action).onclick = (event) => {
    const name = prompt(action === "new" ? "Name of the new profile"
      : "Name of the copy (settings are copied, calibration and darks are not)");
    if (name && name.trim()) changeProfile(event.target, action, name.trim());
  };
}
$("#profile-delete").onclick = (event) => {
  const name = $("#profile").selectedOptions[0]?.textContent;
  if (confirm(`Delete the profile "${name}", with its calibration and darks?`)) changeProfile(event.target, "delete");
};

// The camera knows its own pixel size; typing it in only invites mistakes.
async function readPixelSize() {
  const form = $("#guide-setup");
  const device = form.camera.value;
  let size = null, most = 1;
  try {
    const { properties } = await api("indi/properties", { device });
    most = Number(properties.find((p) => p.name === "CCD_INFO") &&
      properties.find((p) => p.name === "CCD_BINNING")?.elements.HOR_BIN?.max) || 1;
    size = Number(properties.find((p) => p.name === "CCD_INFO")?.elements.CCD_PIXEL_SIZE?.value);
  } catch { /* not on the INDI server */ }
  const bins = Array.from({ length: Math.min(most, 4) }, (_, i) => [String(i + 1), `${i + 1}×${i + 1}`]);
  fill(form.binning, bins, form.dataset.binning || "1");
  form.binning.value = bins.some(([v]) => v === form.dataset.binning) ? form.dataset.binning : "1";
  $("#binning-field").hidden = most < 2;
  if (size > 0) form.pixel_size.value = Math.round(size * 100) / 100;
  $("#pixel-note").textContent = size > 0
    ? "Read from the camera. Save to give it to PHD2."
    : "The camera has not reported it. Connect the camera under Devices, or type it in.";
}

// The gain slider drives the INDI driver of whichever camera PHD2 is using.
let gain = null; // { device, property, name }
let gainBusy = false;

async function showGain(device) {
  const slider = $("#gain");
  if (gainBusy || document.activeElement === slider) return;
  gainBusy = true;
  try {
    const row = device ? (await cameraNumbers(device)).find((r) => /gain/i.test(r.name)) : null;
    gain = row ? { device, property: row.property, name: row.name } : null;
    $("#gain-row").hidden = !gain;
    if (row && document.activeElement !== slider) {
      Object.assign(slider, { min: row.item.min, max: row.item.max, step: Number(row.item.step) || 1 });
      slider.value = row.item.value;
      $("#gain-value").textContent = slider.value;
    }
  } catch {
    $("#gain-row").hidden = true;
  } finally {
    gainBusy = false;
  }
}
$("#gain").oninput = (event) => { $("#gain-value").textContent = event.target.value; };
$("#gain").onchange = (event) => {
  const value = event.target.value;
  event.target.blur();
  act(async () => {
    const { device, property, name } = gain;
    await api("indi/set", { device, property, values: { [name]: value } });
    await api("indi/save", { device });
  }, "Gain set. Darks built at another gain no longer match.");
};

async function showCameraSettings() {
  const device = $("#dark-camera").value;
  const rows = device ? await cameraNumbers(device) : [];
  $("#camera-settings").replaceChildren(...rows.map(({ property, name, item }) => {
    const label = element("label", item.label || name);
    const input = document.createElement("input");
    Object.assign(input, { type: "number", step: "any", min: item.min, max: item.max,
      value: item.value });
    input.onchange = () => act(async () => {
      await api("indi/set", { device, property, values: { [name]: input.value } });
      await api("indi/save", { device }); // or it is forgotten at the next restart
    }, "Saved. Rebuild the dark library.");
    label.append(input);
    return label;
  }));
}

const STATES = { LostLock: "Star lost", Selected: "Star selected" };
let shownFrame = -1;
let loadingFrame = false;

function openSub(name) {
  for (const tab of document.querySelectorAll("[data-sub]")) {
    const selected = tab.dataset.sub === name;
    tab.setAttribute("aria-selected", selected);
    $("#sub-" + tab.dataset.sub).hidden = !selected;
  }
  if (name === "log") $("#guide-log").scrollTop = $("#guide-log").scrollHeight;
}

// "INDI Camera [QHY CCD QHY5-M]" is the device QHY CCD QHY5-M, served by some INDI driver.
async function describe(kind, part) {
  if (!part) return "Unknown";
  const device = /\[(.*)\]/.exec(part.name)?.[1] || part.name;
  let driver = drivers[device];
  if (driver === undefined && part.name.startsWith("INDI")) {
    try {
      const { properties } = await api("indi/properties", { device });
      const info = properties.find((p) => p.name === "DRIVER_INFO");
      driver = drivers[device] = info?.elements.DRIVER_EXEC?.value;
    } catch { /* not on the INDI server right now */ }
  }
  return `${part.connected ? "●" : "○ not connected:"} ${device}${driver ? ` (${driver})` : ""}`;
}
const drivers = {};

async function refreshGuide() {
  const data = await api(`guide/since/${logLines.at(-1)?.n || 0}`);
  if (data.newest < (logLines.at(-1)?.n || 0)) logLines = [];
  const equipment = data.equipment || {};
  const state = !data.online ? "PHD2 is not running" : STATES[data.state] || data.state;
  $("#guide-badge").textContent = state;
  $("#guide-badge").className = `badge ${data.online ? data.state : "Alert"}`;

  const late = data.frame_age !== null
    && data.frame_age > (equipment.exposure || 1000) / 1000 + 10;
  $("#guide-activity").textContent = data.frame_age === null ? ""
    : late ? `No frame for ${Math.round(data.frame_age)} s. The camera may be stuck.`
      : `Frame ${data.frames}, ${data.frame_age.toFixed(0)} s ago`;
  $("#guide-activity").className = late ? "late" : "";

  const facts = [["Camera", await describe("camera", equipment.camera)],
    ["Mount", equipment.mount?.name === "On-camera" ? "ST4 cable from the camera"
      : await describe("mount", equipment.mount)]];
  if (equipment.aux_mount) facts.push(["Pointing", await describe("mount", equipment.aux_mount)]);
  if (data.star.snr) facts.push(["Star", `SNR ${data.star.snr.toFixed(0)}`
    + (data.star.hfd ? `, size ${data.star.hfd.toFixed(1)} px` : "")]);
  $("#guide-facts").replaceChildren(...facts.flatMap(([k, v]) => [element("dt", k), element("dd", v)]));
  $("#guide-state").textContent = data.message;

  showEquipment(equipment);
  drawClients(data.clients);
  drawButtons(data, equipment);
  drawExposures(equipment);
  drawError(data.steps, equipment.scale);
  drawCalibration(data.calibration, data.state);
  drawLog(data.log);
  // Red when what PHD2 last said is a failure or a lost star, not routine news.
  const told = data.message && [...logLines].reverse().find((e) => e.text.includes(data.message));
  $("#guide-state").className =
    data.state === "LostLock" || (told && told.kind !== "info") ? "bad" : "";
  const { running, done, total, message } = data.darks;
  $("#darks-state").textContent = running ? `Frame ${done} of ${total}` : message;

  // The whole frame is for finding a star and setting gain; once on it, look closely.
  const onStar = data.online && ["Guiding", "Calibrating", "LostLock"].includes(data.state);
  $("#zoom").hidden = !onStar || !$("#star-image").src;
  $("#viewer").hidden = onStar || !$("#frame").src;
  $("#guide-frame").hidden = onStar;
  if (!$("#sub-live").hidden) {
    const busy = onStar || data.state === "Looping";
    if (busy && $("#follow").checked && data.frames !== shownFrame && !loadingFrame) {
      shownFrame = data.frames;
      loadingFrame = true;
      (onStar ? showStar() : showFrame())
        .catch((e) => { $("#frame-note").textContent = e.message; })
        .finally(() => { loadingFrame = false; });
    }
    const camera = /\[(.*)\]/.exec(equipment.camera?.name || "")?.[1];
    showGain(camera);
  }
  markStar(data.lock_position);
}

async function showStar() {
  const star = await api("guide/star", {});
  $("#star-image").src = star.image;
  $("#zoom").hidden = false;
  $("#viewer").hidden = true;
  const marker = $("#star-marker");
  // The close-up is centred in a square box, which matters when the crop is cut by an edge.
  const side = Math.max(star.width, star.height);
  marker.style.left = `${((star.star[0] + (side - star.width) / 2 + 0.5) / side) * 100}%`;
  marker.style.top = `${((star.star[1] + (side - star.height) / 2 + 0.5) / side) * 100}%`;
  drawProfile(star);
  $("#frame-note").textContent = [`Taken ${new Date().toLocaleTimeString([], { hour12: false })}`,
    star.snr && `SNR ${star.snr.toFixed(1)}`, star.hfd && `HFD ${star.hfd.toFixed(2)} px`]
    .filter(Boolean).join(" · ");
}

// Brightness along the row through the star, with the half-height line FWHM is measured at.
function drawProfile({ profile, fwhm }) {
  const canvas = $("#star-profile");
  const pen = canvas.getContext("2d");
  const { width, height } = canvas;
  const low = Math.min(...profile), high = Math.max(...profile);
  const x = (i) => 10 + (i * (width - 20)) / Math.max(1, profile.length - 1);
  const y = (v) => height - 36 - ((v - low) / Math.max(1, high - low)) * (height - 66);
  pen.clearRect(0, 0, width, height);
  pen.strokeStyle = "#533";
  pen.setLineDash([6, 6]);
  pen.beginPath();
  pen.moveTo(10, y((low + high) / 2));
  pen.lineTo(width - 10, y((low + high) / 2));
  pen.stroke();
  pen.setLineDash([]);
  pen.strokeStyle = "#f55";
  pen.lineWidth = 2;
  pen.beginPath();
  profile.forEach((v, i) => pen.lineTo(x(i), y(v)));
  pen.stroke();
  pen.lineWidth = 1;
  pen.fillStyle = "#f99";
  pen.font = "20px sans-serif";
  pen.fillText(`Peak ${high}`, 10, 22);
  pen.fillText(fwhm ? `FWHM ${fwhm.toFixed(2)} px` : "FWHM –", 10, height - 10);
}

let guideClients = []; // other computers using PHD2 right now

function drawClients(clients) {
  guideClients = clients || [];
  const line = $("#guide-client");
  line.className = clients?.length ? "on" : "";
  line.textContent = clients?.length
    ? `● Client connected (${clients.join(", ")}). Stop here will ask first.`
    : "○ No client connected";
}

// Show what PHD2 is set to, until the user starts changing the form.
function showEquipment(equipment) {
  const form = $("#guide-setup");
  if (form.dataset.touched || !equipment.camera) return;
  const device = (part) => /\[(.*)\]/.exec(part?.name || "")?.[1];
  const st4 = equipment.mount?.name === "On-camera";
  form.link.value = st4 ? "st4" : "pulse";
  for (const [select, name] of [[form.camera, device(equipment.camera)],
    [form.mount, device(st4 ? equipment.aux_mount : equipment.mount)]]) {
    if (name) {
      if (![...select.options].some((o) => o.value === name)) select.add(new Option(name, name));
      select.value = name;
    }
  }
  showLink();
}

// Only offer what can work now, so nothing needs pressing twice to see if it took.
function drawButtons(data, equipment) {
  if (pending) return; // leave them locked until the Pi answers
  const connected = equipment.camera?.connected;
  const capturing = data.state !== "Stopped" && data.state !== "Paused";
  const guiding = ["Guiding", "Calibrating", "LostLock"].includes(data.state);
  const off = {
    connect: connected, disconnect: !connected || capturing,
    loop: !connected || capturing, auto_star: !connected || data.state === "Stopped" || guiding,
    guide: !connected || guiding, dither: data.state !== "Guiding",
    stop: !capturing, // never locked: there must always be a way to stop
  };
  for (const button of document.querySelectorAll(".buttons [data-guide]")) {
    button.disabled = !data.online || data.stopping || Boolean(off[button.dataset.guide]);
  }
  showStopping(data.stopping);
}

// From the tap until PHD2 has finished the frame it was taking.
function showStopping(stopping) {
  const button = $('[data-guide="stop"]');
  button.textContent = stopping ? "Stopping..." : "Stop";
  if (stopping) {
    button.disabled = true;
    button.classList.remove("sent", "done"); // or it would not look disabled
  }
}

function drawExposures(equipment) {
  const select = $("#exposure");
  if (!equipment.exposures || document.activeElement === select) return;
  const label = (ms) => ms < 1000 ? `${ms} ms` : `${ms / 1000} s`;
  fill(select, equipment.exposures.map((ms) => [String(ms), label(ms)]), String(equipment.exposure));
}

const LEGS = { West: "#f55", East: "#fa3", Backlash: "#988", North: "#6c6", South: "#6ad" };
let calibrating = false;

// The star's position after each step, measured from where calibration began.
function drawCalibration(points, state) {
  const running = state === "Calibrating";
  if (running && !calibrating) openSub("calibration"); // once, so you can tab away
  calibrating = running;
  const canvas = $("#calibration-plot");
  canvas.hidden = !points.length;
  const last = points[points.length - 1];
  $("#calibration-now").textContent = !last ? "No calibration seen yet. Press Guide to start one."
    : `${running ? "Now: " : "Last step: "}${last.dir} step ${last.step}, ${last.dist.toFixed(1)} px`
      + (last.note ? `. ${last.note}` : "");
  const pen = canvas.getContext("2d");
  pen.clearRect(0, 0, canvas.width, canvas.height);
  const half = canvas.width / 2;
  const reach = Math.max(5, ...points.map((p) => Math.max(Math.abs(p.dx), Math.abs(p.dy))));
  const scale = (half - 24) / reach;
  const at = (p) => [half + p.dx * scale, half + p.dy * scale]; // as on the camera frame
  pen.strokeStyle = "#533";
  pen.strokeRect(0, half, canvas.width, 0);
  pen.strokeRect(half, 0, 0, canvas.height);
  pen.fillStyle = "#a55";
  pen.fillText(`${reach.toFixed(0)} px`, canvas.width - 36, half - 6);
  const legs = new Map();
  let from = [half, half];
  for (const point of points) {
    const to = at(point);
    pen.strokeStyle = pen.fillStyle = LEGS[point.dir] || "#f99";
    // The way back retraces the way out, so draw it dashed with hollow dots.
    const back = point.dir === "East" || point.dir === "South";
    pen.setLineDash(back ? [5, 5] : []);
    pen.beginPath();
    pen.moveTo(...from);
    pen.lineTo(...to);
    pen.stroke();
    pen.setLineDash([]);
    pen.beginPath();
    pen.arc(...to, point === last ? 6 : back ? 4 : 3, 0, 2 * Math.PI);
    back && point !== last ? pen.stroke() : pen.fill();
    from = to;
    const leg = legs.get(point.dir) || { steps: 0, start: point };
    legs.set(point.dir, { ...leg, steps: leg.steps + 1, end: point });
  }
  $("#calibration-legs").replaceChildren(...[...legs].map(([name, leg]) => {
    const travel = Math.hypot(leg.end.dx - leg.start.dx, leg.end.dy - leg.start.dy);
    const item = element("li", `${name === "East" || name === "South" ? "○ - -" : "● —"} ${name}: ${leg.steps} steps, ${travel.toFixed(1)} px`);
    item.style.color = LEGS[name] || "#f99";
    return item;
  }));
}

function drawError(steps, scale) {
  if (!steps.length) { $("#guide-error").textContent = ""; return; }
  const rms = (key) => Math.sqrt(steps.reduce((sum, s) => sum + s[key] ** 2, 0) / steps.length);
  const ra = rms("ra"), dec = rms("dec");
  const show = (px) => `${px.toFixed(2)} px${scale ? ` (${(px * scale).toFixed(2)}″)` : ""}`;
  $("#guide-error").textContent =
    `RMS over ${steps.length} frames: RA ${show(ra)}, Dec ${show(dec)}, total ${show(Math.hypot(ra, dec))}`;
}

let logLines = []; // what has arrived so far; only newer lines are sent

function drawLog(fresh) {
  if (!fresh.length) return;
  // A counted line ("frame 12") arrives again under a new number: it replaces the old one.
  const last = logLines.at(-1);
  if (last && (last.text === fresh[0].text
    || (/^Looping: frame/.test(last.text) && /^Looping: frame/.test(fresh[0].text)))) logLines.pop();
  logLines = [...logLines, ...fresh].slice(-300);
  const list = $("#guide-log");
  // Stay at the bottom unless the reader has scrolled back.
  const following = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  list.replaceChildren(...logLines.map((entry) => {
    const item = element("li", `${new Date(entry.time * 1000).toLocaleTimeString([], { hour12: false })}  ${entry.text}`);
    item.className = entry.kind;
    return item;
  }));
  if (following) list.scrollTop = list.scrollHeight;
}

let tapping = 0; // taps PHD2 has not answered yet
let tapTimer = null;

async function selectStar(x, y, left, top) {
  const circle = $("#tap-marker");
  const tap = ++tapping;
  clearTimeout(tapTimer);
  circle.className = "";
  circle.style.left = `${left}%`;
  circle.style.top = `${top}%`;
  circle.hidden = false;
  $("#lock-marker").hidden = true;
  try {
    await api("guide/select", { x, y });
  } catch (e) {
    if (tap === tapping) {
      circle.className = "failed";
      tapTimer = setTimeout(() => { circle.hidden = true; }, 2000);
      tapping = 0;
    }
    throw e;
  }
  if (tap !== tapping) return; // a later tap is still waiting
  tapping = 0;
  circle.hidden = true;
  await refreshGuide(); // draw the square where PHD2 put it
}

function markStar(position) {
  const image = $("#frame");
  const marker = $("#lock-marker");
  // While a tap is unanswered, only the circle shows: the square returns with PHD2's answer.
  marker.hidden = tapping || !position || !image.naturalWidth;
  if (marker.hidden) return;
  marker.style.left = `${(position[0] / frameStep / image.naturalWidth) * 100}%`;
  marker.style.top = `${(position[1] / frameStep / image.naturalHeight) * 100}%`;
}

async function showFrame() {
  const { image, step } = await api("guide/frame", {});
  frameStep = step;
  $("#frame").src = image;
  $("#viewer").hidden = false;
  $("#zoom").hidden = true;
  $("#frame-note").textContent = `Taken ${new Date().toLocaleTimeString([], { hour12: false })}. Tap a star to select it.`;
}

async function loadSettings() {
  const { settings } = await api("guide/settings", {});
  $("#guide-settings").replaceChildren(...settings.map((item) => {
    const label = element("label", `${item.axis.toUpperCase()} ${item.name}`);
    const input = document.createElement("input");
    input.type = "number";
    input.step = "any";
    input.value = item.value;
    input.onchange = () => act(() => api("guide/setting",
      { axis: item.axis, name: item.name, value: Number(input.value) }), "Set");
    label.append(input);
    return label;
  }));
}

// Three states: tapped at once, then a tick when PHD2 answers or a cross if it refuses.
async function press(button, work) {
  clearTimeout(button.flash);
  button.classList.remove("done", "failed");
  button.classList.add("sent");
  let result = "failed";
  try {
    await work();
    result = "done";
  } finally {
    button.classList.remove("sent");
    button.classList.add(result);
    button.flash = setTimeout(() => button.classList.remove(result), 2500);
  }
}

for (const button of document.querySelectorAll("[data-guide]")) {
  button.onclick = () => act(async () => {
    if (button.dataset.guide === "stop" && guideClients.length
        && !confirm("A client is connected and may be guiding. Stop anyway?")) return;
    // Say so at once: over a slow link the answer can take a while.
    pending = { label: button.textContent, at: performance.now() };
    if (["loop", "auto_star", "guide"].includes(button.dataset.guide)) openSub("live");
    for (const other of document.querySelectorAll(".buttons button")) other.disabled = true;
    drawActivity();
    try {
      const send = () => api("guide/action", { action: button.dataset.guide });
      if (button.dataset.guide === "stop") {
        showStopping(true); // at once, and it stays until the Pi says capture has ended
        await send().catch((e) => { showStopping(false); throw e; });
      } else {
        await press(button, send);
      }
    } finally {
      pending = null;
      await refreshGuide();
    }
  }, "Done");
}

let pending = null;   // a button press the Pi has not answered yet
let sample = null;    // the latest activity report and when it arrived
let asking = false;
let heard = performance.now();

async function askActivity() {
  if (asking || $("#guide-tab").hidden || $("#app").hidden) {
    if (!asking) heard = performance.now();
    return;
  }
  asking = true;
  const sent = performance.now();
  try {
    const data = await api("guide/activity");
    heard = performance.now();
    sample = { data, at: heard, took: heard - sent };
  } catch { /* drawActivity reports the silence */ } finally {
    asking = false;
  }
}

// What the camera is doing right now, carried forward between reports.
function describeActivity(now) {
  const secs = (s) => s.toFixed(s < 10 ? 1 : 0);
  if (pending) return ["busy", 1, `Sending “${pending.label}” to the Pi… ${secs((now - pending.at) / 1000)} s`];
  if (now - heard > 3000) return ["late", 1, `No answer from the unit for ${secs((now - heard) / 1000)} s`];
  if (!sample) return ["idle", 0, "Asking the Pi…"];
  const { data, at, took } = sample;
  const since = (now - at) / 1000;
  const slow = took > 700 ? ` · slow link (${secs(took / 1000)} s)` : "";
  if (!data.online) return ["late", 0, "PHD2 is not running"];
  if (data.stopping) return ["busy", 1, `Stopping: waiting for the current frame${slow}`];
  const running = ["Looping", "Calibrating", "Guiding", "LostLock"].includes(data.state);
  const every = data.interval ? ` · a frame every ${secs(data.interval)} s` : "";
  const e = data.exposure;
  if (e?.busy) {
    const elapsed = e.age + since;
    if (elapsed > e.duration + 10) return ["late", 1, `Camera busy for ${secs(elapsed)} s on a ${secs(e.duration)} s exposure${slow}`];
    const who = running ? "" : " (PHD2 is not asking: another program?)";
    return elapsed < e.duration
      ? ["exposing", elapsed / e.duration, `Exposing ${secs(elapsed)} of ${secs(e.duration)} s${every}${who}${slow}`]
      : ["busy", 1, `Reading out the frame${every}${slow}`];
  }
  if (e?.failed) return ["late", 0, `The camera reported a failed exposure${slow}`];
  if (!running) return ["idle", 0, `Camera idle${slow}`];
  const age = data.frame_age === null ? null : data.frame_age + since;
  if (age === null) return ["busy", 1, `Starting: waiting for the first frame${slow}`];
  return ["busy", 1, `Between exposures · last frame ${secs(age)} s ago${every}${slow}`];
}

function drawActivity() {
  const [kind, fraction, text] = describeActivity(performance.now());
  $("#activity").className = kind;
  $("#activity-fill").style.width = `${Math.min(1, fraction) * 100}%`;
  $("#activity-text").textContent = text;
}

setInterval(askActivity, 500);

// The Status tab's lamp: green only while frames are arriving on a locked star.
function guideLight(data) {
  if (!data) return ["off", "Guider status unknown: no answer from the unit"];
  const exposure = data.exposure?.duration || 1;
  const stale = data.frame_age !== null && data.frame_age > exposure + 10;
  if (!data.online) return ["off", "Not guiding: PHD2 is not running"];
  if (data.state === "LostLock") return ["lost", "Guide star lost"];
  if (data.state === "Calibrating") return ["working", "Calibrating"];
  if (data.state !== "Guiding") return ["off", "Not guiding"];
  return stale ? ["lost", `Guiding stalled: no frame for ${Math.round(data.frame_age)} s`]
    : ["on", "Guiding"];
}

async function refreshLight() {
  if ($("#status-tab").hidden || $("#app").hidden) return;
  let data = null;
  try {
    data = await api("guide/activity", undefined, AbortSignal.timeout(3000));
  } catch { /* shown as unknown */ }
  const [kind, text] = guideLight(data);
  $("#guide-light").className = kind;
  $("#guide-light-text").textContent = text;
}
setInterval(refreshLight, 1000);
setInterval(() => { if (!$("#guide-tab").hidden) drawActivity(); }, 100);

function showLink() {
  const st4 = $("#guide-setup").link.value === "st4";
  $("#mount-label").textContent = st4 ? "Mount, for pointing information (optional)" : "Mount";
  $("#link-note").textContent = st4
    ? "The camera sends the corrections. Choosing the mount too lets PHD2 allow for where it points."
    : "Use this when the mount's driver is running here. No guide cable is needed.";
}
$("#guide-setup").link.onchange = showLink;
$("#guide-setup").camera.onchange = () => act(readPixelSize);
$("#guide-setup").oninput = (event) => { event.currentTarget.dataset.touched = "yes"; };
for (const tab of document.querySelectorAll("[data-sub]")) tab.onclick = () => openSub(tab.dataset.sub);
openSub("equipment");
$("#guide-frame").onclick = (e) => act(() => press(e.currentTarget, showFrame));
$("#frame").onclick = (event) => {
  const image = event.target;
  const scale = (image.naturalWidth / image.clientWidth) * frameStep;
  act(() => selectStar(event.offsetX * scale, event.offsetY * scale,
    (event.offsetX / image.clientWidth) * 100, (event.offsetY / image.clientHeight) * 100),
  "Star selected");
};
$("#exposure").onchange = (event) =>
  act(() => api("guide/exposure", { ms: Number(event.target.value) }), "Exposure set");
$("#load-settings").onclick = (e) => act(() => press(e.currentTarget, loadSettings));
$("#dark-camera").onchange = () => act(showCameraSettings);
$("#darks").onsubmit = (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target));
  const button = event.submitter || event.target.querySelector("button");
  act(() => press(button, () => api("guide/darks", {
    min_ms: Number(data.min_ms), max_ms: Number(data.max_ms), frames: Number(data.frames),
  })), "Building darks");
};
$("#darks-cancel").onclick = (e) => act(() =>
  press(e.currentTarget, () => api("guide/darks", { cancel: true })), "Cancelling");
function base64Of(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1] || "");
    reader.onerror = () => reject(new Error(`Could not read ${file.name}`));
    reader.readAsDataURL(file);
  });
}

// One request per file, so neither the phone nor the Pi holds them all at once.
// act() clears the message when done, and this one has a result worth keeping.
$("#darks-import").onclick = async (event) => {
  const button = event.currentTarget;
  try {
    await press(button, async () => {
      const files = [...$("#dark-files").files];
      if (!files.length) throw new Error("Choose the dark frames first");
      await api("guide/dark_clear", {});
      for (const [i, file] of files.entries()) {
        say(`Sending ${i + 1} of ${files.length}`);
        await api("guide/dark_file", { data: await base64Of(file) });
      }
      say((await api("guide/dark_import", {})).message);
    });
  } catch (e) {
    say(e.message, true);
  }
};

$("#guide-setup").onsubmit = (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target));
  const button = event.submitter || event.target.querySelector("button");
  act(() => press(button, () => api("guide/setup", {
    ...data, pixel_size: Number(data.pixel_size), focal_length: Number(data.focal_length),
    binning: Number(data.binning || 1),
  })).then(showProfiles), "Saved. PHD2 is restarting.");
};

setInterval(() => {
  if (!$("#guide-tab").hidden && !$("#app").hidden) refreshGuide().catch((e) => say(e.message, true));
}, 1500);
