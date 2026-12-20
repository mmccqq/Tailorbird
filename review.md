# Jobdesk design review

**Updated December 20, 2026** · Based on the application at `4bccad5`. The prompts, controls and scoring rules below are proposals.

Jobdesk should help a candidate answer three questions before applying.

1. **What can I substantiate?** Keep a library of confirmed contributions, outcomes and personal context.
2. **What should this employer see?** Choose evidence against the posting, approve the tailored resume, then write a letter that explains one relevant experience in depth.
3. **Did tailoring help?** Compare the original and exported resumes against the same requirements. Show what changed and where the evidence appears.

This review draws on [Tech Interview Handbook’s resume and cover letter guide](https://www.techinterviewhandbook.org/resume/) and the project’s [workflow notes](feedback.md). The scoring weights, prompts and product decisions are recommendations for Jobdesk.

[Library](#3-personal-library) · [Resume](#4-resume-generation) · [Cover letter](#5-cover-letter-generation) · [Evaluation](#6-resume-evaluation) · [Roadmap](#9-implementation-priorities)

## 1. Overall assessment

These ratings reflect a code review. No generated applications were benchmarked.

| Component | Design assessment | Main weakness |
|---|---|---|
| Personal library | 7/10 | Sources, individual contributions and results need stronger links |
| Resume generation | 6/10 | The writer receives no explicit selection plan |
| Cover letter generation | 6/10 | The writer cannot see the approved resume or a dedicated motivation field |
| Candidate-job matching | 6/10 | The prompt suggests a score distribution without calibration |
| Resume evaluation | 2/10 | Keyword matching and limited fact checks leave the exported document unreviewed |
| Overall workflow | 6/10 | Revisions lack a baseline and a way to compare versions |

**Start by measuring what the exported resume actually communicates.** Keep document readability, qualification evidence and factual verification visible separately.

## 2. Application workflow

Today, a candidate reviews the posting and match analysis, then can generate a resume and cover letter independently. The proposed workflow links those steps and introduces a review before each approval.

```text
Job posting ──► Requirements + eligibility questions
                         │
Confirmed evidence ──► Candidate fit ──► Apply or skip
                                             │ Apply
                                             ▼
                                      Select evidence
                                             │
                                             ▼
Original resume                       Draft and export ◄────┐
       │                                     │              │
       ▼                                     ▼              │
Baseline review                      Review tailored PDF    │
       │                                     │              │
       └───────────────────────────► Compare results        │
                                             │              │
                                     Check claims ─────► Revise
                                             │ Approve
                                             ▼
Personal context + employer facts ──► Write cover letter
                                             │
                                     Review both files
                                             ▼
                                      Approve export
```

Use the same posting and rubric for both resume reviews. Keep each review independent until the comparison step. If the employer requests only a resume, skip the letter.

## 3. Personal library

A useful library distinguishes what a project achieved, what the candidate did and what the candidate wants to share. Retain enough evidence to answer a follow-up question in an interview.

### 3.1 Store individual achievements

Currently, each library entry contains something like this.

```text
Project
├── Title
├── Organization
├── Dates
├── What I did
├── Results
├── Skills
├── STAR stories
├── Summary
└── Gaps
```

A single project can support several roles. Consider these hypothetical contributions to a distributed system.

| Achievement | Relevant positions |
|---|---|
| Implemented a distributed task scheduler | Backend, distributed systems |
| Designed Redis-based task coordination | Backend, infrastructure |
| Conducted load testing using Locust | Performance engineering |
| Provisioned AWS infrastructure with Terraform | DevOps, cloud |
| Investigated failure recovery mechanisms | SRE, distributed systems |
| Designed experiment data analysis scripts | Data engineering |

When applying for different jobs, the AI should select different achievements from the same project.

I would change the library structure to something like this.

```text
Project
├── Basic information
├── Project overview
├── My responsibilities
├── Team size and context
├── Technologies
├── Achievements
│   ├── Achievement 1
│   │   ├── Problem
│   │   ├── My action
│   │   ├── Technical approach
│   │   ├── Result
│   │   ├── Metrics
│   │   ├── Skills demonstrated
│   │   ├── Supporting evidence
│   │   └── Confirmation status
│   ├── Achievement 2
│   └── Achievement 3
├── Interview stories
└── Missing information
```

This gives the resume generator much finer control over content selection.

### 3.2 Distinguish personal contributions from team achievements

This is particularly important for your university group projects.

A project repository might demonstrate that the team implemented a sophisticated system. That alone doesn't establish which parts you personally implemented.

I would introduce three fields for every achievement.

| Field | Example |
|---|---|
| Project achievement | The system supports automatic task recovery |
| Personal contribution | I implemented the recovery worker |
| Evidence | Source file, PR, experiment report or personal confirmation |

The current project-reading prompt already recognizes this problem to some extent. I would make the distinction explicit in the database schema.

### 3.3 Improve the project-reading prompt

The current prompt in [prompts.py](jobdesk/ai/prompts.py) asks Claude to read a project and produce one library entry.

I would change its objective from summarizing a project to extracting reusable resume material.

**Suggested prompt addition**

```text
Your objective is to identify distinct, verifiable achievements
that could be used in different versions of a technical resume.

Answer these questions for each achievement.

1. What technical problem was being solved?
2. What was implemented?
3. What engineering decisions were made?
4. Which technologies were used and why?
5. What was the measurable or observable outcome?
6. What evidence supports this claim?
7. What can be attributed to the candidate personally?
8. Which job categories would find this achievement relevant?

Preserve technically meaningful details.

Keep the following categories separate.
- Implemented functionality
- Proposed functionality
- Experimental results
- Team contributions
- Confirmed personal contributions

Never treat a design proposal as an implemented feature.
Never treat a team achievement as an individual contribution
without supporting evidence.

If a contribution or metric is unclear, generate a specific
question for the candidate.
```

### 3.4 Let AI interview you about missing information

I think this could become one of Jobdesk's most valuable features.

Currently, the library identifies gaps. I would make those gaps interactive.

For example, after reading a project, Jobdesk could ask you specific questions.

> **Distributed Task System**
>
> - Which components did you personally implement?
> - How many concurrent users did you test?
> - What was the original performance bottleneck?
> - What changed after your optimization?
> - Why did your team choose Redis?
> - What was the most difficult engineering decision?

You answer once, and Jobdesk stores the confirmed information for future applications.

This gradually builds a much richer personal knowledge base.

### 3.5 Preserve manually confirmed information

There is an implementation issue worth fixing early.

In [library.py:128–154](jobdesk/services/library.py#L128), `replace_entries()` deletes existing entries and inserts newly extracted ones with confirmation reset.

This means reprocessing a project can remove your manual edits and previous confirmations.

I would introduce the following workflow.

```text
Existing confirmed entry
          +
Newly extracted information
          │
          ▼
      Compare changes
          │
          ▼
  Accept / Reject / Merge
```

Keep a stable ID for each achievement across imports. Preserve accepted edits, show conflicts side by side, and ask for confirmation before changing a verified claim. If new evidence contradicts a claim, flag it for review and keep a record of which document versions used it.

### 3.6 Capture coursework and development notes

Count courses as evidence of study. Store the course name, term, topics and links to any assignments, reports or projects. Use topic tags for retrieval. Match the wording to the evidence available.

| Source | Supported wording | Ask before claiming more |
|---|---|---|
| Course notes covering Raft | Studied Raft leader election | Did you implement or test it? |
| An assignment and a confirmed contribution | Implemented idempotent retries in a course project | Which failure cases did you test? |
| A team report with a benchmark | The team measured recovery time under a specified workload | Which component or experiment did you own? |

Allow a candidate to attach selected, redacted excerpts from an AI conversation while importing a project. Extract decisions, alternatives and unresolved questions. Check any proposed implementation or performance claim against code, test results or the candidate’s confirmation. Keep the excerpt linked to its source and exclude unselected chat history.

For each project, store optional repository, demo and documentation URLs. Include a link in the resume only when the candidate confirms it is shareable and useful to this employer.

### 3.7 Collect personal context for cover letters

Add **Personal Profile** alongside work, projects and education. Keep it separate from the AI-generated profile summary. Invite short answers in the candidate’s own words.

| Reusable context | Example question |
|---|---|
| Background and career changes | What led you to graduate study or a change of field? |
| Technical interests | Which engineering problem did you keep thinking about after the project ended? |
| Decisions and setbacks | When did a failed approach change how you work? |
| Career goals and values | What would you like to learn or contribute in your next role? |
| Writing style | Which short example sounds most like you? |

Give each answer a sharing setting. **Private** stays out of AI inputs and exports. **Drafting context** may guide tone or selection without revealing personal details in the letter. **Approved for inclusion** can appear in the application. Confirm the selection per job and allow a one-off motivation that applies only to that employer.

The [entry formatter](jobdesk/ai/prompts.py#L16) currently includes stories when building the library text. Filter content before building each prompt. Use confirmed work and project evidence when evaluating technical qualifications.

## 4. Resume generation

The current resume prompt has good formatting constraints, truthfulness rules, and length controls.

The main weakness is that it asks the AI to perform too many decisions in a single generation step.

### 4.1 Analyze the job requirements first

Currently, the Jobdesk prompt requests 10–25 keywords from a posting.

I would extract a structured requirement list as well.

For example, for a hypothetical backend internship.

| ID | Requirement | Importance | Category |
|---|---|---|---|
| R1 | Python or Java | Required | Language |
| R2 | REST API development | Required | Backend |
| R3 | SQL databases | Required | Database |
| R4 | Distributed systems | Preferred | Architecture |
| R5 | AWS | Preferred | Cloud |
| R6 | Communication skills | Required | Collaboration |
| R7 | Currently enrolled in a degree | Mandatory | Eligibility |

Each requirement should retain the original wording from the posting.

This becomes the shared foundation for matching, generation, and evaluation.

### 4.2 Add a resume planning step

Before generating any resume text, ask AI to prepare a content plan.

For example, using hypothetical library evidence.

| Requirement | Selected evidence | Where to demonstrate |
|---|---|---|
| Python | Personal application project | Project 1 |
| REST APIs | FastAPI backend implementation | Project 1 |
| SQL | Database optimization project | Project 2 |
| Distributed systems | Distributed task execution project | Project 3 |
| AWS | Infrastructure deployment | Project 3 |
| Communication | Team coordination | Experience |
| Degree enrollment | Current graduate program | Education |

Have the planner choose three to five strengths supported by confirmed achievements. Record each strength’s requirement IDs, evidence IDs, proposed section and space budget. Explain one difficult exclusion so the candidate can swap in a better example. Prefer a few persuasive accomplishments over a catalogue of everything the candidate has done.

#### Suggested planning prompt

```text
Rank requirements using the posting's wording. Preserve alternatives
such as "Python or Java". Separate eligibility questions from skills.

Choose the strongest supported claims. For each, identify the evidence,
the requirement it addresses, and where it will appear. Flag unsupported
requirements. Explain which examples would be lost if space runs out.
Never turn a course topic or a team's result into personal ownership.
```

#### An existing missed opportunity

Your current match analysis already returns `relevant_entry_ids`.

However, in [documents.py:227–235](jobdesk/services/documents.py#L227), resume generation receives the full confirmed library without explicitly receiving the earlier match analysis or its ranked entry IDs.

Pass the match analysis into planning. Validate its entry IDs against the current confirmed library before reuse. The independent reviewer should receive only the job requirements and the document being scored.

### 4.3 Improve the resume writing prompt

The current prompt emphasizes formatting and word budgets. I would add stronger instructions about engineering depth and differentiation.

**Suggested prompt addition**

```text
Write a one-page resume using the agreed plan and template budget.

If a summary is enabled, use fewer than 50 words. Open with an accurate
professional or academic identity. Connect two or three supported
strengths to this role. Avoid generic adjectives and inflated seniority.

Use the posting's terminology where accurate. Expand an important
abbreviation once when helpful, for example Amazon Web Services (AWS).
Show priority skills in a concrete contribution when the evidence allows.
Avoid repetition for the sake of keyword counts.

Use these priorities in order.

1. Demonstrate the most important job requirements.
2. Show concrete evidence of the candidate's engineering ability.
3. Highlight technical decisions, complexity and outcomes.
4. Differentiate the candidate from applicants with similar skills.
5. Maintain readability and concise wording.

Apply these rules to every bullet.
- Describe a specific contribution.
- Explain the technical approach when it adds useful information.
- Include a verified outcome when available.
- Prefer concrete engineering details over generic descriptions.
- Use a metric only when the evidence supports the exact claim.
- Avoid repeating the same achievement across sections.
- Avoid vague adjectives such as scalable, robust and efficient
  unless supported by specific evidence.

A skill should preferably be demonstrated in a project or
experience bullet when supporting evidence exists.

For each generated bullet, return its supporting achievement IDs
and the job requirement IDs it addresses.

Do not include these internal IDs in the exported resume.
```

The [handbook’s summary guidance](https://www.techinterviewhandbook.org/resume/#how-to-write-a-professional-summary-for-a-software-engineer) informs the length and focus above. To support bullet-level evidence, extend the [resume schema](jobdesk/ai/schemas.py#L81) and preserve the links through [cleanup and export](jobdesk/services/documents.py#L128). Currently the schema asks for document-level entry IDs and cleanup discards them.

The following bullets illustrate how the wording changes with stronger evidence.

**Weak bullet**

> Developed a scalable distributed system using Python and Redis.

**Better bullet**

> Implemented Redis-backed task coordination and worker recovery in Python to reassign unfinished tasks after worker failures.

**Even better, if verified metrics exist**

> Implemented Redis-backed worker recovery, reducing failed-task recovery time from 30 seconds to 5 seconds in controlled load tests.

The third version should only be generated if those exact measurements exist in the library. The numbers here are illustrative.

### 4.4 Improve the shortening prompt

I found a specific weakness in [prompts.py:196–204](jobdesk/ai/prompts.py#L196).

The current shortening prompt asks Claude to remove the least relevant bullets, but it only receives the resume content and length budget.

Without the job description, the shortener can delete the only evidence for a required skill.

I would pass the following information into the shortening step.

- Job requirements and their importance.
- Resume content plan.
- Current resume.
- Requirement coverage of each bullet.
- Target length.

Use the following shortening instructions.

```text
Preserve evidence for mandatory and required qualifications.

Shorten in this order.

1. Remove redundant wording.
2. Remove generic summary statements.
3. Merge overlapping bullets.
4. Remove low-priority achievements.
5. Remove lower-priority projects if necessary.

Do not remove the only evidence of an important requirement
without reporting the resulting coverage gap.
```

### 4.5 Make resume sections flexible

Your existing Word template is worth preserving. However, I would allow more flexible content allocation.

| Section | Current approach | Suggested approach |
|---|---|---|
| Summary | 2–3 sentences | Optional, based on value |
| Skills | 3–5 lines | Prioritize relevant skills |
| Projects | AI selects projects | Rank by requirement coverage |
| Experience | Most recent first | Keep chronology, prioritize relevant bullets |
| Education | Fixed | Allow relevant coursework when useful |
| Bullet count | Based on original resume | Allocate according to relevance |

Add **Settings → Resume format** for persistent layout choices and allow an override on the application. Use **Guide** for writing preferences. Show a preview and the measured page count after each change.

- Offer an education-first layout for students and an experience-first layout for candidates with relevant work history. Preserve the original Word layout as the default.
- Let the candidate toggle the summary, select coursework and set a project limit. Offer public links when available. Avoid filling a quota with weak projects.
- Keep the template readable with a single column, conventional headings, selectable text and a suggested minimum of 10 pt. Keep essential contact details in the body of the document.

The [template builder](jobdesk/services/resume_doc.py#L193) currently expects a summary heading and preserves education. Supporting these options requires changes to template creation and rendering. Test each layout with the plain-text check in section 6.3.

## 5. Cover letter generation

**Write the letter after the candidate approves a resume.** Use one engineering experience to explain a decision, why it mattered and how it connects to the employer’s work. A reader should understand the candidate’s value even if they read the letter first.

The [handbook’s cover letter example](https://www.techinterviewhandbook.org/resume/#crafting-the-perfect-cover-letter) shows how a personal observation can develop into a career choice and eventually a reason to join a specific employer. Borrow that narrative structure only when the candidate has a genuine connection to share. A concrete technical challenge is also a good opening.

### 5.1 Give the writer the right inputs

The [current generator](jobdesk/services/documents.py#L252) calls the [letter prompt](jobdesk/ai/prompts.py#L207) with the job, library, guide, name and date. It has no access to the resume the candidate will submit. Add the following inputs.

| Input | What the writer should do with it |
|---|---|
| Approved resume version | Check claims, terminology and dates. Identify an achievement worth expanding. |
| Job description and prioritized requirements | Choose one or two employer needs the candidate can address. |
| Confirmed evidence | Find the problem, decision, personal action and outcome behind a resume bullet. |
| Personal Profile and optional note for this job | Use only permitted details. Prefer the candidate’s own explanation of their motivation. |
| Company material | Identify a specific product, user problem or team goal. Keep the source available for review. |
| Writing preferences and employer instructions | Respect requested length, questions, tone and format. |

Before drafting, offer one optional question based on the selected example, such as *What made you choose this approach over the alternative?* If the candidate skips it, proceed with verified details.

**Optional company research.** Start with the supplied posting. Let the candidate attach approved excerpts from an official product page, engineering blog or careers page. Record the URL, retrieval date and supporting passage. A future research step could refresh those facts separately. Keep the existing authenticated job-page capture workflow intact. If the posting is the only source, refer to a specific responsibility it describes.

### 5.2 Choose a narrative

| Paragraph | Purpose | What the reader learns |
|---|---|---|
| Opening | Make the connection quickly | Which problem interests the candidate, or which qualification makes them a fit? |
| Development | Explain the path | What experience shaped how the candidate approaches this problem? |
| Evidence | Explore a decision | What did the candidate personally do, why, and what happened? |
| Closing | Connect the story to this team | Where could the candidate contribute to this employer’s stated goals? |

Combine development and evidence for a shorter letter. The default is **250–350 words in three or four paragraphs on one page**, consistent with the [existing guide](jobdesk/db.py#L178). A shorter letter is fine when it tells the story completely. Employer instructions take priority.

**Illustrative example** — assume every detail below has been confirmed.

- **Resume bullet** — Implemented retries for failed background jobs.
- **Additional context for the letter** — “When a worker timed out, the hardest question was whether it had already finished the job. I added a check for completed work before retrying, then tested what happened when the same request arrived twice. Your team’s work on reliable order processing is where I’d like to apply that experience.”

The reasoning and test add information. The employer connection belongs only in a letter for a team whose materials support it.

### 5.3 Proposed cover letter prompt

```text
Write a first-person cover letter for the specified role. The reader
should understand why this opportunity fits the candidate and how
the candidate could contribute, even without reading the resume.

Use the approved resume, job posting, confirmed library evidence,
permitted personal context, supplied company facts and writing guide.
Follow employer instructions on length, format and questions.

Choose one central story.
- Identify an important employer need and one confirmed experience
  that demonstrates a relevant contribution.
- Read the resume first. Find a decision, obstacle, trade-off or
  lesson that the resume leaves unexplained.
- Use a personal motivation only when the candidate supplied it and
  approved its inclusion. Otherwise open with concrete qualifications.

Write three or four connected paragraphs, normally 250–350 words.
1. Establish the role and a specific connection in the first few lines.
2. Explain how the candidate developed the relevant capability or
   interest. Combine this with the next paragraph when appropriate.
3. Describe the challenge, the candidate's decision and its outcome.
   Keep team outcomes and individual actions distinct. Use a number
   only when its value, scope and attribution are supported.
4. Connect that experience to a stated team need. Say what the
   candidate could contribute and close with a brief thank-you.

Use plain, natural English. Avoid generic praise, technology lists,
copied resume bullets and forced personal anecdotes. Never infer
emotions, life events, company culture, eligibility or availability.
A posted work term alone does not establish the candidate's availability.
Omit unsupported details. Keep internal notes and sources out of the letter.

Before returning the draft, check names, dates, grammar and consistency.
If replacing the company name leaves the whole letter equally suitable
for another employer, strengthen one connection using supplied facts.
If company details are sparse, use a specific responsibility in the posting.

Return greeting, paragraphs and closing in the required JSON structure.
The application supplies the header, date and signature.
```

Keep the three output fields compatible with the [letter schema](jobdesk/ai/schemas.py#L98). Show optional questions and review findings outside the exported letter. Updating default text alone would leave existing installations unchanged because [database initialization](jobdesk/db.py#L227) preserves saved guide rows. Offer a preview of revised rules before replacing any personal edits.

### 5.4 Review the letter alongside the resume

First compare names, roles, dates, quantities, personal ownership and employer facts with their sources. Flag unsupported statements for correction regardless of the writing score. Then assess the letter using this proposed rubric.

| Dimension | Weight | Review question |
|---|---:|---|
| Authenticity and motivation | 20 | Is the opening credible and grounded in the candidate’s experience? |
| Employer and role specificity | 20 | Which sentence connects to this team’s actual work? |
| Relevant achievement | 20 | Can the reader identify the candidate’s action and its significance? |
| Narrative coherence | 15 | Does the experience lead naturally to the proposed contribution? |
| Added context | 10 | What does the reader learn beyond the resume? |
| Clarity and voice | 10 | Does it sound natural when read aloud? |
| Mechanics | 5 | Are names, grammar, spelling and formatting correct? |
| **Total** | **100** | |

Use the same 0–4 rating scale and weighted calculation as the resume review in section 6.2. A direct, evidence-based opening can earn full credit when no personal story is available. Report the strongest sentence, the most generic sentence and one supported revision. If the approved resume changes, mark the letter for another consistency check before export.

## 6. Resume evaluation

**Use an employer-facing content score, a separate file-readability checklist and an independent fact check.** A technically readable PDF can still give a weak account of the candidate. Check truthfulness independently of the writing score.

Keep two scores distinct.

| | Candidate fit score | Resume fit score |
|---|---|---|
| Question | Am I qualified for this job? | Does my resume demonstrate my qualifications? |
| Inputs | Library + job description | Final resume + job description |
| When | Before applying | After generating |
| Purpose | Decide whether to apply | Improve the application |
| Can rewriting improve it? | Generally no | Yes |

Here is an illustrative comparison.

```text
Candidate fit       85 / 100  █████████████████░░░
Original resume     58 / 100  ████████████░░░░░░░░
Tailored resume     79 / 100  ████████████████░░░░
```

The tailored resume gained 21 points. The evidence table should show which changes account for the difference.

### 6.1 Introduce a consistent scoring rubric

Remove the assumed score distribution and interview likelihood from the [matching prompt](jobdesk/ai/prompts.py#L137). Jobdesk can show evidence of fit and explain gaps. Predicting an interview would require calibrated outcome data.

For **candidate fit**, assess confirmed evidence against required and preferred qualifications using the scale in section 6.2. For **resume fit**, use only what the submitted resume communicates. Use these initial weights for resume fit.

| Dimension | Weight | Evaluation |
|---|---:|---|
| Required qualifications | 30 | Coverage and strength of evidence |
| Preferred qualifications | 10 | Additional relevant qualifications |
| Technical depth | 15 | Implementation details and engineering decisions |
| Achievements and impact | 15 | Concrete outcomes and contributions |
| Relevance | 10 | Effective use of limited space |
| Clarity and readability | 10 | Concise, understandable writing |
| Professional positioning | 5 | Does the summary or first substantive section make the target role and strengths clear? |
| Skill demonstration | 5 | Are priority tools connected to specific actions in context? |
| **Total** | **100** | |

Keep the same criteria across versions, including when a summary is omitted. If a category genuinely does not apply, such as preferred qualifications in a posting with none, remove its weight from the denominator for both versions. Missing evidence for an applicable requirement earns zero.

Show explicit eligibility conditions separately as **confirmed**, **conflict** or **unknown**. Ask the candidate about unknowns. Avoid treating silence about a requirement as proof of ineligibility.

### 6.2 Evaluate evidence quality

Finding a keyword is insufficient.

Consider a requirement for PostgreSQL experience.

| Resume evidence | Assessment |
|---|---|
| PostgreSQL is absent | Missing |
| PostgreSQL appears in Skills | Mentioned |
| Built an application using PostgreSQL | Demonstrated |
| Optimized PostgreSQL queries using execution plans and indexes | Strong |
| Demonstrates optimization with verified benchmark results | Strong with measurable impact |

The current keyword report would mark all four mentions as found if the text uses the same spelling. A meaningful evaluator should distinguish them.

I would use an evidence scale.

```text
0 — No evidence
1 — Mentioned
2 — Applied in a relevant context
3 — Demonstrated with specific technical details
4 — Strong evidence with outcome or meaningful complexity
```

Have the reviewer quote evidence and assign a rating for each requirement. Average the requirement ratings within each group. Rate the remaining content dimensions from 0 to 4, where 0 means absent, 2 means adequate and 4 means strong. Require a reason for each rating.

Python calculates the percentage as `100 × sum(weight × rating) / (4 × sum(applicable weights))`. For candidate fit, use the required and preferred groups alone with the same 30 and 10 weights. Compare original and tailored **resume** scores with each other. If no qualifications can be assessed, show “Insufficient requirements” and leave the score blank. Round the final total once.

#### Keyword placement

Show where each term occurs. Normalize common aliases such as AWS and Amazon Web Services. Count equivalent terms once per requirement and preserve meaningful distinctions between technologies. A repeated keyword alone should never raise an evidence rating.

| Example term | Skills | Work or projects | Interpretation |
|---|---|---|---|
| Python | Yes | Describes a service implemented in Python | Applied |
| AWS | Yes | No example | Mentioned only |
| PostgreSQL | No | Explains an index choice and observed outcome | Demonstrated in context |

### 6.3 Evaluate the actual exported resume

Currently, [documents.py:163–175](jobdesk/services/documents.py#L163) constructs text from the generated resume content for keyword checking.

That representation excludes fixed template content such as education, and it may not reflect manual Word edits.

Apply the [handbook’s plain-text test](https://www.techinterviewhandbook.org/resume/#the-plain-text-file-test) to the submitted PDF after generation, shortening or manual editing. Display each result as **pass**, **review** or **unavailable**.

| Check | Proposed method |
|---|---|
| Text and character integrity | Extract each page with `pypdf` and flag empty text, missing passages and broken characters. |
| Reading order | Show a plain-text preview. Compare heading order and bullet placement with the source DOCX. |
| Completeness | Verify contact details, education, dates and selected achievements against the approved document. |
| Layout | Inspect DOCX columns, font sizes and styles. Review the PDF visually for wrapping, clipping and page count. |
| Terminology | Show where key terms appear and whether a work or project example supports them. |

If export or extraction fails, label any DOCX review as provisional. Allow the candidate to inspect the file and retry. These checks indicate readability risks. They cannot reveal an employer’s actual ATS ranking.

#### Verify factual claims separately

After independent scoring, compare the exported claims against the confirmed source for each achievement. Check employer, title, dates, ownership, technologies and the context of every metric. The current [fact warnings](jobdesk/services/documents.py#L113) search a combined library text for companies, dates and skills. A number that belongs to one project cannot substantiate a claim about another.

Show the sentence, source and discrepancy. Offer correction, removal or confirmation. Keep these warnings visible even when the resume score improves.

### 6.4 Use an independent reviewer

Limit the first review to four inputs.

- Job description.
- Structured requirements.
- Final resume.
- Evaluation rubric.

It should **not receive your full library, previous match score, or the generator's explanation**.

Otherwise, the reviewer might give you credit for experience that a recruiter cannot see on your resume.

#### Suggested evaluation prompt

```text
You are an independent technical resume reviewer.

Evaluate the candidate using only the resume and job description
provided below.

Do not assume the candidate has experience that is absent from
the resume.

Repeat these steps for each job requirement.

1. Identify the exact supporting resume text.
2. Classify the strength of evidence from 0 to 4.
3. Explain what is demonstrated.
4. Explain what remains unclear or missing.
5. Suggest a specific improvement where appropriate.

Distinguish between mentioning a technology and demonstrating
its practical use.

Rate each applicable dimension in the supplied rubric from 0 to 4.
Quote supporting text and give a reason for the rating. For missing
evidence, return an empty quotation and identify the gap. Keep eligibility
questions separate. Give equal consideration to a clear first section
when the resume has no summary.

Identify the three most important weaknesses.

Do not estimate interview probability.
Do not assume a particular score distribution.
Do not invent qualifications or suggest unsupported claims.

Return structured results with supporting quotations.
```

After that, a separate comparison against the library can discover missing opportunities and unsupported claims.

### 6.5 Show actionable feedback

I would design the evaluation page like this.

```text
╭──────────────────────────────────────────────────╮
│ Resume evaluation                                │
│ Backend Software Engineer Intern                 │
│                                                  │
│ Original resume                   58 / 100        │
│ Tailored resume                   79 / 100        │
│ Improvement                      +21 points      │
│                                                  │
│ Required qualifications    ████████░░  24/30     │
│ Preferred qualifications   ██████░░░░   6/10     │
│ Technical depth            ████████░░  12/15     │
│ Achievements               ███████░░░  10/15     │
│ Relevance                  █████████░   9/10     │
│ Readability                ████████░░   8/10     │
│ Professional positioning   ██████████   5/5      │
│ Skill demonstration        ██████████   5/5      │
╰──────────────────────────────────────────────────╯
```

Below that, show a requirement-by-requirement comparison.

| Requirement | Library | Resume | Suggested action |
|---|---|---|---|
| Python | ✅ Strong | ✅ Strong | Keep |
| REST API | ✅ Strong | 🟡 Mentioned | Add implementation details |
| PostgreSQL | ✅ Strong | ❌ Missing | Include database project |
| AWS | 🟡 Partial | 🟡 Partial | Clarify deployment experience |
| Kubernetes | ❌ Missing | ❌ Missing | Do not add |
| Enrollment | ✅ Confirmed | ✅ Present | Keep |

Classify each gap before suggesting changes.

- **Unknown** — Neither the resume nor the library establishes the qualification. Ask for evidence.
- **Confirmed gap** — The candidate lacks the qualification. Leave it out and flag its importance.
- **Omitted evidence** — The library supports a claim missing from the resume. Suggest where to add it.
- **Weak presentation** — The resume mentions a skill. Suggest a supported example that illustrates it.

Only the last two cases are ready for rewriting.

---

## 7. Add an automatic improvement loop

Once evaluation exists, Jobdesk can improve a resume based on specific feedback.

```text
Generate V1
     │
     ▼
Evaluate V1 ──────► 72/100
     │
     ▼
Identify supported improvements
     │
     ▼
Generate V2
     │
     ▼
Evaluate V2 ──────► 81/100
     │
     ▼
Compare changes
     │
     ▼
User approval
```

I would allow at most one or two automatic revision rounds initially.

Unlimited revisions can encourage keyword stuffing, unnecessary rewriting, and optimization for the evaluator's preferences.

Each version should be preserved.

| Version | Score | Changes |
|---|---:|---|
| Original | 58 | Base resume |
| V1 | 72 | Tailored project selection |
| V2 | 81 | Improved technical evidence |
| Final | 81 | Manually approved |

Allow the candidate to compare versions, restore an earlier version and accept or reject individual edits. Keep the approved file separate from drafts. Repeat the review when the final file changes.

Any revision that introduces unsupported claims should be flagged regardless of score.

---

## 8. Changes to the AI calls

The local [AI call reference](ai-calls.html) describes eleven prompts. Use the [prompt builders](jobdesk/ai/prompts.py) and [schemas](jobdesk/ai/schemas.py) as the implementation reference. The connection test lives in [ai_check.py](jobdesk/services/ai_check.py#L11).

| Existing call | Proposed change |
|---|---|
| 1. Organize document | Extract achievements, evidence, coursework and questions |
| 2. Read project folder | Record attribution, distinguish proposed work from implemented work and compare imports |
| 3. Profile summary | Summarize confirmed material while respecting sharing settings |
| 4. Read job posting | Extract requirements, importance, alternatives and eligibility clauses |
| 5. Match analysis | Rate confirmed evidence and propose the initial content plan |
| 6. Tailor resume | Use the plan, template settings and stable evidence references |
| 7. Shorten resume | Retain the strongest evidence for high-priority requirements |
| 8. Cover letter | Use the approved resume, selected personal context and sourced employer facts |
| 9–11. Interview questions, answers and connection test | Keep the current scope |

Use separate calls for independent resume review and optional revision. After scoring, compare claims with the library and review the letter against the approved resume. Ask clarification questions only when a gap matters. Python can handle page checks, score arithmetic, source ID validation and version comparisons.

## 9. Implementation priorities

Start with the shared requirements and the baseline review so that later writing changes can be measured. Preserve the current approved documents while testing new prompts.

| Priority | Deliverable | Acceptance check |
|---|---|---|
| P0 | Preserve library edits and stable IDs | Reimporting an edited project presents a diff and preserves confirmed corrections. |
| P0 | Structured requirements and independent resume review | The original and tailored resumes are scored against the same posting and rubric, each with its own evidence. |
| P0 | PDF readability and job-aware shortening | A missing section is reported. Shortening flags any lost required evidence. |
| P1 | Achievement records, coursework, personal context and planning | Each selected claim traces to confirmed evidence. Private notes stay out of prompts. |
| P1 | Resume versions and claim checks | User edits survive a new draft. Unsupported claims stay visible until resolved. |
| P1 | Resume-based cover letter and review | The writer can explain a confirmed decision, handle missing motivation and flag a changed resume. |
| P2 | Format controls, optional company sources and clarification | The candidate can preview layouts, inspect employer sources and skip personal questions. |
| P2 | Limited revision loop | Revisions preserve earlier versions and stop after the configured limit. |

## 10. How to validate the improvements

Select 10–15 real postings across backend, full-stack, cloud and infrastructure roles. Freeze the job text, requirement list and rubric for each comparison. Record the library version, model and prompt version.

1. **Compare resumes.** Review the original, current Jobdesk output and revised output in random order without version labels. Record supported coverage, technical specificity, unsupported claims, parsing problems and minutes of manual editing.
2. **Compare letters.** Give reviewers the posting and approved resume. Ask what new detail the letter adds and which sentence depends on the particular company. Try swapping the employer name. Test one application with no personal note and another with a private story that must stay out of the prompt.
3. **Check repeatability.** Score the same unchanged file more than once. Treat differences within the observed variation cautiously. Inspect disputed ratings against the cited passages.
4. **Exercise failure cases.** Reimport a corrected project, offer a team-only metric, provide a proposed feature from a chat, omit a preferred qualification category, break PDF extraction and edit the approved resume after generating the letter.

Prefer changes that make confirmed experience easier to find, reduce manual editing and avoid new unsupported statements. A higher score alone is insufficient evidence of improvement.
