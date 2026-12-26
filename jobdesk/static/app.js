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

  // Buttons that remove something ask first, with what will be lost.
  function confirms() {
    document.addEventListener("click", (ev) => {
      const el = ev.target.closest("[data-confirm]");
      if (el && !confirm(el.dataset.confirm)) ev.preventDefault();
    });
  }

  // "Copy" next to a line of the basic information.
  function copying() {
    document.querySelectorAll("[data-copy]").forEach((btn) => btn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(btn.dataset.copy);
        btn.textContent = "Copied";
      } catch (_) {
        btn.textContent = "Couldn't copy";
      }
      setTimeout(() => { btn.textContent = "Copy"; }, 1500);
    }));
  }

  // "Choose folder…" asks the app to open the macOS folder chooser, and adds the folder as a new line.
  let choosing = false;  // a second click while the panel is open does nothing
  async function chooseFolder(btn) {
    if (choosing) return;
    choosing = true;
    const note = btn.parentElement.querySelector("[role=status]");
    const say = (text, error) => { note.textContent = text; note.className = "small " + (error ? "bad-text" : "muted"); };
    say("", false);
    try {
      const data = await (await fetch("/library/choose-folder", { method: "POST" })).json();
      if (data.path) {
        const box = document.getElementById(btn.dataset.chooseFolder);
        const lines = box.value.split("\n").map((x) => x.trim()).filter(Boolean);
        if (!lines.includes(data.path)) box.value = [...lines, data.path].join("\n");
        box.dispatchEvent(new Event("input", { bubbles: true }));
      } else if (data.error) say(data.error, true);
      else say("No folder chosen.", false);
    } catch (_) {
      say("The folder chooser didn't answer. Type the folder's path instead.", true);
    }
    choosing = false;
  }

  // Forms of the library: add and remove rows, show other fields after a choice, and ask before typed text is lost.
  // A removed row that was saved before is named in "removed", so the app deletes only what the user removed.
  function dataForm() {
    const form = document.querySelector("form[data-form]");
    if (!form) return;
    let unsaved = form.hasAttribute("data-unsaved");
    form.addEventListener("input", () => { unsaved = true; });
    document.addEventListener("submit", () => { unsaved = false; });
    window.addEventListener("beforeunload", (ev) => { if (unsaved) ev.preventDefault(); });

    const typedIn = (row) => [...row.querySelectorAll("textarea, input:not([type=hidden]):not([type=checkbox])")]
      .some((el) => el.value.trim());
    const number = () => {
      const rows = [...form.querySelectorAll(".achievement")];
      rows.forEach((row, i) => {
        const label = row.querySelector("[data-number]");
        label.textContent = label.dataset.number + (rows.length > 1 ? ` ${i + 1}` : "");
        row.querySelector("[data-remove-row]").hidden = rows.length === 1 && !row.dataset.saved;
      });
    };

    // A type has at most one field of each field type other than plain text, so a choice that another row has is off.
    const onlyOnce = () => {
      const kinds = [...form.querySelectorAll("[name=field_type]")];
      kinds.forEach((el) => [...(el.options || [])].forEach((option) => {
        option.disabled = option.value !== "text" && kinds.some((other) => other !== el && other.value === option.value);
        option.textContent = option.dataset.text + (option.disabled ? " (already there)" : "");
      }));
    };
    const refresh = () => { number(); onlyOnce(); };

    // The app draws the form again with everything that was typed, for example with the fields of another type.
    const redraw = async (el) => {
      const data = new FormData(form), choices = () => [...form.querySelectorAll("[data-redraw]")], place = choices().indexOf(el);
      data.set("redraw", "1");
      let fresh;
      try {
        const res = await fetch(form.action, { method: "POST", body: data });
        fresh = res.ok && new DOMParser().parseFromString(await res.text(), "text/html").querySelector("form[data-form]");
      } catch (_) { /* told below */ }
      if (!fresh) {
        alert("Tailorbird didn't answer, so the fields can't change now. Check that it is running, then choose again.");
        return;
      }
      form.replaceChildren(...fresh.childNodes);
      unsaved = true;
      refresh();
      choices()[place]?.focus();
    };
    form.addEventListener("change", (ev) => {
      const el = ev.target;
      if (el.matches("[data-redraw]")) redraw(el);
      if (el.dataset.helpEmpty) {
        document.getElementById(el.getAttribute("aria-describedby")).textContent =
          el.value ? el.dataset.helpChosen : el.dataset.helpEmpty;
      }
    });

    form.addEventListener("click", (ev) => {
      const choose = ev.target.closest("[data-choose-folder]");
      if (choose) { chooseFolder(choose); return; }
      const add = ev.target.closest("[data-add]");
      if (add) {
        const template = document.getElementById(add.dataset.add);
        const row = template.content.firstElementChild.cloneNode(true);
        template.before(row);
        refresh();
        row.querySelector("input:not([type=hidden]), select, textarea").focus();
        return;
      }
      const btn = ev.target.closest("[data-remove-row]");
      if (!btn) return;
      const row = btn.closest("[data-row]"), saved = row.dataset.saved, typed = typedIn(row);
      const name = row.querySelector("[data-name]");
      const question = row.dataset.row.replace("“{name}”", name && name.value.trim() ? `“${name.value.trim()}”` : "this field");
      if (question && (saved || typed) && !confirm(question)) return;  // no question: nothing is lost
      if (saved) form.append(Object.assign(document.createElement("input"), { type: "hidden", name: "removed", value: saved }));
      const next = row.parentElement.querySelector("[data-add]");
      row.remove();
      unsaved = unsaved || Boolean(saved || typed);
      refresh();
      next.focus();
    });
    refresh();
    const wrong = form.querySelector("[aria-invalid=true]");
    if (wrong) wrong.focus();
  }

  // A page that changes in place: its own links and forms load the next version of the page, and only the part next to
  // the menu is swapped. So a change in a long list doesn't move the page back to the top.
  function inPlace() {
    const main = document.querySelector("main.in-place");
    if (!main) return;
    let unsaved = null, busy = false;  // the form with typed text; a second click while the app works does nothing
    const mayLeave = () => !unsaved || confirm("Leave without saving what you typed?");
    const tableTop = () => main.querySelector("table")?.getBoundingClientRect().top;
    const load = async (el, url, options) => {
      if (busy) return;
      busy = true;
      let fresh;
      try {
        const res = await fetch(url, options);
        fresh = res.ok && new DOMParser().parseFromString(await res.text(), "text/html").querySelector("main.in-place");
      } catch (_) { /* told below */ }
      busy = false;
      if (!fresh) {
        alert("Tailorbird didn't answer. Check that it is running, then try again.");
        return;
      }
      const before = scrollY && el.closest("table") ? tableTop() : undefined;
      main.replaceChildren(...fresh.childNodes);
      if (before !== undefined && tableTop() !== undefined) scrollBy(0, tableTop() - before);
      unsaved = main.querySelector("form[data-unsaved]");
      const next = main.querySelector("[aria-invalid=true]") || main.querySelector("[autofocus]");
      next?.focus();
      if (next?.matches("input")) next.select();
      history.replaceState(null, "", location.pathname);
    };
    main.addEventListener("input", (ev) => { unsaved = ev.target.form; });
    main.addEventListener("click", (ev) => {
      const link = ev.target.closest("a");
      if (!link || link.pathname !== location.pathname || ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
      ev.preventDefault();
      if (mayLeave()) load(link, link.href);
    });
    main.addEventListener("submit", (ev) => {
      ev.preventDefault();
      if (unsaved === ev.target || mayLeave()) load(ev.target, ev.target.action, { method: "POST", body: new FormData(ev.target) });
    });
    window.addEventListener("beforeunload", (ev) => { if (unsaved) ev.preventDefault(); });
  }

  document.addEventListener("DOMContentLoaded", () => {
    rows();
    confirms();
    copying();
    expanders();
    guide();
    openTarget();
    dataForm();
    inPlace();
    window.addEventListener("hashchange", openTarget);
    document.querySelectorAll('a[href^="#"]').forEach((a) =>
      a.addEventListener("click", () => setTimeout(openTarget, 0)));
    document.querySelectorAll("[data-task-id]").forEach(watch);
    elapsed();
    setInterval(elapsed, 1000);
    sidebar();
  });
})();
