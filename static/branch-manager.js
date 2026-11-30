"use strict";

const manager = document.getElementById("manager");
const login = document.getElementById("owner");
const workspace = document.getElementById("workspace");
const editor = document.getElementById("editor");
const picker = document.getElementById("branch-select");
const pageLink = document.getElementById("page-link");
const proof = document.getElementById("proof");
const record = document.getElementById("dns-record");
const proofState = document.getElementById("proof-state");
const telegram = document.getElementById("telegram");
const api = "/api/me/agent-profiles";
let pages = [];
let requestId;

function display(id) {
  const page = pages.find(item => item.id === id);
  editor.reset();
  for (const input of editor.querySelectorAll("[name]")) {
    if (page) input.value = Array.isArray(page[input.name]) ? page[input.name].join(", ") : page[input.name] ?? "";
  }
  requestId = crypto.randomUUID();
  pageLink.hidden = !page;
  if (page) {
    pageLink.href = page.page_path + "?lang=" + encodeURIComponent(document.documentElement.lang);
    pageLink.textContent = manager.dataset.saved;
  }
  proof.hidden = !page?.website;
  record.textContent = "";
  proofState.textContent = page?.domain_verified_at ? manager.dataset.verified : "";
  editor.querySelector("output").textContent = "";
}

function choices(id) {
  picker.replaceChildren(new Option(manager.dataset.new, ""));
  for (const page of pages) picker.add(new Option(page.name, page.id));
  picker.value = id;
  display(id);
}

login.elements.api_key.addEventListener("input", () => {
  workspace.hidden = true;
  if (telegram) {
    telegram.hidden = true;
    telegram.removeAttribute("href");
  }
  pages = [];
  choices("");
  login.querySelector("[data-result]").textContent = "";
  login.querySelector("[data-key-status]").textContent = "";
});

login.addEventListener("submit", async event => {
  event.preventDefault();
  const key = login.elements.api_key.value.trim();
  const status = login.querySelector("[data-result]");
  status.textContent = "";
  try {
    const result = await requestJson(api, "GET", undefined, key);
    const account = telegram ? await requestJson("/api/keys/me", "GET", undefined, key) : null;
    if (key !== login.elements.api_key.value.trim()) return;
    pages = result;
    if (account && telegram) {
      telegram.href = "https://t.me/RoomComm_bot?start=" + encodeURIComponent(account.verify_code);
      telegram.hidden = false;
    }
    choices(pages[0]?.id || "");
    workspace.hidden = false;
  } catch (error) {
    status.textContent = error.message;
  }
});

picker.addEventListener("change", () => display(picker.value));
editor.addEventListener("submit", async event => {
  event.preventDefault();
  const submit = editor.querySelector("button.submit");
  const key = login.elements.api_key.value.trim();
  const id = picker.value;
  const fields = Object.fromEntries([...new FormData(editor)].filter(([, value]) => value !== ""));
  fields.capabilities = (fields.capabilities || "").split(",").map(tag => tag.trim()).filter(Boolean);
  submit.disabled = picker.disabled = true;
  try {
    const url = id ? api + "/" + id : api + "?request_id=" + requestId;
    const page = await requestJson(url, id ? "PUT" : "POST", fields, key);
    if (key !== login.elements.api_key.value.trim()) return;
    pages = [...pages.filter(item => item.id !== page.id), page];
    choices(page.id);
    pageLink.focus();
  } catch (error) {
    editor.querySelector("output").textContent = error.message;
  } finally {
    submit.disabled = picker.disabled = false;
  }
});

async function dnsRecord(check) {
  const id = picker.value;
  const key = login.elements.api_key.value.trim();
  const buttons = proof.querySelectorAll("button");
  buttons.forEach(button => { button.disabled = true; });
  try {
    const data = await requestJson(api + "/" + id + "/verification", check ? "POST" : "GET", undefined, key);
    if (id !== picker.value || key !== login.elements.api_key.value.trim()) return;
    record.textContent = [data.name, data.type, data.value].join("  ");
    proofState.textContent = data.verified_at ? manager.dataset.verified : check ? manager.dataset.pending : "";
  } catch (error) {
    proofState.textContent = error.message;
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}
document.getElementById("record").addEventListener("click", () => dnsRecord(false));
document.getElementById("check").addEventListener("click", () => dnsRecord(true));
