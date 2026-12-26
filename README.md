# <img src="jobdesk/static/tailorbird-closeup.png" width="48" height="48" alt="" align="absmiddle"> Tailorbird

*Your experience, tailored to targeted role.*

A local web app that takes a job from "I found it" to "I applied with the right resume and cover letter, and I'm ready for the interview". It runs only on this Mac, and the AI work is done by the Claude Code CLI with your Claude plan. The [product description](product/index.html) says what it can do now, and [architecture.html](architecture.html) how it is built. Open both straight from disk.

## Start

```sh
cd ~/Documents/projects/Job_hunting/Tailorbird
./run.sh
```

Open **http://127.0.0.1:8765**. The app only accepts connections from this Mac.

To run a second copy from another folder, give it its own port and a label. The label shows after the app's name, so you can tell the copies apart:

```sh
JOBDESK_PORT=8766 JOBDESK_LABEL=dev ./run.sh
```

## First-time setup

1. **Library.** On first start, the app reads your base Word resume (Settings → Base resume) and the AI turns it into library entries. Open **Library**, check each entry, and click **Confirm**. Only confirmed entries are used. You can also write an entry yourself with **New entry**; it needs no source.
2. **PDF export.** Go to **Settings → Test PDF export**. Mac Word is sandboxed, so the first time it shows **"Grant File Access"**: click *Select…*, choose the `applications` folder, then *Grant Access*. macOS may also ask once whether the app may control Microsoft Word.
3. **Project and course folders (optional).** Library → *Add a source* → *Folder on this Mac*. Use **Choose folder…** to pick it in the macOS folder chooser. If the chooser can't open, a field appears for typing the path. Choose **Project** to read it now, or **Course** to tick the subfolders that are projects first. The AI reads only inside the folder, with read-only tools, and never reads `.env`, keys, secret folders, links or dependency folders.
4. **Lark Wiki (optional).** Settings → Lark Wiki has the three setup steps (custom app, read permissions, add the app to your wiki space).
5. **AI connection.** Settings → **Test AI connection** checks that Claude Code is installed, signed in with your Claude plan, and answering with the chosen model. The dashboard shows the last result.
6. **Chrome extension (optional).** In Chrome, open `chrome://extensions`, turn on *Developer mode*, click *Load unpacked*, and choose the [`chrome-extension`](chrome-extension/) folder. Pin it from the puzzle icon.

## Using it

1. **New job:** on the posting's page, click the Job Desk extension icon, check the text, and click *Add to Job Desk*. Or paste the description on **New job**. The job link is required. The AI extracts the company, title, dates and key terms from the text (it never opens the link).
2. **Check the details:** the posting date and link are required; the deadline is optional. If the posting doesn't state the posting date, enter the date you found it. The app warns you when the same job is already saved. If a requirement can't be traced to the posting, Tailorbird keeps the other details and flags the skipped text. Paste the relevant wording from the posting, one requirement per line. After a match, use **Save and analyze again** to update the scores.
3. **Match analysis:** a score, a summary in bullet points, what's met, partly met and missing, possible deal breakers, and a recommendation. Then choose **Go ahead** (adds it to the tracker) or **Skip**. *Edit details* lets you fix the details later: **Save** keeps the analysis, **Save and analyze again** runs it again, and **Cancel** goes back.
4. **Plan and draft.** Open the tracked application. Check the content plan, then generate the resume. In **Settings → Resume format**, choose section order, summary visibility, maximum projects and whether to include approved public links. Each application can override these defaults and add confirmed courses. Save preferences before drafting.
5. **Compare with original.** Start a review when ready. Tailorbird independently reviews the original Word resume and the exported PDF against the same posting. If the PDF can't be read, the Word review is marked provisional. A separate check compares your claims with confirmed sources. Open the evidence table and the file preview to check the results.
6. **Revise and approve.** Choose suggestions for each revision. Tailorbird keeps your current files and approval until a revision scores higher, passes the factual check and exports a PDF without reducing readability. Other revisions stay in **Version history** for comparison. If a review fails after the revised draft is saved, retrying the task reuses that draft. You can also edit manually. Each export creates a version. Click an entry in **Version history** to compare, download or restore it as a new draft. Click **Approve resume** on the version you want to use.
7. **Cover letter.** Optionally select personal notes, write a one-off motivation, and paste a company excerpt with its source URL. Save this context before generating. Tailorbird uses the current approved resume. Review the letter and check its claims, then approve it. When the resume changes, repeat the consistency review. You can skip a letter entirely.
8. **Applied.** This status copies the current working files to `Sent/`. Always check the working files before changing status. Nothing is submitted automatically.

### Existing data and manual edits

The next startup adds database columns and tables. Existing entries are retained. Once, it also changes the library so that an entry can exist without a source (this needs SQLite 3.35 or newer). If that fails, the change is undone and the app stops with the reason. The separate writing rules were removed: their default text now sits inside the resume, cover letter and interview answer prompts on the **Guide** page, where you can edit it. Use **Analyze again** on earlier postings to build a requirement list and content plan. Use **Save snapshot** to archive earlier application documents or external edits, then **Rebuild PDF from Word** for changes made in Word. The in-app text editor retains the last structured draft. Editing it generates a new Word file.

Version history and reports live in the local SQLite database. Removing an application removes its database history, including archived versions. Working files on disk stay in place. Include the database in your backups.

### Sources and privacy

- Review imported contributions in **Library → (an entry) → Edit**, and tick the achievements that are true. Both the entry and its individual achievements need confirmation for those achievements to reach the writer. An achievement you write yourself is one plain text and counts as confirmed. Use course skills for topics studied and achievements for work completed.
- **Your own fields:** under Edit, **Add a field** takes a name, a text and who may see it: *All AI steps*, *Letter and interview only* or *Only me*. A field marked *Only me* is never in any prompt.
- New readings of an existing source propose changes. Accept, merge selected fields or keep the saved entry. Changed entries need confirmation again. An entry missing from a new reading stays as it is, and resumes can still use it, until you choose **Keep** or **Remove** on the source page. Remove asks first.
- Removing a source keeps its entries. Changes from a re-read that still wait for you, and the links between a course and its projects, are removed. If you add the source again, its entries come in next to the ones you kept.
- **Course folders:** each ticked project is read on its own, inside its subfolder, and gets its own entry. The course entry is read from the course's documents outside the ticked folders (`.md`, `.txt`, `.pdf`, `.docx`, at most 60,000 characters), never their code; that read has no file tools. A course's topics count as studied: they appear on a resume only in "Relevant coursework", or in Skills when a confirmed coursework achievement shows hands-on use. The resume warns you about a skill that only a course backs. To convert a folder you added before, open its source page and use **Set up as a course**. A `tailorbird.md` file in a subfolder ticks it in advance; its notes are shown as written and count as unconfirmed claims, because anyone could have written them.
- Project discussion excerpts are optional. Redact sensitive details before pasting. Saving attaches the excerpt locally and the next project read sends it to Claude.
- **Personal profile** is separate from the automatic summary. Private notes stay out of prompts. Selected drafting context goes to Claude with instructions to use it for tone only. Only select material you are comfortable sharing. Review the resulting text before sending.
- Reviews use the full resume text, including fixed sections. The first comparison with an available original normally takes three AI calls. Later comparisons reuse the original score for that job and need two calls for the draft and factual verification. Changes to the original, posting, requirements, review prompt, rubric or model settings trigger a fresh baseline. A missing, duplicate or unexpected rating triggers one retry. Revisions and cover letter reviews use additional calls. Company URLs are saved as source references. The app does not fetch them.

### Prompts

Every AI prompt is a text file in `jobdesk/prompts/` (one per AI step, plus shared parts such as the truth rules). Your writing rules for the resume, cover letter and interview answers are part of those three prompts. The **Guide** page shows the five workflows next to the list of prompts: each AI step names the prompts it sends, and clicking one opens it in the list to read or edit. An edited prompt is stored in the local database and used from the next AI call; **Restore default** deletes your copy. Placeholders such as `{{job}}` and `{{library}}` mark where the app inserts your data, so the Guide refuses to save a prompt that drops one or adds an unknown one. If an update changes a default you have edited, the prompt is marked **Newer default**.

### Interpreting scores

Candidate fit measures confirmed evidence against required and preferred qualifications. Resume fit measures what a reader can find in the document. Python calculates both scores from 0–4 ratings. Missing nonzero quotes receive zero credit. Eligibility, factual warnings and file readability are displayed separately. These scores are estimates for comparing drafts. They cannot predict interviews or an employer's internal screening result.

## How the AI is called

Each AI step runs `claude -p --safe-mode --output-format json --json-schema … --model claude-opus-5-5 --effort high --permission-mode dontAsk --no-session-persistence` as a background task:

- **Your Claude plan, not an API key.** `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed from the child process. The app never touches your Claude login. Use it only for yourself; sharing the app would require API keys under Anthropic's terms.
- **Safe mode:** your personal Claude Code setup (CLAUDE.md, skills, plugins, MCP servers) doesn't affect results.
- **No tools,** except when reading a project folder (or a project in a course): then only `Read,Glob,Grep` inside that folder, with secret files and every link in it blocked. The course read has no tools: the app picks its documents.
- **Usage limits:** if your plan's limit is reached, the task waits and retries 30 minutes later. **AI activity** shows each task's time and Claude Code's cost estimate.

## Where things are

| What | Where |
|---|---|
| Database (library, jobs, tracker) | `data/jobdesk.db` |
| Resume template (a placeholder copy of your resume) | `data/resume_template.docx` |
| Generated files | `../applications/` (set in Settings) |
| Chrome extension | `chrome-extension/` (it only talks to Tailorbird on this Mac, through `/api/jobs`) |
| Product description: what the app can do now | `product/index.html`, one page per area |
| Technical overview | `architecture.html` |

## Updating the app

After a change is merged into `main`, update the copy you run with `scripts/update.sh`:

```sh
scripts/update.sh --check          # shows the new commits and any busy AI task; changes nothing
scripts/update.sh --to <commit>    # updates to that commit, which must be on origin/main
```

What it does:

1. **Refuses while an AI task is running or queued.** Tasks waiting for the usage limit don't block it; they go on after the restart.
2. **Stops the app,** but only the process on the port that runs `uvicorn jobdesk.main:app` from this folder.
3. **Backs up the data folder** to `tailorbird-backups/` next to this folder, with SQLite's own backup, an integrity check and row counts. Backups are never deleted automatically.
4. **Moves to the commit** (fast-forward only, never overwriting your local ignored files) and installs packages if `requirements.txt` changed.
5. **Starts the app in the background** (log: `data/server.log`) without opening a new tab. Refresh your Tailorbird tab: the browser checks for new CSS and JS on every refresh.

If it says **Refused**, nothing changed, and an app it had stopped is running again. If it says **the app may be down**, it prints the steps below with the real folder, port and commit. This includes Ctrl+C after the stop, and a second run on the same commit while the app doesn't answer. `--dir`, `--port`, `--data-dir` and `--backup-dir` point it at another copy, for example in the tests.

### Stopping the app, or going back by hand

1. **Stop the app** and check that it has exited. The port is 8765 unless you changed it.
   ```sh
   lsof -nP -iTCP:8765 -sTCP:LISTEN     # gives the PID
   lsof -a -p <PID> -d cwd              # its folder must be this one, and its command uvicorn jobdesk.main:app
   kill <PID>
   ```
   Run the first line again: it must show nothing. Never use a PID printed earlier.
2. **Old code:** `git reset --keep <old commit>`. The old commit is in the backup's `info.txt`.
3. **If packages changed or `.venv` is broken:** `rm -rf .venv`. Don't run `./run.sh` yet: it would start the app.
4. **Only if the data must go back too.** This loses everything the app did since the update, including results of AI tasks that resumed on their own. Move the whole data folder into the backup's folder, outside this copy so git can't pick it up. Then copy the backup's data folder into its place, as a whole. Never copy only `jobdesk.db`: an old `jobdesk.db-wal` next to it would damage the restored file.
   ```sh
   mv data ../tailorbird-backups/<backup>/data-before-restore
   cp -Rp ../tailorbird-backups/<backup>/data data
   ```
5. **Start:** `./run.sh` (it rebuilds `.venv` if needed), then refresh your Tailorbird tab.

## Tests

```sh
.venv/bin/python -m pytest -q
```

The tests use a fake AI and a fake PDF step, so they don't call Claude or Word. The `update.sh` tests use a throwaway git copy and a stand-in app in a temp folder.
GitHub runs the same tests on every push and pull request ([.github/workflows/tests.yml](.github/workflows/tests.yml)).
