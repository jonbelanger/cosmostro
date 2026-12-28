"use strict";
// The Devices tab, laid out like the INDI control panel: a tab per device, a tab per
// property group, a row per property. Uses $, api, act, element and say from app.js.
const DRIVERS = "+ Drivers";
const MARKS = { Idle: "○", Ok: "●", Busy: "◐", Alert: "✕" };
let catalogLoaded = false;
let chosenDevice = null;
let chosenGroup = {};  // device -> group
let drawn = "";        // what the rows on screen were built from
let rows = [];         // one update function per row
const drafts = {};     // typed but not yet sent, kept across redraws

async function loadCatalog() {
  const { drivers } = await api("indi/catalog");
  const groups = new Map();
  for (const d of drivers) {
    if (!groups.has(d.group)) {
      const group = document.createElement("optgroup");
      group.label = d.group;
      groups.set(d.group, group);
    }
    groups.get(d.group).append(new Option(d.label, d.driver));
  }
  $("#driver").replaceChildren(...groups.values());
  catalogLoaded = true;
}

function tabs(holder, names, chosen, choose, label = (n) => n) {
  const key = JSON.stringify([names, chosen, names.map(label)]);
  if (holder.dataset.key === key) return;  // redrawing would swallow a tap in progress
  holder.dataset.key = key;
  holder.replaceChildren(...names.map((name) => {
    const button = element("button", label(name), () => choose(name));
    button.setAttribute("role", "tab");
    button.setAttribute("aria-selected", name === chosen);
    return button;
  }));
}

let refreshing = null;
function refreshDevices() {
  // Taps and the timer share one request at a time; a tap gets a fresh one afterwards.
  refreshing = (refreshing || Promise.resolve()).catch(() => {}).then(drawDevices);
  return refreshing;
}

async function drawDevices() {
  if (!catalogLoaded) await loadCatalog();
  const data = await api("indi");
  $("#indi-state").textContent = data.online ? "" : "The INDI server is not running.";
  const names = data.devices.map((d) => d.name);
  const connected = new Set(data.devices.filter((d) => d.connected).map((d) => d.name));
  if (!names.includes(chosenDevice) && chosenDevice !== DRIVERS) chosenDevice = names[0] || null;
  const device = chosenDevice || DRIVERS;
  tabs($("#indi-devices"), [...names, DRIVERS], device, (name) => {
    chosenDevice = name;
    act(refreshDevices);
  }, (name) => name === DRIVERS ? name : `${connected.has(name) ? "●" : "○"} ${name}`);

  $("#indi-drivers").hidden = device !== DRIVERS;
  $("#indi-panel").hidden = device === DRIVERS;
  drawDrivers(data.saved);
  const messages = data.messages.filter((m) => device === DRIVERS || m.startsWith(device + ":"));
  $("#indi-log").replaceChildren(...messages.slice(-5).map((text) => element("li", text)));
  if (device !== DRIVERS) await drawPanel(device);
  await drawAlpaca();
}

async function drawAlpaca() {
  const { port, devices } = await api("alpaca");
  $("#alpaca").hidden = !port;
  if (!port) return;
  // The address this page was reached by is one the Alpaca server answers to as well.
  $("#alpaca-address").textContent = `Address ${location.hostname}, port ${port}`;
  $("#alpaca-devices").replaceChildren(...devices.flatMap((d) =>
    [element("dt", `${d.type} ${d.number}`), element("dd", d.name)]));
}

function drawDrivers(saved) {
  const key = JSON.stringify(saved);
  if ($("#drivers").dataset.key === key) return;
  $("#drivers").dataset.key = key;
  $("#drivers").replaceChildren(...saved.map((driver) => {
    const li = element("li", "");
    li.append(element("span", driver), element("button", "Remove", () => act(async () => {
      await api("indi/driver", { driver, action: "stop" });
      await refreshDevices();
    }, "Driver removed")));
    return li;
  }));
}

async function drawPanel(device) {
  const { properties } = await api("indi/properties", { device });
  const shown = properties.filter((p) => p.kind !== "BLOB");
  const groups = [...new Set(shown.map((p) => p.group))];
  if (!groups.includes(chosenGroup[device])) chosenGroup[device] = groups[0];
  const group = chosenGroup[device];
  tabs($("#indi-groups"), groups, group, (name) => {
    chosenGroup[device] = name;
    act(refreshDevices);
  });
  const list = shown.filter((p) => p.group === group);
  const shape = JSON.stringify([device, list.map((p) => [p.name, p.label, p.perm,
    Object.entries(p.elements).map(([key, item]) => [key, item.label])])]);
  if (shape !== drawn) {
    drawn = shape;
    rows = list.map((p) => propertyRow(device, p));
    $("#indi-properties").replaceChildren(...rows.map((row) => row.node));
  }
  list.forEach((property, i) => rows[i].update(property));
}

// INDI numbers carry a printf format; %m means degrees or hours, minutes and seconds.
function formatNumber(value, format) {
  const x = Number(value);
  if (value === "" || !Number.isFinite(x)) return value;
  const sexagesimal = /%\d*\.?(\d*)m/.exec(format || "");
  if (sexagesimal) {
    const [parts, decimals] =
      { 3: [1, 0], 5: [1, 1], 6: [2, 0], 8: [2, 1], 9: [2, 2] }[sexagesimal[1]] || [2, 0];
    const scale = 60 ** parts * 10 ** decimals;
    let ticks = Math.round(Math.abs(x) * scale);
    const whole = Math.floor(ticks / scale);
    ticks = (ticks % scale) / 10 ** decimals;
    const minutes = parts === 2 ? Math.floor(ticks / 60) : ticks;
    const pad = (n, d) => n.toFixed(d).padStart(d ? d + 3 : 2, "0");
    const rest = parts === 2 ? `${pad(minutes, 0)}:${pad(ticks % 60, decimals)}` : pad(minutes, decimals);
    return `${x < 0 ? "-" : ""}${whole}:${rest}`;
  }
  const fixed = /%[-+ 0#]*\d*\.(\d*)l?f/.exec(format || "");
  return fixed ? x.toFixed(Number(fixed[1])) : String(Number(x.toPrecision(10)));
}

function mark(state) {
  const node = element("span", MARKS[state] || MARKS.Idle);
  node.className = `state ${state}`;
  node.title = node.ariaLabel = state;
  return node;
}

function propertyRow(device, property) {
  const form = document.createElement("form");
  form.className = "prop";
  const head = element("div", "");
  const state = element("span", "");
  head.append(state, element("strong", property.label));
  const body = element("div", "");
  form.append(head, body);
  const writable = property.perm !== "ro" && property.kind !== "Light";
  const entries = Object.entries(property.elements);
  const updates = [];
  const send = (values) => act(async () => {
    if (property.name === "CONNECTION") {
      await api("indi/connect", { device, connect: values.CONNECT === "On" });
    } else {
      await api("indi/set", { device, property: property.name, values });
    }
    for (const key of Object.keys(values)) delete drafts[`${device}|${property.name}|${key}`];
    await new Promise((resolve) => setTimeout(resolve, 500));
    await refreshDevices();
  }, "Sent");

  if (property.kind === "Switch" && property.rule !== "AnyOfMany" && entries.length > 4) {
    const select = document.createElement("select");
    select.name = property.name;
    select.disabled = !writable;
    select.append(...entries.map(([key, item]) => new Option(item.label, key)));
    select.onchange = () => send({ [select.value]: "On" });
    body.append(select);
    updates.push((elements) => {
      if (document.activeElement === select) return;
      select.value = Object.keys(elements).find((k) => elements[k].value === "On") || "";
    });
  } else if (property.kind === "Switch") {
    body.className = "switches";
    for (const [key, item] of entries) {
      let on = false;
      // One-of-many switches only ever turn on; independent ones toggle.
      const button = element("button", item.label, () =>
        send({ [key]: property.rule === "AnyOfMany" && on ? "Off" : "On" }));
      button.disabled = !writable;
      body.append(button);
      updates.push((elements) => {
        on = elements[key].value === "On";
        button.setAttribute("aria-pressed", on);
      });
    }
  } else {
    for (const [key, item] of entries) {
      const line = element("div", "");
      line.className = "element";
      line.append(element("span", item.label));
      if (property.kind === "Light") {
        const light = element("span", "");
        line.append(light);
        updates.push((elements) => light.replaceChildren(mark(elements[key].value)));
      } else {
        const format = (p) => property.kind === "Number" ? formatNumber(p.value, p.format) : p.value;
        if (property.perm !== "wo") {
          const output = document.createElement("output");
          line.append(output);
          updates.push((elements) => { output.textContent = format(elements[key]); });
        }
        if (writable) {
          const input = document.createElement("input");
          const draft = `${device}|${property.name}|${key}`;
          Object.assign(input, { name: key, autocapitalize: "none", ariaLabel: `New ${item.label}` });
          input.oninput = () => { drafts[draft] = input.value; };
          line.append(input);
          updates.push((elements) => {
            if (document.activeElement === input) return;
            input.value = drafts[draft] ?? (property.perm === "wo" ? "" : format(elements[key]));
          });
        }
      }
      body.append(line);
    }
    if (writable) body.append(element("button", "Set"));
  }
  form.onsubmit = (event) => {
    event.preventDefault();
    // Untouched number fields are rounded for display, so send their true values.
    const values = {};
    for (const input of body.querySelectorAll("input")) {
      const value = drafts[`${device}|${property.name}|${input.name}`]
        ?? (property.perm === "wo" ? "" : latest[input.name].value);
      if (value !== "" || property.kind === "Text") values[input.name] = value;
    }
    send(values);
  };
  let latest = property.elements;
  return {
    node: form,
    update(current) {
      latest = current.elements;
      state.replaceChildren(mark(current.state));
      for (const update of updates) update(current.elements);
    },
  };
}

$("#indi-save").onclick = () =>
  act(() => api("indi/save", { device: chosenDevice }), "Saved on the appliance");

$("#add-driver").onclick = () => act(async () => {
  await api("indi/driver", { driver: $("#driver").value, action: "start" });
  setTimeout(() => act(refreshDevices), 1500);
}, "Driver added. It will start again after a reboot.");

setInterval(() => {
  if (!$("#devices-tab").hidden && !$("#app").hidden) refreshDevices().catch((e) => say(e.message, true));
}, 1500);
