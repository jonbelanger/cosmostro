"use strict";
const message = document.querySelector("#message");
document.querySelector("#done").onclick = async () => {
  try {
    const response = await fetch("/api/portal/done", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Cosmostro": "1" },
      body: "{}",
    });
    if (!response.ok) throw new Error();
    message.textContent = "Done. If this window stays open, close it.";
  } catch (e) {
    message.textContent = "That did not reach the telescope. Try again.";
  }
};
document.querySelector("#signin").onsubmit = async (event) => {
  event.preventDefault();
  const form = event.target, button = form.querySelector("button");
  button.disabled = true;
  message.textContent = "Signing in…";
  try {
    const response = await fetch("/api/portal/login", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Cosmostro": "1" },
      body: JSON.stringify(Object.fromEntries(new FormData(form))),
    });
    if (!response.ok) throw new Error((await response.json()).error);
    form.hidden = true;
    document.querySelector("#signed-in").hidden = false;
    message.textContent = "";
  } catch (e) {
    message.textContent = e.message || "That did not reach the telescope. Try again.";
  } finally {
    button.disabled = false;
  }
};
document.querySelector("#leave").onclick = () => {
  const field = document.createElement("textarea");
  field.value = "https://192.168.4.1";
  document.body.append(field);
  field.select();
  const copied = document.execCommand("copy"); // the clipboard API needs https
  field.remove();
  if (!copied) message.textContent = "Could not copy. Type https://192.168.4.1 into your browser.";
  else document.querySelector("#done").click();
};
