// Watches AI tasks shown on the page and reloads it when one finishes.
(function () {
  const ACTIVE = new Set(["queued", "running", "waiting"]);
  const NO_ANSWER = "Tailorbird didn't answer. Check that it is running, then try again.";
  const STATUS = { queued: "waiting to start", running: "working", waiting: "paused", done: "done", error: "failed" };

  function watch(el) {
    const id = el.dataset.taskId;
    const initial = el.dataset.status;
    if (!ACTIVE.has(initial)) return;
    const timer = setInterval(async () => {
      if (!el.isConnected) { clearInterval(timer); return; }  // the page was swapped in place
      if (document.querySelector("main.in-place .editor")) return;  // a part is open for editing: wait until it closes
      try {
        const res = await fetch(`/api/tasks/${id}`);
        if (!res.ok) return;
        const task = await res.json();
        const words = el.querySelector("[data-text]"), changed = task.status !== initial;
        const part = el.closest("[data-live]") || (el.closest("[data-slot]") && document.querySelector("[data-live]"));
        if (words && (task.status === "queued" || task.status === "running")) {  // the state beside the review button
          words.textContent = task.status === "queued" ? "Waiting to start" : "Reviewing…";
          return;
        }
        if (part && changed && (words || ACTIVE.has(task.status))) {
          await refreshPart(part, location.pathname);
          return;
        }
        if (document.querySelector(".stay > .flash.ok")) return;  // the message has its 3 seconds
        if (document.querySelector("form[data-typed]")) {  // a reload would lose the text, or ask in the middle of typing
          const next = ACTIVE.has(task.status) ? "" : " You have unsaved text. Save it, or reload the page to see the result.";
          if (task.status !== initial && el.matches(".task")) {
            el.querySelector(".task-body").textContent = `${task.label} · ${STATUS[task.status]}.${next}`;
            el.className = `task task-${task.status}`;
            if (next) el.querySelector(".spinner")?.remove();
          }
          return;
        }
        if (task.status !== initial || (task.status === "running" && task.progress !== el.dataset.progress)) {
          if (!ACTIVE.has(task.status) || task.status !== initial) {
            clearInterval(timer);
            if (el.dataset.next && !ACTIVE.has(task.status)) history.replaceState(null, "", el.dataset.next);
            if (task.status === "done" && el.closest("[data-slot]")) {  // the AI revised the text: show what comes next
              history.scrollRestoration = "manual";
              sessionStorage.setItem("stay", JSON.stringify({ path: location.pathname, to: "#review" }));
            }
            location.reload();
          }
        }
      } catch (_) { /* server restarting; try again */ }
    }, 2500);
  }

  async function fetchPage(url, options) {
    try {
      const res = await fetch(url, options);
      return res.ok && new DOMParser().parseFromString(await res.text(), "text/html");
    } catch (_) { /* the server is restarting */ }
  }

  // The review changes alone, with its points beside the text, so the rest of the page keeps its place and typed text.
  async function refreshPart(part, url, options) {
    const fresh = await fetchPage(url, options);
    const next = fresh && fresh.querySelector(`[data-live="${part.dataset.live}"]`);
    if (!next) return false;
    const folds = () => [...part.querySelectorAll("details")], open = folds().map((fold) => fold.open);
    const ticked = new Map(ticks().map((box) => [box.value, box.checked]));
    const review = () => part.querySelector("[name=review_id]")?.value, before = review();
    part.replaceChildren(...next.childNodes);
    const slots = part.dataset.live === "resume" ? [...document.querySelectorAll("[data-slot]")] : [];
    slots.forEach((slot) => slot.replaceChildren(...(fresh.querySelector(`[data-slot="${slot.dataset.slot}"]`)?.childNodes || [])));
    if (before && review() === before) ticks().forEach((box) => { box.checked = ticked.get(box.value) ?? box.checked; });
    countTicks();
    if (folds().length === open.length) folds().forEach((fold, i) => { fold.open = open[i]; });
    showNote(fresh.querySelector("main > .flash"));
    [part, ...slots].forEach((el) => el.querySelectorAll("[data-task-id]").forEach(watch));
    elapsed();
    return true;
  }

  // The ticks for a revision are all over the resume's text, so the button says how many there are, and if there is a note.
  const ticks = () => [...document.querySelectorAll("[name=changes]")];
  function countTicks() {
    const count = document.querySelector("[data-ticked]"), n = ticks().filter((box) => box.checked).length;
    if (!count) return;
    const note = !!document.querySelector("[data-note]").value.trim();
    count.textContent = ticks().length ? `${n} item${n === 1 ? "" : "s"} ticked${note ? ", and your note" : ""}` : note ? "Only your note" : "";
    count.previousElementSibling.disabled = !n && !note;
  }

  // The note for a revision stays in the browser until a revision with it is done, so a Save or a failed revision doesn't lose it.
  function revisionNote() {
    const box = document.querySelector("[data-note]");
    if (!box) return;
    const key = `note-${box.dataset.note}`, { last, sent } = box.dataset, old = JSON.parse(localStorage.getItem(key));
    if (old && (old.last === last || old.text.trim() !== sent)) box.value = old.text;
    else localStorage.removeItem(key);
    box.addEventListener("input", () => {
      localStorage.setItem(key, JSON.stringify({ text: box.value, last }));
      countTicks();
    });
  }

  // Discard takes a point off the page at once. Typed text and the other ticks stay.
  function discardButtons() {
    document.addEventListener("change", (ev) => { if (ev.target.name === "changes") countTicks(); });
    window.addEventListener("pageshow", countTicks);  // the browser can bring back old ticks
    document.addEventListener("submit", async (ev) => {
      if (ev.target.id !== "discard") return;
      ev.preventDefault();
      ev.stopPropagation();  // nothing typed is lost, so nothing asks about it
      const button = ev.submitter, body = new FormData(ev.target, button);
      button.disabled = true;
      const fresh = await fetchPage(ev.target.action, { method: "POST", body }), error = fresh && fresh.querySelector("main > .flash.bad");
      if (!fresh || error) {
        button.disabled = false;
        if (error) showNote(error);
        else alert(NO_ANSWER);
        return;
      }
      const all = [...document.querySelectorAll("[form=discard]")], next = all[all.indexOf(button) + 1] || all.at(-2);
      const point = button.closest("[data-point]"), box = point.closest(".callout");
      point.remove();
      if (!box.querySelector("[data-point]")) box.remove();
      countTicks();
      next?.focus({ preventScroll: true });
    }, true);
  }

  const watchAll = () => document.querySelectorAll("[data-task-id]").forEach(watch);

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
    document.addEventListener("click", (event) => {
      const tr = event.target.closest("tr[data-href]");
      if (!tr || event.target.closest("a, button, input, select, textarea, label, form")) return;
      if (String(window.getSelection() || "")) return; // the person is selecting text
      if (event.metaKey || event.ctrlKey) window.open(tr.dataset.href, "_blank");
      else location.href = tr.dataset.href;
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

  // "Choose folder…" and "Choose file…" ask the app to open the macOS chooser. A text box gets the path as a new line, and
  // a field for one folder gets it as its value.
  let choosing = false;  // a second click while the panel is open does nothing
  async function choosePath(btn) {
    if (choosing) return;
    const what = btn.dataset.chooseFile ? "file" : "folder";
    choosing = true;
    const note = btn.parentElement.querySelector("[role=status]");
    const say = (text, error) => { note.textContent = text; note.className = "small " + (error ? "bad-text" : "muted"); };
    say("", false);
    try {
      const data = await (await fetch(`/library/choose-${what}`, { method: "POST" })).json();
      if (data.path) {
        const box = document.getElementById(btn.dataset.chooseFile || btn.dataset.chooseFolder), chosen = box.closest("[data-chosen]");
        const lines = box.matches("textarea") ? box.value.split("\n").map((x) => x.trim()).filter(Boolean) : [];
        if (!lines.includes(data.path)) box.value = [...lines, data.path].join("\n");
        box.dispatchEvent(new Event("input", { bubbles: true }));
        box.dispatchEvent(new Event("change", { bubbles: true }));
        if (chosen) {  // a folder that can't be typed: show it, with the button that reads it
          chosen.hidden = false;
          chosen.querySelector(".path-text").textContent = data.path;
          chosen.querySelector(".primary").focus();
        }
      } else if (data.error) say(data.error, true);
      else say(`No ${what} chosen.`, false);
    } catch (_) {
      say(`The ${what} chooser didn't answer. Type the ${what}'s path instead.`, true);
    }
    choosing = false;
  }

  function choosers() {
    document.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-choose-folder], [data-choose-file]");
      if (btn) choosePath(btn);
    });
  }

  // Forms of the library: add and remove rows, show other fields after a choice, and ask before typed text is lost.
  // A removed row that was saved before is named in "removed", so the app deletes only what the user removed.
  function dataForm() {
    const form = document.querySelector("form[data-form]");
    if (!form) return;
    let unsaved = form.hasAttribute("data-unsaved");
    form.addEventListener("input", () => { unsaved = true; });
    document.addEventListener("submit", (ev) => {  // another form of the page would lose it, and Remove has asked already
      const loses = unsaved && ev.target !== form && !ev.submitter?.dataset.confirm;
      if (loses && !confirm("Leave without saving what you typed?")) ev.preventDefault();
      else unsaved = false;
    });
    window.addEventListener("beforeunload", (ev) => { if (unsaved) ev.preventDefault(); });

    const typedIn = (row) => [...row.querySelectorAll("textarea, input:not([type=hidden]):not([type=checkbox])")]
      .some((el) => el.value.trim());
    const number = () => form.querySelectorAll("[data-rows]").forEach((field) => {  // achievements and lessons, each from 1
      const rows = [...field.querySelectorAll(".text-row")];
      rows.forEach((row, i) => {
        const label = row.querySelector("[data-number]");
        label.textContent = label.dataset.number + (rows.length > 1 ? ` ${i + 1}` : "");
        row.querySelector("[data-remove-row]").hidden = rows.length === 1 && !row.dataset.saved;
      });
    });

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

  // The resume and the letter: every other button of the page works with the saved text, so ask before typed text is lost.
  function draftForms() {
    const typed = new Set();
    document.querySelectorAll("form[data-draft]").forEach((form) => form.addEventListener("input", (ev) => {
      if (ev.target.form !== form) return;  // a tick for a revision, beside the text
      typed.add(form);
      form.dataset.typed = "1";
    }));
    document.addEventListener("submit", (ev) => {
      if ([...typed].some((form) => form !== ev.target) && !confirm("Leave without saving what you typed?")) {
        ev.preventDefault();
        ev.target.querySelector("select[name=status]")?.form.reset();  // show the saved status again
      } else typed.clear();
    });
    window.addEventListener("beforeunload", (ev) => { if (typed.size) ev.preventDefault(); });
  }

  // A button whose work takes a while says so, and can't be clicked twice.
  function busyButtons() {
    document.addEventListener("submit", (ev) => {
      const btn = ev.submitter;
      if (ev.defaultPrevented || !btn?.dataset.busy) return;
      const text = btn.textContent;
      const show = (busy) => [...ev.target.querySelectorAll("button")].forEach((el) => { el.disabled = busy; });
      setTimeout(() => { btn.textContent = btn.dataset.busy; show(true); });  // after the browser has read the form
      window.addEventListener("pageshow", () => { btn.textContent = text; show(false); }, { once: true });  // back to this page
    });
  }

  // The application and resume pages stay where they are when a button brings the user back to the same page. The message is
  // on top of the page: a good one for 3 seconds, an error until the next click.
  const buttons = (form) => [...(form?.elements || [])].filter((el) => el.matches("button"));  // also those outside of it
  const sameForms = (action) => [...document.querySelectorAll("main form")].filter((form) => form.getAttribute("action") === action);
  function stay() {
    const was = JSON.parse(sessionStorage.getItem("stay"));
    sessionStorage.removeItem("stay");
    const main = document.querySelector("main.stay");
    if (!main) return;
    const back = was?.path === location.pathname;
    history.replaceState(null, "", location.pathname + (back ? "" : location.hash));  // a reload doesn't say the message again
    if (back) {
      const button = buttons(sameForms(was.action)[was.form])[was.button];
      const fold = button?.closest("details");
      if (fold) fold.open = true;
      if (was.to) {
        document.querySelector(was.to)?.scrollIntoView();
        window.addEventListener("load", () => setTimeout(() => { history.scrollRestoration = "auto"; }));
      } else scrollTo(0, button ? scrollY + button.getBoundingClientRect().top - was.top : was.scroll);
    }
    showNote(main.querySelector(":scope > .flash"));
  }
  function showNote(note) {
    if (!note) return;
    const main = document.querySelector("main");
    main.querySelectorAll(":scope > .flash").forEach((old) => { if (old !== note) old.remove(); });
    if (!note.isConnected || note.ownerDocument !== document) main.prepend(note);
    if (note.matches(".ok")) setTimeout(() => note.remove(), 3000);
    else document.addEventListener("click", () => note.remove(), { once: true });
  }
  function rememberPlace() {
    document.addEventListener("submit", async (ev) => {
      if (ev.defaultPrevented || !document.querySelector("main.stay")) return;
      const part = ev.target.matches("[data-live-form]") && ev.target.closest("[data-live]");
      if (part && !document.querySelector("form[data-typed]")) {
        ev.preventDefault();
        const button = ev.submitter, body = new FormData(ev.target, button);
        button.disabled = true;  // a second click does nothing
        if (await refreshPart(part, ev.target.action, { method: "POST", body })) return;
        button.disabled = false;
        alert(NO_ANSWER);
        return;
      }
      const action = ev.target.getAttribute("action"), button = ev.submitter || ev.target;
      sessionStorage.setItem("stay", JSON.stringify({ path: location.pathname, scroll: scrollY, top: button.getBoundingClientRect().top,
        action, form: sameForms(action).indexOf(ev.target), button: buttons(ev.target).indexOf(ev.submitter) }));
    });
  }

  // A main button that says what it will do with the ticks on the page.
  function buttonTexts() {
    const some = (n, one, many) => `${n} ${n === 1 ? one : many}`;
    document.addEventListener("change", (ev) => {
      const form = ev.target.form, count = form?.querySelector("[data-count]"), decide = form?.querySelector("[data-decide]");
      const ticked = form ? [...form.querySelectorAll("input[type=checkbox]:checked")] : [];
      if (count) count.textContent = `Read and create ${some(ticked.length + 1, "entry", "entries")}`;
      if (!decide) return;
      const n = (action) => ticked.filter((el) => el.dataset.tick === action).length;
      const skip = form.querySelectorAll("[data-tick]").length - ticked.length;
      const text = [n("add") && `add ${n("add")}`, n("change") && `change ${n("change")}`, skip && `skip ${skip}`].filter(Boolean).join(", ");
      decide.textContent = ticked.length ? text[0].toUpperCase() + text.slice(1) : skip === 1 ? "Skip it" : `Skip all ${skip}`;
    });
  }

  // A page that changes in place: its own links and forms load the next version of the page, and only the part next to
  // the menu is swapped. So a change in a long list doesn't move the page back to the top.
  function inPlace() {
    const main = document.querySelector("main.in-place");
    if (!main) return;
    let unsaved = null, busy = false;  // the form with typed text; a second click while the app works does nothing
    const mayLeave = () => !unsaved || confirm("Leave without saving what you typed?");
    const tableTop = () => main.querySelector("table")?.getBoundingClientRect().top;
    const partTop = (part) => part?.isConnected ? part.getBoundingClientRect().top : undefined;
    const load = async (el, url, options) => {
      if (busy) return;
      busy = true;
      let fresh;
      try {
        const res = await fetch(url, options);
        if (res.ok && res.redirected && new URL(res.url).pathname !== location.pathname) {  // for example, the entry is removed
          unsaved = null;
          location.href = res.url;
          return;
        }
        fresh = res.ok && new DOMParser().parseFromString(await res.text(), "text/html").querySelector("main.in-place");
      } catch (_) { /* told below */ }
      busy = false;
      if (!fresh) {
        alert(NO_ANSWER);
        return;
      }
      const before = scrollY && el.closest("table") ? tableTop() : undefined;
      const tables = () => [...main.querySelectorAll("table")];
      const table = tables().indexOf(el.closest("table")), row = el.closest("tr")?.rowIndex ?? 1;
      const part = el.closest("[data-part]"), partBefore = partTop(part);
      main.replaceChildren(...fresh.childNodes);
      if (before !== undefined && tableTop() !== undefined) scrollBy(0, tableTop() - before);
      const next = main.querySelector("[aria-invalid=true]") || main.querySelector("[autofocus]");
      if (part) {  // the part that was used stays where it was. If it is gone or has a new name, what gets the focus takes its place
        const after = partTop(main.querySelector(`[data-part="${part.dataset.part}"]`) || next?.closest("[data-part]") || next);
        if (after !== undefined) scrollBy(0, after - partBefore);
      }
      unsaved = main.querySelector("form[data-unsaved]");
      if (next) next.focus();
      else {  // the button that was used may be gone: stay at its row, so the Tab key goes on from there
        const rows = tables().at(table)?.rows;
        rows?.[Math.min(row, rows.length - 1)].querySelector("a, button")?.focus({ preventScroll: true });
      }
      if (next?.matches("input")) next.select();
      if (next?.matches("textarea")) next.setSelectionRange(next.value.length, next.value.length);
      history.replaceState(null, "", location.pathname);
      watchAll();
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
      if (unsaved === ev.target || mayLeave()) load(ev.target, ev.target.action, { method: "POST", body: new FormData(ev.target, ev.submitter) });
    });
    main.addEventListener("change", (ev) => {  // another type has other fields
      if (!ev.target.matches("[data-redraw]")) return;
      const form = ev.target.form, data = new FormData(form);
      data.set("redraw", "1");
      load(ev.target, form.action, { method: "POST", body: data });
    });
    window.addEventListener("beforeunload", (ev) => { if (unsaved) ev.preventDefault(); });
  }

  stay();  // before the page is painted
  document.addEventListener("DOMContentLoaded", () => {
    rows();
    confirms();
    choosers();
    copying();
    expanders();
    guide();
    openTarget();
    dataForm();
    draftForms();
    busyButtons();
    revisionNote();
    discardButtons();
    rememberPlace();  // after draftForms(), which can stop the click
    inPlace();
    window.addEventListener("hashchange", openTarget);
    document.querySelectorAll('a[href^="#"]').forEach((a) =>
      a.addEventListener("click", () => setTimeout(openTarget, 0)));
    buttonTexts();
    watchAll();
    elapsed();
    setInterval(elapsed, 1000);
    sidebar();
  });
})();
