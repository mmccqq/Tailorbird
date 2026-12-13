# Job Desk

A local web app that takes a job from "I found it" to "I applied with the right resume and cover letter, and I'm ready for the interview". It runs only on this Mac, and the AI work is done by the Claude Code CLI with your Claude plan. The full product description is in [`../product_description.md`](../product_description.md).

## Start

```sh
cd ~/Documents/projects/Job_hunting/jobdesk
./run.sh
```

Open **http://127.0.0.1:8765**. The app only accepts connections from this Mac.

## First-time setup

1. **Library.** On first start, the app reads your base Word resume (Settings → Base resume) and the AI turns it into library entries. Open **Library**, check each entry, and click **Confirm**. Only confirmed entries are used.
2. **PDF export.** Go to **Settings → Test PDF export**. Mac Word is sandboxed, so the first time it shows **"Grant File Access"**: click *Select…*, choose the `applications` folder, then *Grant Access*. macOS may also ask once whether the app may control Microsoft Word.
3. **Project folders (optional).** Library → *Add a project folder*. The AI reads only that folder, with read-only tools, and never reads `.env`, keys or dependency folders.
4. **Lark Wiki (optional).** Settings → Lark Wiki has the three setup steps (custom app, read permissions, add the app to your wiki space).
5. **AI connection.** Settings → **Test AI connection** checks that Claude Code is installed, signed in with your Claude plan, and answering with the chosen model. The dashboard shows the last result.
6. **Chrome extension (optional).** In Chrome, open `chrome://extensions`, turn on *Developer mode*, click *Load unpacked*, and choose the [`chrome-extension`](chrome-extension/) folder. Pin it from the puzzle icon.

## Using it

1. **New job:** on the posting's page, click the Job Desk extension icon, check the text, and click *Add to Job Desk*. Or paste the description on **New job**. The job link is required. The AI extracts the company, title, dates and key terms from the text (it never opens the link).
2. **Check the details:** the posting date and link are required; the deadline is optional. If the posting doesn't state the posting date, enter the date you found it. The app warns you when the same job is already saved.
3. **Match analysis:** a score, a summary in bullet points, what's met, partly met and missing, possible deal breakers, and a recommendation. Then choose **Go ahead** (adds it to the tracker) or **Skip**. *Edit details* lets you fix the details later: **Save** keeps the analysis, **Save and analyze again** runs it again, and **Cancel** goes back.
4. **Application page:** generate the tailored resume and cover letter. They're written into your own Word layout and saved as `.docx` and PDF in `../applications/<date> <Company> - <Role>/`. You can edit the text and export again. The page also shows which job keywords the resume contains, plus interview prep: experience links, suggested questions, AI-drafted answers, and notes for each round.
5. **Status:** when you set it to *Applied*, the current files are copied to `Sent/`, so you keep exactly what you sent.

## How the AI is called

Each AI step runs `claude -p --safe-mode --output-format json --json-schema … --model claude-opus-5-5 --effort high --permission-mode dontAsk --no-session-persistence` as a background task:

- **Your Claude plan, not an API key.** `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are removed from the child process. The app never touches your Claude login. Use it only for yourself; sharing the app would require API keys under Anthropic's terms.
- **Safe mode:** your personal Claude Code setup (CLAUDE.md, skills, plugins, MCP servers) doesn't affect results.
- **No tools,** except when reading a project folder: then only `Read,Glob,Grep`, with secret files blocked.
- **Usage limits:** if your plan's limit is reached, the task waits and retries 30 minutes later. **AI activity** shows each task's time and Claude Code's cost estimate.

## Where things are

| What | Where |
|---|---|
| Database (library, jobs, tracker) | `data/jobdesk.db` |
| Resume template (a placeholder copy of your resume) | `data/resume_template.docx` |
| Generated files | `../applications/` (set in Settings) |
| Chrome extension | `chrome-extension/` (it only talks to Job Desk on this Mac, through `/api/jobs`) |

## Tests

```sh
.venv/bin/python -m pytest -q
```

The tests use a fake AI and a fake PDF step, so they don't call Claude or Word.
