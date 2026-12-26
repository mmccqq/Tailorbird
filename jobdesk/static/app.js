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

  // Guide: workflow tabs on the left, prompt list on the right, linked both ways.
  function guide() {
    const layout = document.querySelector(".guide-layout");
    if (!layout) return;
    const tabs = [...layout.querySelectorAll(".wf-tabs [role=tab]")];
    const panels = [...layout.querySelectorAll(".wf-panel")];
    const showFlow = (id) => {
      tabs.forEach((t) => t.setAttribute("aria-selected", String(t.dataset.flow === id)));
      panels.forEach((p) => { p.hidden = p.dataset.flow !== id; });
    };
    const flash = (el) => { el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 1600); };
    const mark = (chip) => {
      layout.querySelectorAll(".pchip.on").forEach((c) => c.classList.remove("on"));
      if (chip) chip.classList.add("on");
    };
    tabs.forEach((t) => t.addEventListener("click", () => showFlow(t.dataset.flow)));

    // Clicking a prompt in a workflow opens it in the list and scrolls to it.
    const locate = (key, chip) => {
      const item = document.getElementById("prompt-" + key);
      if (!item) return;
      layout.querySelectorAll("details.pitem[open]").forEach((d) => {
        const ta = d.querySelector("textarea");
        if (d !== item && (!ta || ta.value === ta.defaultValue)) d.open = false; // keep unsaved edits open
      });
      item.open = true;
      mark(chip);
      item.scrollIntoView({ block: "start", behavior: "smooth" });
      flash(item);
      history.replaceState(null, "", "#prompt-" + key);
    };
    layout.querySelectorAll(".pchip").forEach((chip) => {
      chip.addEventListener("click", () => locate(chip.dataset.prompt, chip));
      chip.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); locate(chip.dataset.prompt, chip); }
      });
    });

    // "Used in" links in the list switch to that workflow and point at the step.
    layout.querySelectorAll("[data-goto-flow]").forEach((a) => a.addEventListener("click", (ev) => {
      ev.preventDefault();
      showFlow(a.dataset.gotoFlow);
      const panel = layout.querySelector(`.wf-panel[data-flow="${a.dataset.gotoFlow}"]`);
      const node = panel.querySelector(`.node[data-node="${a.dataset.gotoNode}"]`);
      const key = a.closest("details.pitem").id.slice(7);
      mark(node && node.querySelector(`.pchip[data-prompt="${key}"]`));
      if (node) { node.scrollIntoView({ block: "center", behavior: "smooth" }); flash(node); }
    }));

    // Word count next to Save, updated while typing.
    layout.querySelectorAll("textarea.mono").forEach((ta) => {
      const wc = ta.form.querySelector(".wc");
      ta.addEventListener("input", () => {
        const text = ta.value.trim();
        wc.textContent = (text ? text.split(/\s+/).length : 0) + " words";
      });
    });

    // Arriving at #prompt-x (after saving, or from a link) also shows where it is used.
    const fromHash = () => {
      const target = location.hash.startsWith("#prompt-") && document.getElementById(location.hash.slice(1));
      if (!target || !target.dataset.flows) return;
      const flow = target.dataset.flows.split(" ")[0];
      showFlow(flow);
      mark(layout.querySelector(`.wf-panel[data-flow="${flow}"] .pchip[data-prompt="${target.id.slice(7)}"]`));
    };
    fromHash();
    window.addEventListener("hashchange", fromHash);
  }

  // Course setup: keep the "N projects ticked · N+1 AI reads" lines in step with the ticks.
  function courseSetup() {
    const form = document.querySelector("form[data-course-setup]");
    if (!form) return;
    const update = () => {
      const n = form.querySelectorAll('input[name="projects"]:checked').length;
      const text = `${n} project${n === 1 ? "" : "s"} ticked · ${n + 1} AI read${n ? "s" : ""}`;
      form.querySelectorAll("[data-count]").forEach((el) => { el.textContent = text; });
    };
    form.addEventListener("change", update);
    update();
  }

  // "Choose folder…" asks the app to open the macOS folder chooser. The chosen path is shown as text; the
  // typed path field comes back only if the chooser can't be used.
  function folderChooser() {
    document.querySelectorAll("[data-choose-folder]").forEach((btn) => {
      const input = document.getElementById(btn.dataset.chooseFolder);
      const shown = document.getElementById(btn.dataset.shown);
      const note = document.getElementById(btn.dataset.note);
      const typing = (on) => { input.closest("label").hidden = !on; input.required = on; };
      const say = (text, error) => { note.textContent = text; note.className = "small " + (error ? "bad-text" : "muted"); };
      const show = (path) => { input.value = path; shown.textContent = path; shown.hidden = !path; };
      typing(false);
      input.form.addEventListener("submit", (ev) => {
        if (!input.value.trim()) { ev.preventDefault(); say("Choose a folder first.", true); btn.focus(); }
      });
      let open = false;  // a second click while the panel is open does nothing; the button keeps its normal look
      btn.addEventListener("click", async () => {
        if (open) return;
        open = true;
        say("", false);
        try {
          const res = await fetch("/library/choose-folder", { method: "POST" });
          const data = await res.json();
          if (data.path) { show(data.path); say("", false); }
          else if (data.error) { typing(true); say(data.error, true); input.focus(); }
          else say(input.value ? "" : "No folder chosen.", false);
        } catch (_) {
          typing(true);
          say("The folder chooser didn't answer. Type the folder's path instead.", true);
        }
        open = false;
      });
    });
  }

  // Buttons that delete something ask first, with what will be lost.
  function confirms() {
    document.querySelectorAll("[data-confirm]").forEach((el) =>
      el.addEventListener("click", (ev) => { if (!confirm(el.dataset.confirm)) ev.preventDefault(); }));
  }

  // A saved achievement reloads the page where it was, so "Saved." shows next to the button just clicked.
  function keepScroll() {
    document.querySelectorAll("form[data-keep-scroll]").forEach((f) =>
      f.addEventListener("submit", () => sessionStorage.setItem("keepScroll", String(window.scrollY))));
    const y = sessionStorage.getItem("keepScroll");
    sessionStorage.removeItem("keepScroll");
    const saved = document.querySelector("[data-saved]");
    if (!saved) return;
    if (y !== null) window.scrollTo(0, Number(y));
    else saved.scrollIntoView({ block: "center" });
    const url = new URL(location.href);
    url.searchParams.delete("saved");  // a reload is a new page: no "Saved." and no jump
    history.replaceState(null, "", url);
  }

  document.addEventListener("DOMContentLoaded", () => {
    rows();
    courseSetup();
    confirms();
    folderChooser();
    expanders();
    guide();
    openTarget();
    keepScroll();
    window.addEventListener("hashchange", openTarget);
    document.querySelectorAll('a[href^="#"]').forEach((a) =>
      a.addEventListener("click", () => setTimeout(openTarget, 0)));
    document.querySelectorAll("[data-task-id]").forEach(watch);
    elapsed();
    setInterval(elapsed, 1000);
    sidebar();
  });
})();
