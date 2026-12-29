"use strict";
// Time and place: taken from the phone, given to the Pi, written to the mount.
// Uses $, api, act, element, say, show, openTab and load from app.js, press from guide.js.
// An iPad's browser calls itself a Mac; a Mac has no touch screen.
const phone = /Android|iPhone|iPad/i.test(navigator.userAgent) || !!navigator.userAgentData?.mobile
  || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
let siteTimer = null;
let siteData = null;
let tabChosen = false;  // once the user has picked a tab, do not move them

const MOUNT_WORDS = {
  ok: ["ok", "Accepted by the mount"],
  sending: ["wait", "Writing now"],
  unsupported: ["wait", "This mount driver does not offer it"],
  refused: ["bad", "Not accepted. A Celestron mount refuses once it is aligned: switch the mount off and on, wait for green here, then align."],
  changed: ["bad", "Differs: another program (KStars, for instance) has changed it"],
  silent: ["bad", "The mount driver did not answer"],
};
const SOURCES = { phone: "from GPS", entered: "typed in", saved: "a saved site" };

function sendClock(auto) {
  return api("clock", {
    epoch: Date.now() / 1000,
    zone: Intl.DateTimeFormat().resolvedOptions().timeZone || "",
    offset_minutes: -new Date().getTimezoneOffset(),
    auto,
  });
}

function position(place) {
  return `${Math.abs(place.lat).toFixed(4)}° ${place.lat < 0 ? "S" : "N"}, `
    + `${Math.abs(place.lon).toFixed(4)}° ${place.lon < 0 ? "W" : "E"}`;
}

// A lamp, a heading and a line of explanation. Red only for what needs doing.
function lamp(node, level, title, detail) {
  node.className = `lampline ${level}`;
  const words = element("span", "");
  words.append(element("strong", title), element("span", detail || ""));
  node.replaceChildren(element("i", ""), words);
}

function chip(id, level, text) {
  $(id).className = `chip ${level}`;
  $(id).textContent = text;
}

// What the guider is doing, visible from every tab.
const GUIDER = { Guiding: ["ok", "Guiding ✓"], Calibrating: ["wait", "Calibrating"], Looping: ["wait", "Looping"],
  Paused: ["wait", "Paused"], LostLock: ["bad", "Star lost"], Stopped: ["", "Not guiding"],
  Selected: ["wait", "Star chosen"] };

async function refreshGuider() {
  const found = await api("guide/activity");
  const [level, label] = !found.online ? ["bad", "PHD2 off"] : GUIDER[found.state] || ["wait", found.state];
  chip("#chip-guide", level, label);
}

// Redrawing only what changed keeps a tap in progress from being swallowed.
function redraw(node, key, make) {
  if (node.dataset.key === key) return;
  node.dataset.key = key;
  node.replaceChildren(...make());
}

function drawTime(clock) {
  const apart = clock.now - Date.now() / 1000;
  const off = phone && Math.abs(apart) > 30;
  const level = !clock.source ? "bad" : off ? "bad" : "ok";
  lamp($("#time-state"), level,
    !clock.source ? "The clock has not been set" : off ? "The clock and this device disagree" : "The clock is set",
    !clock.source ? "Press the button below on your phone or tablet."
      : off ? `${Math.round(Math.abs(apart))} seconds apart. Set it again.`
        : `From ${clock.source === "internet" ? "the internet" : "your phone or tablet"}. `
          + `${new Date(clock.now * 1000).toLocaleString()} ${clock.zone}`);
  chip("#chip-time", level, level === "ok" ? "Time ✓" : "Time ✕");
}

function drawPlace(place) {
  const level = !place ? "bad" : place.confirmed ? "ok" : "wait";
  lamp($("#place-state"), level,
    !place ? "No location" : place.confirmed ? (place.name || "Location is set") : "Still at this place?",
    place ? `${position(place)}, ${SOURCES[place.source]}`
      + (place.accuracy ? `, within ${place.accuracy} m` : "")
      + (place.confirmed ? "" : `. Last used ${new Date(place.at * 1000).toLocaleDateString()}; not sent to the mount until you say.`)
      : "Use GPS, paste coordinates, or pick a saved site.");
  chip("#chip-place", level, level === "ok" ? "Location ✓" : level === "wait" ? "Location ?" : "Location ✕");
  $("#place-confirm").hidden = !place || place.confirmed;
  $("#save-site").hidden = !place || !place.confirmed;
}

function drawMounts(data) {
  const mounts = data.mounts.filter((m) => m.connected);
  const lines = [];
  let level = mounts.length ? "ok" : "";
  for (const mount of mounts) {
    for (const [what, label] of [["time", "time"], ["place", "location"]]) {
      let [state, words] = MOUNT_WORDS[mount[what]] || ["wait",
        what === "time" ? "Waiting for the time from your phone or tablet" : "Waiting for a location"];
      lines.push([state, `${mount.name}: ${label}`, words]);
      if (state === "bad" || (state === "wait" && level === "ok")) level = state;
    }
  }
  if (!mounts.length) {
    lines.push(["", "No mount connected",
      "Connect it on the Devices tab once. It reconnects by itself after that, and gets the time and location each time."]);
  }
  redraw($("#mount-state"), JSON.stringify(lines), () => lines.map(([state, title, detail]) => {
    const node = element("div", "");
    lamp(node, state, title, detail);
    return node;
  }));
  $("#resend").hidden = !mounts.length;
  // The tick means aligned too: both stars accepted on the Mount tab.
  const align = data.alignment, waiting = level === "ok" && align && align.stars.length < align.needed;
  chip("#chip-mount", waiting ? "wait" : level, !mounts.length ? "No mount"
    : waiting ? `Align ${align.stars.length}/${align.needed}`
    : level === "ok" ? "Mount ✓" : level === "wait" ? "Mount …" : "Mount ✕");
}

function drawSites(sites) {
  redraw($("#sites"), JSON.stringify(sites), () => sites.map((s) => {
    const li = element("li", "");
    const words = element("span", "");
    words.append(element("strong", s.name), element("small", position(s)));
    const use = element("button", "Use", () => act(() => press(use, () => sitePost("use", { name: s.name }))));
    const drop = element("button", "Delete", () => {
      if (confirm(`Delete the saved site “${s.name}”?`)) act(() => sitePost("delete", { name: s.name }));
    });
    const buttons = element("span", "");
    buttons.append(use, drop);
    li.append(words, buttons);
    return li;
  }));
}

async function refreshSite() {
  siteData = await api("site");
  drawTime(siteData.clock);
  drawPlace(siteData.place);
  drawMounts(siteData);
  drawSites(siteData.sites);
  // Browsers only give a position to https pages.
  $("#gps").hidden = !(window.isSecureContext && navigator.geolocation);
  return siteData;
}

async function sitePost(what, body) {
  await api(`site/${what}`, body);
  await refreshSite();
}

function openSiteSub(name) {
  for (const tab of document.querySelectorAll("[data-place]")) {
    const selected = tab.dataset.place === name;
    tab.setAttribute("aria-selected", selected);
    $(`#place-${tab.dataset.place}`).hidden = !selected;
  }
}
for (const tab of document.querySelectorAll("[data-place]")) tab.onclick = () => openSiteSub(tab.dataset.place);
openSiteSub("gps");

function locate() {
  return new Promise((resolve, reject) => {
    $("#gps-note").textContent = "Waiting for GPS. Be outdoors; without internet a first fix can take a few minutes.";
    navigator.geolocation.getCurrentPosition(async ({ coords }) => {
      try {
        await sitePost("gps", { lat: coords.latitude, lon: coords.longitude, elev: coords.altitude, accuracy: coords.accuracy });
        $("#gps-note").textContent = "";
        resolve();
      } catch (e) { $("#gps-note").textContent = ""; reject(e); }
    }, (error) => {
      $("#gps-note").textContent = "";
      reject(new Error(error.code === 1
        ? "Location was refused. Allow it for this browser in the device's settings, or paste coordinates."
        : "This device gave no position. Try outdoors, or paste coordinates."));
    }, { enableHighAccuracy: true, timeout: 180000, maximumAge: 60000 });
  });
}

$("#gps").onclick = (e) => act(() => press(e.target, locate), "Location set from this device");
$("#set-clock").onclick = (e) => act(() => press(e.target, async () => {
  if (!phone && !confirm("This does not look like a phone or tablet. Set the unit's clock from this computer?")) return;
  await sendClock(false);
  await refreshSite();
}), "Time taken from this device");
$("#place-confirm").onclick = (e) => act(() => press(e.target, () => sitePost("confirm", {})));
$("#resend").onclick = (e) => act(() => press(e.target, () => sitePost("resend", {})));
$("#paste").onsubmit = (event) => {
  event.preventDefault();
  const form = event.target;
  act(() => press(form.querySelector("button"), async () => {
    await sitePost("enter", { coordinates: form.coordinates.value, elev: form.elev.value });
    form.reset();
  }), "Location set");
};
$("#save-site").onsubmit = (event) => {
  event.preventDefault();
  const form = event.target;
  act(() => press(form.querySelector("button"), async () => {
    await sitePost("save", { name: form.elements.label.value.trim() });
    form.reset();
  }), "Site saved");
};

for (const button of document.querySelectorAll("#chips button")) {
  button.onclick = () => {
    const place = button.id === "chip-guide" ? "guide" : "mount";
    tabChosen = true;
    openTab(place);
    if (place === "guide") act(openGuide);
    window.scrollTo(0, 0);
  };
}
for (const tab of document.querySelectorAll("[data-tab]")) tab.addEventListener("click", () => { tabChosen = true; });

// The phone is the authority: it sets the Pi's clock just by opening the page.
async function syncFromPhone() {
  if (!phone) return;
  try { await sendClock(true); } catch (e) { say(e.message, true); }
}

async function startSite() {
  await syncFromPhone();
  const data = await refreshSite();
  refreshGuider().catch(() => {});
  const ready = data.clock.source && data.place?.confirmed
    && data.mounts.every((m) => !m.connected || (m.time === "ok" && m.place === "ok"));
  if (!tabChosen) openTab(location.hash === "#site" || !ready ? "mount" : "status");
  clearInterval(siteTimer);
  siteTimer = setInterval(() => {
    if ($("#app").hidden) return;
    refreshSite().catch(() => {});
    refreshGuider().catch(() => {});
  }, 3000);
  // Over https with permission already given, a fresh fix needs no tap.
  if (phone && window.isSecureContext && !data.place?.confirmed) {
    const permission = await navigator.permissions?.query({ name: "geolocation" }).catch(() => null);
    if (permission?.state === "granted") act(locate);
  }
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && !$("#app").hidden) syncFromPhone().then(refreshSite).catch(() => {});
});

$("#restore").onsubmit = (event) => {
  event.preventDefault();
  const form = event.target;
  if (!confirm("Wipe everything and restart?\n\nERASED: passwords, hotspot settings, every saved Wi-Fi network, "
    + "wired settings, hostname, country, time zone, saved sites, guiding profiles, calibration, darks, "
    + "camera and mount driver settings. Nothing is kept.\n\n"
    + "The unit restarts. With Wi-Fi it comes back as the hotspot “cosmostro”, password “cosmostro”. Log in with admin / admin.")) return;
  act(() => press(form.querySelector("button"), async () => {
    await api("restore", { current: form.current.value });
    form.reset();
    clearInterval(timer);
    clearInterval(siteTimer);
    tabChosen = false;
    show("login");
  }), "Wiping and restarting. In a minute or two, join Wi-Fi “cosmostro” (password cosmostro), open https://192.168.4.1 and log in as admin / admin.");
};

load().catch(() => show("login"));
