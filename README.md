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

1. **Library.** Set your base Word resume in Settings → Base resume. Then open **Library** and click **Import entries**: the AI reads your resume, project folders and Lark pages, and writes new entries. Or write one yourself with **New entry**. Check each one and confirm it. Only confirmed entries are used.
2. **PDF export.** Go to **Settings → Test PDF export**. Mac Word is sandboxed, so the first time it shows **"Grant File Access"**: click *Select…*, choose the `applications` folder, then *Grant Access*. macOS may also ask once whether the app may control Microsoft Word.
3. **AI connection.** Settings → **Test AI connection** checks that Claude Code is installed, signed in with your Claude plan, and answering with the chosen model. The dashboard shows the last result.
4. **Chrome extension (optional).** In Chrome, open `chrome://extensions`, turn on *Developer mode*, click *Load unpacked*, and choose the [`chrome-extension`](chrome-extension/) folder. Pin it from the puzzle icon.

## Using it

1. **New job:** on the posting's page, click the Job Desk extension icon, check the text, and click *Add to Job Desk*. Or paste the description on **New job**. The job link is required. The AI extracts the company, title, dates and key terms from the text (it never opens the link).
2. **Check the details:** the posting date and link are required; the deadline is optional. If the posting doesn't state the posting date, enter the date you found it. The app warns you when the same job is already saved. If a requirement can't be traced to the posting, Tailorbird keeps the other details and flags the skipped text. Paste the relevant wording from the posting, one requirement per line. After a match, use **Save and analyze again** to update the scores.
3. **Match analysis:** a score, a summary in bullet points, what's met, partly met and missing, possible deal breakers, and a recommendation. Then choose **Go ahead** (adds it to the tracker) or **Skip**. *Edit details* lets you fix the details later: **Save** keeps the analysis, **Save and analyze again** runs it again, and **Cancel** goes back.
4. **Plan and draft.** Open the tracked application. Its Resume section shows a preview and the export buttons. Click **Details** for the resume's own page: the text and its other buttons are on the left, and the preview stays on the right. Check **Entries chosen for this job** (the match analysis makes this list), then generate the resume. The preview shows the saved text and opens without Word, so fonts, line breaks and page breaks can differ from the exported file. In **Settings → Resume format**, choose section order, summary visibility, maximum projects and whether to include approved public links. Each application can override these defaults and add confirmed courses under "Relevant coursework". Save preferences before drafting. Writing and saving change only the text: no file is made and Word doesn't open.
5. **Review the resume.** Click **Review resume** when ready. The AI scores the new text and your base resume (the Word file in Settings) against the same posting, so you see which one fits the job better. You don't need to export first. After you export the PDF, the report also checks the file: pages, readable text and reading order. A separate check compares your claims with confirmed sources. Open **Evidence by requirement** and the file preview to check the results. Each wrong claim (yellow) and each optional improvement (blue) is under the text it is about: a section, a project or a job. General points are above the text. The AI can't change Education, so a point about it asks you to change your base resume.
6. **Revise and approve.** Tick what the AI should change. The suggested fix of each wrong claim is ticked for you; untick a fix to leave it out. **Discard** removes a point from this review; the next review can find it again. Write your own wishes in **Your note for the AI**; a note alone is enough, also without a review. The AI uses only facts from your library, so it leaves out a fact that is only in your note and says so in the AI notes. **Revise with AI** writes your note and everything you ticked into a new draft, and doesn't review it: click **Review resume** when you want to check the new text. The text from before, and its approval, stay in **Version history**. You can also edit manually: after **Save**, the points of the last review stay, so you can work through them one by one, until you review the new text. Every draft and every save creates a version. Click an entry in **Version history** to compare, download or restore it as a new draft. Click **Approve resume** on the version you want to use.
7. **Cover letter.** Optionally select personal notes, write a one-off motivation, and paste a company excerpt with its source URL. Save this context before generating. Tailorbird uses the current approved resume. Review the letter and check its claims, then approve it. When the resume changes, repeat the consistency review. You can skip a letter entirely.
8. **Export.** Click **Export .docx** or **Export PDF** on the application page when you want a file, for the resume and for the letter. Each button makes only its own file, from the saved text. **Open** opens an exported file, and **Reveal in Finder** shows where it is. Exporting doesn't take away an approval. The page warns you when your text is newer than a file, when the PDF doesn't have an edit you made in Word, and when the PDF has more than one page. Then you can edit the text, or click **Shorten with AI** (one AI run).
9. **Applied.** This status copies the exported files to `Sent/`. It asks first when something was never exported, is older than your text, or isn't approved. Nothing is submitted automatically.

### Existing data and manual edits

The next startup adds database columns and tables.

**The new library starts empty, once.** The first start after this update saves every text of your old library to `data/old-library-<date>.txt`, then takes the old entries, sources and proposed changes out of the app. Jobs, applications, versions, personal notes, settings and your profile summary stay. Old resumes keep their text, and an edit keeps the coursework line, links and evidence that came from old entries. Entry numbers go on, so an old resume never points at the wrong new entry. If anything goes wrong, the change is undone and the app stops with the reason.

The separate writing rules were removed: their default text now sits inside the resume, cover letter and interview answer prompts on the **Guide** page, where you can edit it. Use **Analyze again** on earlier postings to build a requirement list and choose the entries for the resume. You can edit an exported Word file in Word. **Save snapshot** keeps that edit as a new version, and **Export PDF** does the same and makes the PDF from it. The in-app text editor keeps the text from before the Word edit, so saving it replaces the Word edit. If your text in the app is newer than the file you edited in Word, the app keeps the Word edit in the version history only.

Version history and reports live in the local SQLite database. Removing an application removes its database history, including archived versions. Working files on disk stay in place. Include the database in your backups.

### The library and privacy

- **Entries.** Each entry has a type: Work, Project, Course, Education, Other, or one of your own. The type decides which fields the form asks for and where the entry goes on the resume. An achievement is one plain text, and so is a lesson learned; an entry can have several of both. On an entry's page, each part has its own **Edit**, and saving it changes only that part.
- **Your own types.** **Settings → Entry types** lets you rename fields, add fields, and make a type such as "Volunteer work". A new type has only a title, and you add the fields you want. The rules for the AI follow the resume section you choose, not the name. Removing a field from a type keeps the text in your entries.
- **Who may see it.** Every field says who gets it: *All AI steps*, *Letter and interview only* or *Only me*. A field marked *Only me* is never in any prompt. If a change would show text you already saved to more AI steps, the app asks first.
- **Import entries.** Choose a project folder, give files (`.docx`, `.pdf`, `.md`, `.txt`) or Lark pages, one per line, or paste text. Each one is read in its own task, so the others go on when one fails. New entries wait for you: no other AI step gets them before you confirm them. An entry with the same type, title, organization and dates as one you have is left out, and the page names the skills that are new there. For a course folder, you tick the subfolders that are projects.
- **Source** is a field like any other: the folder, link or file an entry comes from. The app opens it only when you click **Read** next to it. Read suggests what is new, each with a quote that the app looks up, and changes nothing until you tick it. If nothing changed there since the last read, no AI step runs.
- **What a read may open.** In a project folder, the AI gets read-only tools for that folder only. Secret files (such as `.env` and keys), links and folders of other entries are blocked. From a course folder, a file or a page, it gets only the text that the app took out. What it reads is sent to Anthropic through Claude Code.
- **Skills.** The skills list is made from your confirmed entries, without AI. A skill counts the same in every entry, a course too. You add, edit and remove skills on the Skills page. That changes the entries they are in. A course itself appears on a resume only under "Relevant coursework", never as a job or a project.
- **Behavioral stories.** You can write one here or on an entry's page. A story about an entry goes to every AI step with that entry. A story about no entry only goes to the cover letter and interview steps.
- **Basic information.** Your contact details, ready to copy into application forms. No AI step gets them from here. The top of the resume still comes from your Word file.
- **Personal profile** is separate from the automatic summary. Private notes stay out of prompts. Selected drafting context goes to Claude with instructions to use it for tone only. Only select material you are comfortable sharing. Review the resulting text before sending.
- Reviews use the full resume text, including fixed sections. The first review for a job also scores your base resume, and normally takes three AI calls. Later reviews reuse the base resume's score for that job and need two calls for the draft and factual verification. Changes to the base resume, posting, requirements, review prompt, rubric or model settings trigger a fresh baseline. A missing, duplicate or unexpected rating triggers one retry. A revision uses one call, and a cover letter review too. Company URLs are saved as source references. The app does not fetch them.

### Prompts

Every AI prompt is a text file in `jobdesk/prompts/` (one per AI step, plus shared parts such as the truth rules). Your writing rules for the resume, cover letter and interview answers are part of those three prompts. The **Guide** page shows the five workflows next to the list of prompts: each AI step names the prompts it sends, and clicking one opens it in the list to read or edit. **Output format**, under each prompt, shows the fields that the AI must return. An edited prompt is stored in the local database and used from the next AI call; **Restore default** deletes your copy. Placeholders such as `{{job}}` and `{{library}}` mark where the app inserts your data, so the Guide refuses to save a prompt that drops one or adds an unknown one. If an update changes a default you have edited, the prompt is marked **Newer default**.

### Interpreting scores

Candidate fit measures confirmed evidence against required and preferred qualifications. Resume fit measures what a reader can find in the document. Python calculates both scores from 0–4 ratings. Missing nonzero quotes receive zero credit. Eligibility, factual warnings and file readability are displayed separately. These scores are estimates for comparing drafts. They cannot predict interviews or an employer's internal screening result.

## How the AI is called

Each AI step runs `claude -p --safe-mode --output-format json --json-schema … --model claude-opus-5-5 --effort high --permission-mode dontAsk --no-session-persistence` as a background task:

- **Your Claude plan, not an API key.** `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed from the child process. The app never touches your Claude login. Use it only for yourself; sharing the app would require API keys under Anthropic's terms.
- **Safe mode:** your personal Claude Code setup (CLAUDE.md, skills, plugins, MCP servers) doesn't affect results.
- **No tools:** no AI step can open files, browse the web or run commands.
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
