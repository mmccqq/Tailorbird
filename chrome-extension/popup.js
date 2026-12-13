/* The popup: reads the current tab's posting, lets you check it, and sends it to Job Desk. */

const DEFAULT_BASE = "http://127.0.0.1:8765";
const $ = (id) => document.getElementById(id);
let base = DEFAULT_BASE;

const FROM_NOTES = {
  selection: "Taken from the text you selected.",
  linkedin: "Taken from the LinkedIn job panel.",
  "job data": "Taken from the site's job data.",
  page: "Taken from the page. Remove anything that isn't the posting.",
  "whole page":
    "Couldn't find the posting itself, so this is the whole page. Select the description on the page and click the icon again, or trim this text.",
};

function setStatus(text, kind = "") {
  const el = $("status");
  el.textContent = text;
  el.className = `status ${kind}`;
  el.hidden = !text;
}

function updateCount() {
  const n = $("description").value.trim().length;
  $("count").textContent = n ? `${n.toLocaleString()} characters` : "";
}

async function loadBase() {
  try {
    const saved = await chrome.storage.local.get("base");
    if (saved.base) base = saved.base;
  } catch (e) {
    /* use the default */
  }
  $("base").value = base;
}

async function jobDeskRunning() {
  try {
    const r = await fetch(`${base}/api/ping`, { cache: "no-store" });
    const data = await r.json();
    return r.ok && data.app === "Job Desk";
  } catch (e) {
    return false;
  }
}

async function readPage(tab) {
  try {
    const [injection] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: grabPosting });
    const got = injection && injection.result;
    if (got && got.text) {
      $("description").value = got.text.slice(0, 60000);
      $("note").textContent = FROM_NOTES[got.from] || "";
    } else {
      $("note").textContent = "Couldn't find any text. Paste the job description here.";
    }
  } catch (e) {
    $("note").textContent = "Chrome doesn't let extensions read this page. Paste the job description here.";
  }
  $("description").placeholder = "Paste the job description here";
  updateCount();
}

async function init() {
  await loadBase();
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const isWeb = tab && /^https?:/.test(tab.url || "");
  if (isWeb) $("url").value = tab.url;
  if (!(await jobDeskRunning())) {
    setStatus(`Job Desk isn't running at ${base}. Start it with ./run.sh in the jobdesk folder, then click the icon again.`, "bad");
  }
  if (isWeb) {
    await readPage(tab);
  } else {
    $("description").placeholder = "Paste the job description here";
    $("note").textContent = "This tab isn't a web page. Open the job posting first.";
  }
}

function showDuplicates(existing) {
  const list = $("dupes");
  list.replaceChildren();
  for (const job of existing) {
    const li = document.createElement("li");
    const a = document.createElement("a");
    a.href = job.page;
    a.textContent = job.company ? `${job.title} \u00b7 ${job.company}` : job.title;
    a.addEventListener("click", (e) => {
      e.preventDefault();
      chrome.tabs.create({ url: job.page });
    });
    li.append(a, ` (${job.stage})`);
    list.append(li);
  }
  $("dupe").hidden = false;
}

async function send(force = false) {
  const description = $("description").value.trim();
  const url = $("url").value.trim();
  if (description.length < 100) {
    setStatus("The description is too short. Paste or select the whole posting.", "bad");
    return;
  }
  if (!/^https?:\/\/[^\s/]+\.[^\s]+/.test(url)) {
    setStatus("The job link must be a web address starting with https://.", "bad");
    return;
  }
  $("add").disabled = true;
  $("force").disabled = true;
  setStatus("Sending\u2026");
  try {
    const r = await fetch(`${base}/api/jobs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ description, url, source: $("source").value, force }),
    });
    const data = await r.json().catch(() => ({}));
    if (r.status === 201) {
      setStatus("");
      $("form").hidden = true;
      $("dupe").hidden = true;
      $("done").hidden = false;
      $("open").addEventListener("click", () => chrome.tabs.create({ url: data.page }));
    } else if (r.status === 409) {
      setStatus("");
      showDuplicates(data.existing || []);
    } else {
      setStatus(data.error || `Job Desk answered with an error (${r.status}).`, "bad");
    }
  } catch (e) {
    setStatus(`Couldn't reach Job Desk at ${base}. Is it running?`, "bad");
  } finally {
    $("add").disabled = false;
    $("force").disabled = false;
  }
}

$("description").addEventListener("input", updateCount);
$("add").addEventListener("click", () => send(false));
$("force").addEventListener("click", () => send(true));
$("save-base").addEventListener("click", async () => {
  const value = $("base").value.trim().replace(/\/+$/, "");
  if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(value)) {
    setStatus("The address must look like http://127.0.0.1:8765 (Job Desk only runs on this Mac).", "bad");
    return;
  }
  base = value;
  await chrome.storage.local.set({ base });
  const reachable = await jobDeskRunning();
  setStatus(reachable ? "Saved. Job Desk is reachable." : `Saved, but Job Desk isn't answering at ${base}.`, reachable ? "ok" : "bad");
});

init();
