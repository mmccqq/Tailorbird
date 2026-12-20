// Watches AI tasks shown on the page and reloads it when one finishes.
(function () {
  const ACTIVE = new Set(["queued", "running", "waiting"]);

  function watch(el) {
    const id = el.dataset.taskId;
    const initial = el.dataset.status;
    if (!ACTIVE.has(initial)) return;
    const timer = setInterval(async () => {
      try {
        const res = await fetch(`/api/tasks/${id}`);
        if (!res.ok) return;
        const task = await res.json();
        if (task.status !== initial || (task.status === "running" && task.progress !== el.dataset.progress)) {
          if (!ACTIVE.has(task.status) || task.status !== initial) {
            clearInterval(timer);
            location.reload();
          }
        }
      } catch (_) { /* server restarting; try again */ }
    }, 2500);
  }

  function elapsed() {
    document.querySelectorAll(".elapsed[data-since]").forEach((el) => {
      const since = new Date(el.dataset.since);
      if (isNaN(since)) return;
      const s = Math.max(0, Math.round((Date.now() - since.getTime()) / 1000));
      el.textContent = s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
    });
  }

  function sidebar() {
    const box = document.getElementById("sidebar-tasks");
    if (!box) return;
    setInterval(async () => {
      try {
        const res = await fetch("/api/tasks");
        if (!res.ok) return;
        const list = await res.json();
        box.innerHTML = list.length
          ? '<div class="muted small">AI working</div>' +
            list.map((t) => `<div class="small"><span class="dot dot-${t.status}"></span>${t.label.replace(/</g, "&lt;")}</div>`).join("")
          : "";
      } catch (_) {}
    }, 4000);
  }

  // List rows open their detail page. Links and buttons inside a row keep working.
  function rows() {
    document.querySelectorAll("tr[data-href]").forEach((tr) => {
      tr.addEventListener("click", (event) => {
        if (event.target.closest("a, button, input, select, textarea, label, form")) return;
        if (String(window.getSelection() || "")) return; // the person is selecting text
        if (event.metaKey || event.ctrlKey) window.open(tr.dataset.href, "_blank");
        else location.href = tr.dataset.href;
      });
    });
  }

  // A link to #something inside a closed <details> opens it.
  function openTarget() {
    const target = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
    const box = target && target.closest("details");
    if (box) box.open = true;
  }

  // "Expand all" / "Collapse all" buttons for lists of <details>.
  function expanders() {
    document.querySelectorAll("[data-expand]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const open = btn.dataset.expand === "open";
        document.querySelectorAll("details.pitem").forEach((d) => { d.open = open; });
      }));
  }

  document.addEventListener("DOMContentLoaded", () => {
    rows();
    expanders();
    openTarget();
    window.addEventListener("hashchange", openTarget);
    document.querySelectorAll('a[href^="#"]').forEach((a) =>
      a.addEventListener("click", () => setTimeout(openTarget, 0)));
    document.querySelectorAll("[data-task-id]").forEach(watch);
    elapsed();
    setInterval(elapsed, 1000);
    sidebar();
  });
})();
