"use strict";

document.querySelector(".search-form")?.addEventListener("formdata", ({ formData }) => {
  for (const [name, value] of [...formData]) {
    if (value === "") formData.delete(name);
  }
});

for (const details of document.querySelectorAll("details.coords")) {
  const inputs = details.querySelectorAll("input");
  const lat = details.querySelector('[name="latitude"]');
  const lon = details.querySelector('[name="longitude"]');
  const syncCoordinates = () => {
    const usingCoordinates = [...inputs].some(input => input.value !== "");
    lat.required = lon.required = usingCoordinates;
  };
  // A branch picker can also fill or reset these fields programmatically.
  details.addEventListener("input", syncCoordinates);
  details.closest("form").addEventListener("focusin", syncCoordinates);
  details.addEventListener("invalid", () => { details.open = true; }, true);
  syncCoordinates();
}

async function requestJson(url, method, payload, key) {
  const headers = { "Content-Type": "application/json" };
  if (key) headers.Authorization = "Bearer " + key;
  const response = await fetch(url, { method, headers, body: JSON.stringify(payload) });
  const data = await response.json();
  if (!response.ok && !(response.status === 409 && data.room_uuid)) {
    throw new Error(data.detail || response.statusText);
  }
  return data;
}

for (const issue of document.querySelectorAll("[data-issue]")) {
  const form = issue.form;
  const key = form.elements.api_key;
  const status = form.querySelector("[data-key-status]");

  issue.addEventListener("click", async () => {
    if (key.value) return key.focus();
    issue.disabled = true;
    try {
      const data = await requestJson("/api/keys", "POST", {});
      key.type = "text";
      key.value = data.key;
      key.dispatchEvent(new Event("input"));
      key.select();
      status.textContent = document.body.dataset.saveKey;
    } catch (error) {
      status.textContent = error.message;
    } finally {
      issue.disabled = false;
    }
  });
}

for (const form of document.querySelectorAll("[data-endpoint]")) {
  const key = form.elements.api_key;
  const result = form.querySelector("[data-result]");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const submit = form.querySelector(".submit");
    const fields = new FormData(form);
    fields.delete("api_key");
    const payload = Object.fromEntries([...fields].filter(([, value]) => value !== ""));
    result.replaceChildren();
    submit.disabled = true;
    try {
      const data = await requestJson(form.dataset.endpoint, form.dataset.method, payload, key.value.trim());
      const link = document.createElement("a");
      link.href = "/" + data.room_uuid;
      link.textContent = form.dataset.success;
      result.append(link);
    } catch (error) {
      result.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  });
}
