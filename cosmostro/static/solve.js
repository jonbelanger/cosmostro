"use strict";
// Plate solving, on the Mount tab. Uses $, api, act, element, redraw and options.
let solveData = null;
let refused = "";  // why the last press was turned down: shown by the buttons, not only at the top
let pressed = "";  // which of those buttons it was

const solveCamera = () => $("#solve-camera").value;
const KINDS = { sync: "Synced", check: "Checked", centre: "Centring", return: "Went back" };
const apart = (minutes) => minutes < 120 ? `${minutes.toFixed(1)}′` : `${(minutes / 60).toFixed(1)}°`;

// RA in hours and Dec in degrees, written as a hand controller does.
function sexagesimal(value) {
  const total = Math.round(Math.abs(value) * 3600);
  const two = (n) => String(n).padStart(2, "0");
  return [Math.floor(total / 3600), two(Math.floor(total / 60) % 60), two(total % 60)];
}
function skyPosition(ra, dec) {
  const [h, m, s] = sexagesimal(ra), [d, am, as] = sexagesimal(dec);
  return `RA ${h % 24}h ${m}m ${s}s, Dec ${dec < 0 ? "−" : "+"}${d}° ${am}′ ${as}″`;
}

function drawSolve(found) {
  solveData = found;
  const scope = found.telescope, last = found.points.at(-1);
  $("#solve-telescope").textContent = scope ? skyPosition(scope.ra, scope.dec) : "No mount connected";
  $("#solve-solved").textContent = last ? `${skyPosition(last.ra, last.dec)} (${clockTime(last.time)})` : "Nothing yet";
  options($("#solve-camera"), found.cameras.map((c) => c.name));
  const camera = found.cameras.find((c) => c.name === solveCamera());
  for (const [id, value] of [["#optics-focal", found.optics.focal || ""], ["#optics-factor", found.optics.factor]]) {
    if (document.activeElement !== $(id)) $(id).value = value;
  }
  const download = found.download;
  const wanted = camera && camera.database;
  const missing = !!camera?.missing;
  const star_data = wanted && `${wanted.toUpperCase()} star database`;
  const words = !camera ? "Connect the main camera on the Devices tab."
    : !found.optics.focal ? "Enter the focal length."
    : camera.problem ? camera.problem
    : !camera.field ? "The camera has not said how big it is."
    : `Picture is ${camera.field.toFixed(2)}° tall. `
      + (missing ? `It needs the ${star_data}, which is not downloaded.` : "Solver ready.")
      + (camera.practice ? " Practice: this is the simulator camera, so solve answers are made up. The mount still really moves and syncs." : "");
  const failed = download.database === wanted ? download.error : "";  // not an old one for another size
  $("#solve-field").textContent = failed || words;
  $("#solve-field").className = failed || camera?.problem ? "bad" : "hint";
  const install = $("#solve-install");
  install.hidden = !missing && !download.running;
  install.disabled = download.running;
  install.textContent = download.running ? `Downloading: ${download.done} of ${download.total} MB`
    : missing ? `Download ${found.installed.length ? `the ${star_data}` : "the solver"} (${found.sizes[wanted]} MB, needs internet)` : "";
  const star = $("#solve-star");
  if (document.activeElement !== star) {
    const chosen = star.value;
    redraw(star, JSON.stringify(found.stars), () => [new Option("Choose a star", ""),
      ...found.stars.map((s) => new Option(s.altitude === null ? s.name : `${s.name}, ${s.altitude}° up`, s.name))]);
    star.value = found.stars.some((s) => s.name === chosen) ? chosen : "";
  }
  const ready = !!camera?.field && !missing && !camera.problem && !found.busy;
  $("#solve-centre").disabled = !ready || !star.value;
  $("#solve-sync").disabled = !ready;
  $("#solve-check").disabled = !ready;
  for (const id of ["#solve-stop", "#sync-stop"]) $(id).disabled = !found.busy;
  // What happened is said under the buttons that asked for it.
  const job = refused ? pressed : found.job || pressed;
  const here = ["sync", "check", "return"].includes(job) ? "#sync-message"
    : ["accept", "forget"].includes(job) ? "#accept-message" : "#solve-message";
  const waiting = !ready && !found.busy ? "Finish step 1 first." : "";
  for (const id of ["#solve-message", "#sync-message", "#accept-message"]) {
    const text = id === here ? refused || found.message : "";
    $(id).textContent = text || (id === "#solve-message" ? waiting : "");
    $(id).className = text && (refused || found.bad) ? "bad" : text ? "" : "hint";
  }
  const align = found.alignment, done = align.stars.length;
  $("#solve-accept").disabled = !align.centred || found.busy;
  $("#solve-accept").textContent = align.centred ? `I pressed Align on ${align.centred}` : "I pressed Align";
  $("#accept-practice").hidden = !camera?.practice;
  $("#align-state").textContent = done >= align.needed ? `Aligned on ${align.stars.join(" and ")}.`
    : done ? `${done} of ${align.needed} stars accepted: ${align.stars.join(", ")}.` : "No stars accepted yet.";
  $("#solve-forget").disabled = found.busy || (!done && !align.centred);
  // Amber while the picture is taken and solved, green with a tick while the telescope slews.
  for (const what of ["centre", "sync", "check"]) {
    const button = $("#solve-" + what), mine = found.doing === what || (what === "sync" && found.doing === "return");
    button.classList.toggle("sent", mine && !found.moving);
    button.classList.toggle("done", mine && found.moving);
  }
  redraw($("#solve-points"), JSON.stringify([found.points, ready]), () => found.points.slice().reverse().map((p) => {
    const what = [KINDS[p.kind], p.label].filter(Boolean).join(" ");
    const line = element("li", `${clockTime(p.time)}  ${what}: `
      + (p.kind === "centre" ? `${apart(p.error)} from the star ` : `mount ${apart(p.error)} off `));
    if (p.kind === "sync") {
      const back = element("button", "Go back", () => solveDo("return", { point: p.time }));
      back.disabled = !ready;
      line.append(back);
    }
    return line;
  }));
}

async function refreshSolve() {
  drawSolve(await api("solve"));
}

function solveDo(what, extra) {
  const body = what === "stop" || what === "forget" ? {} : { camera: solveCamera(), seconds: Number($("#solve-seconds").value), ...extra };
  refused = "";
  if (what !== "stop") pressed = what;
  act(async () => {
    try { await api("solve/" + what, body); } catch (e) { refused = e.message; throw e; }
    finally { await refreshSolve(); }
    if (what === "accept" || what === "forget") await refreshSite();
  });
}

function saveOptics() {
  const focal = Number($("#optics-focal").value), factor = Number($("#optics-factor").value || 1);
  if (!focal) return;
  act(async () => { await api("solve/optics", { focal, factor }); await refreshSolve(); });
}

$("#optics-focal").onchange = saveOptics;
$("#optics-factor").onchange = saveOptics;
$("#solve-camera").onchange = () => drawSolve(solveData);
$("#solve-star").onchange = () => { $("#solve-star").blur(); drawSolve(solveData); };
$("#solve-install").onclick = () => {
  const camera = solveData.cameras.find((c) => c.name === solveCamera());
  act(async () => { await api("solve/install", { database: camera.database }); await refreshSolve(); });
};
$("#solve-centre").onclick = () => {
  if (confirm(`Centre ${$("#solve-star").value}? The mount will move by itself. Keep cables and tripod clear.`)) {
    solveDo("centre", { star: $("#solve-star").value });
  }
};
// These solve wherever the telescope is now, so the star chosen for centring has no part in them.
$("#solve-sync").onclick = () => solveDo("sync");
$("#solve-check").onclick = () => solveDo("check");
$("#solve-accept").onclick = () => solveDo("accept");
$("#solve-forget").onclick = () => {
  if (confirm("Forget the accepted stars? The mount itself is not changed.")) solveDo("forget");
};
for (const id of ["#solve-stop", "#sync-stop"]) $(id).onclick = () => solveDo("stop");
document.querySelector('[data-tab="mount"]').addEventListener("click", () => act(refreshSolve));
setInterval(() => { if ($("#solve").offsetParent) refreshSolve().catch(() => {}); }, 1000);
