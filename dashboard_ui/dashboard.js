const elements = {
  modePill: document.querySelector("#modePill"),
  statePill: document.querySelector("#statePill"),
  serverMode: document.querySelector("#serverMode"),
  userEmail: document.querySelector("#userEmail"),
  role: document.querySelector("#role"),
  workerUrl: document.querySelector("#workerUrl"),
  pid: document.querySelector("#pid"),
  torch: document.querySelector("#torch"),
  modelName: document.querySelector("#modelName"),
  backend: document.querySelector("#backend"),
  device: document.querySelector("#device"),
  lastChanged: document.querySelector("#lastChanged"),
  message: document.querySelector("#message"),
  output: document.querySelector("#output"),
  logs: document.querySelector("#logs"),
  logPath: document.querySelector("#logPath"),
  startBtn: document.querySelector("#startBtn"),
  stopBtn: document.querySelector("#stopBtn"),
  activateBtn: document.querySelector("#activateBtn"),
  deactivateBtn: document.querySelector("#deactivateBtn"),
  refreshBtn: document.querySelector("#refreshBtn"),
  sendBtn: document.querySelector("#sendBtn"),
  clearBtn: document.querySelector("#clearBtn"),
  logsBtn: document.querySelector("#logsBtn"),
  prompt: document.querySelector("#prompt"),
  maxTokens: document.querySelector("#maxTokens")
};

const adminOnlyElements = document.querySelectorAll("[data-admin-only]");
const STATUS_REFRESH_INTERVAL_MS = 2000;

let currentStatus = null;
let statusRefreshInFlight = false;
let statusRefreshFailed = false;
let streamDone = false;

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    credentials: "include",
    ...options
  });

  if (!response.ok) {
    throw new Error(await responseErrorMessage(response));
  }

  if (!isJsonResponse(response)) {
    throw new Error(await responseErrorMessage(response));
  }

  return response.json();
}

async function responseErrorMessage(response) {
  const fallback = `${response.status} ${response.statusText}`;
  const text = await response.text();

  if (!text) return fallback;

  if (isHtmlResponse(response, text)) {
    return htmlErrorMessage(text, fallback);
  }

  try {
    const parsed = JSON.parse(text);
    return parsed.error || parsed.message || fallback;
  } catch {
    return text;
  }
}

function isHtmlResponse(response, text) {
  const contentType = response.headers.get("Content-Type") || "";
  return contentType.includes("text/html") || isHtmlText(text);
}

function isHtmlText(text) {
  return /^\s*<!doctype html/i.test(text) || /^\s*<html/i.test(text) || /<title[^>]*>[\s\S]*<\/title>/i.test(text);
}

function isEventStreamResponse(response) {
  return (response.headers.get("Content-Type") || "").includes("text/event-stream");
}

function isJsonResponse(response) {
  return (response.headers.get("Content-Type") || "").includes("application/json");
}

function htmlErrorMessage(text, fallback) {
  const title = stripTags(text.match(/<title[^>]*>([\s\S]*?)<\/title>/i)?.[1] || "");

  if (/cloudflare/i.test(text) && /bad gateway|502/i.test(text)) {
    return `${fallback}: Cloudflare Bad Gateway. The dashboard origin or worker proxy did not return a valid response.`;
  }

  return title ? `${fallback}: ${title}` : `${fallback}: server returned an HTML error page.`;
}

function stripTags(text) {
  return text.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
}

function renderStatus(status) {
  currentStatus = status;

  const active = status.active !== false;
  const canAdmin = Boolean(status.admin);
  const canUseDashboard = dashboardUser(status);
  const ready = Boolean(status.ready ?? status.health);

  setPill(elements.modePill, active ? "Active" : "Inactive", active ? "on" : "off");
  setPill(elements.statePill, workerStateText(status, ready), workerStateClass(status, ready));
  setAdminVisibility(canAdmin);

  elements.serverMode.textContent = active ? "Active" : "Inactive";
  elements.userEmail.textContent = status.userEmail || (status.adminConfigured ? "-" : "local");
  elements.role.textContent = canAdmin ? "Admin" : (canUseDashboard ? "User" : "Visitor");
  elements.workerUrl.textContent = status.workerUrl || "-";
  elements.pid.textContent = status.pid || "-";
  elements.torch.textContent = status.health?.torch || "-";
  elements.modelName.textContent = status.health?.model || "-";
  elements.backend.textContent = status.health?.backend || "-";
  elements.device.textContent = status.health?.device || "-";
  elements.lastChanged.textContent = formatLastChanged(status);
  elements.logPath.textContent = canAdmin ? (status.logFile || "") : "";

  elements.startBtn.disabled = !canUseDashboard || status.running || !active;
  elements.stopBtn.disabled = !canUseDashboard || !status.running;
  elements.activateBtn.disabled = !canAdmin || active;
  elements.deactivateBtn.disabled = !canAdmin || !active;
  elements.sendBtn.disabled = !canUseDashboard || !ready || !active;
  elements.logsBtn.disabled = !canAdmin;
}

function setPill(element, text, stateClass) {
  element.textContent = text;
  element.className = `pill ${stateClass}`;
}

function workerStateText(status, ready) {
  if (ready) return "Running";
  if (status.running) return "Starting";
  return "Stopped";
}

function workerStateClass(status, ready) {
  if (ready) return "on";
  if (status.running) return "pending";
  return "off";
}

function setAdminVisibility(canAdmin) {
  adminOnlyElements.forEach((element) => {
    element.hidden = !canAdmin;
  });
}

function formatLastChanged(status) {
  if (!status.updatedAt) return "-";
  return `${status.updatedAt}${status.updatedBy ? ` by ${status.updatedBy}` : ""}`;
}

async function refresh() {
  const status = await requestJson("/api/status");
  renderStatus(status);
  statusRefreshFailed = false;
  return status;
}

async function refreshStatusQuietly() {
  if (statusRefreshInFlight) return;
  statusRefreshInFlight = true;

  try {
    await refresh();
  } catch (error) {
    if (!statusRefreshFailed) {
      elements.message.textContent = errorMessage(error);
      statusRefreshFailed = true;
    }
  } finally {
    statusRefreshInFlight = false;
  }
}

async function manualRefresh() {
  try {
    await refreshStatusQuietly();
  } catch {
    // refreshStatusQuietly already renders the readable error.
  }
}

async function refreshLogs() {
  const data = await requestJson("/api/logs");
  elements.logs.textContent = data.log || "";
  elements.logs.scrollTop = elements.logs.scrollHeight;
}

async function postAction(url, pendingMessage) {
  elements.message.textContent = pendingMessage;

  try {
    const data = await requestJson(url, { method: "POST" });
    if (data.status) renderStatus(data.status);
    elements.message.textContent = data.message || "Done.";
    if (canReadLogs()) await refreshLogs();
  } catch (error) {
    elements.message.textContent = errorMessage(error);
    await refresh().catch(() => {});
  }
}

async function startWorker() {
  await postAction("/api/start", "Starting worker...");
}

async function stopWorker() {
  await postAction("/api/stop", "Stopping worker...");
}

async function activateServer() {
  await postAction("/api/activate", "Activating server...");
}

async function deactivateServer() {
  await postAction("/api/deactivate", "Deactivating server...");
}

function parseSse(buffer, onData) {
  const events = buffer.replace(/\r\n/g, "\n").split("\n\n");
  const rest = events.pop();

  for (const event of events) {
    const lines = event.split("\n").filter((value) => value.startsWith("data: "));
    if (!lines.length) continue;
    onData(lines.map((line) => line.slice(6)).join("\n"));
  }

  return rest;
}

function appendStreamData(data) {
  if (data === "[DONE]") {
    streamDone = true;
    return;
  }

  let parsed;
  try {
    parsed = JSON.parse(data);
  } catch {
    throw new Error(invalidStreamDataMessage(data));
  }

  if (parsed.error) throw new Error(parsed.error);

  elements.output.textContent += parsed.text || parsed.choices?.[0]?.delta?.content || "";
  elements.output.scrollTop = elements.output.scrollHeight;
}

async function sendPrompt() {
  elements.sendBtn.disabled = true;
  elements.message.textContent = "Sending prompt...";

  try {
    await refresh();

    if (!currentStatus?.active) {
      elements.message.textContent = "Server is inactive.";
      return;
    }

    if (!currentStatus?.running) {
      elements.message.textContent = "Worker is not running.";
      return;
    }

    if (!currentStatus?.ready && !currentStatus?.health) {
      elements.message.textContent = "Worker is still loading or unavailable. Check the worker log.";
      return;
    }

    elements.output.textContent = "";
    streamDone = false;

    const maxNewTokens = normalizedMaxTokens();
    const response = await fetch("/api/chat/completions/stream", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: currentStatus.health?.model,
        prompt: elements.prompt.value,
        max_new_tokens: maxNewTokens,
        stream: true
      })
    });

    if (!response.ok) {
      throw new Error(await responseErrorMessage(response));
    }

    if (!isEventStreamResponse(response)) {
      throw new Error(await responseErrorMessage(response));
    }

    if (!response.body) {
      throw new Error("Streaming response body is unavailable.");
    }

    await readCompletionStream(response);

    if (!streamDone) {
      throw new Error("Streaming response ended before the completion marker.");
    }

    elements.message.textContent = elements.output.textContent
      ? "Prompt completed."
      : "Prompt completed with no output.";
  } catch (error) {
    const message = errorMessage(error);
    elements.message.textContent = message;
    if (!elements.output.textContent) elements.output.textContent = `Request failed: ${message}`;
  } finally {
    elements.sendBtn.disabled = !dashboardUser(currentStatus) || !workerReady(currentStatus) || !currentStatus?.active;
    if (canReadLogs()) refreshLogs().catch(() => {});
  }
}

function workerReady(status) {
  return Boolean(status?.ready ?? status?.health);
}

function invalidStreamDataMessage(data) {
  if (isHtmlText(data)) {
    return htmlErrorMessage(data, "Invalid streaming response");
  }

  return `Invalid stream data: ${compactText(data, 240)}`;
}

function compactText(text, maxLength) {
  const compacted = String(text).replace(/\s+/g, " ").trim();
  return compacted.length > maxLength ? `${compacted.slice(0, maxLength)}...` : compacted;
}

function dashboardUser(status) {
  return Boolean(status?.dashboardUser ?? (!status?.adminConfigured || status?.accessEmailHeaderPresent));
}

function canReadLogs() {
  return Boolean(currentStatus?.admin);
}

function normalizedMaxTokens() {
  const requested = Number.parseInt(elements.maxTokens.value, 10);
  const maxNewTokens = Number.isFinite(requested) ? Math.max(32, Math.min(requested, 2048)) : 512;
  elements.maxTokens.value = String(maxNewTokens);
  return maxNewTokens;
}

async function readCompletionStream(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    buffer += decoder.decode(value, { stream: true });
    buffer = parseSse(buffer, appendStreamData);
  }

  buffer += decoder.decode();
  if (buffer.trim()) {
    parseSse(`${buffer}\n\n`, appendStreamData);
  }
}

function errorMessage(error) {
  return error instanceof Error ? error.message : String(error);
}

function bindEvents() {
  elements.startBtn.addEventListener("click", startWorker);
  elements.stopBtn.addEventListener("click", stopWorker);
  elements.activateBtn.addEventListener("click", activateServer);
  elements.deactivateBtn.addEventListener("click", deactivateServer);
  elements.refreshBtn.addEventListener("click", manualRefresh);
  elements.sendBtn.addEventListener("click", sendPrompt);
  elements.clearBtn.addEventListener("click", () => {
    elements.output.textContent = "";
  });
  elements.logsBtn.addEventListener("click", refreshLogs);
}

function startStatusPolling() {
  window.setInterval(refreshStatusQuietly, STATUS_REFRESH_INTERVAL_MS);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshStatusQuietly();
  });
}

bindEvents();
refresh().then(() => {
  if (canReadLogs()) return refreshLogs();
}).catch((error) => {
  elements.message.textContent = errorMessage(error);
});
startStatusPolling();
