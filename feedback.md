feedback Nov 24 fixed
1. a chrome extension for adding a job to the software
2. job link is required
3. deadline is not required
4. jobs in progress, match analysis,  edit details, back to the edit page, but have to analyze again to back to match analysis.
5. bullet points for match analysis summarize 
6. add AI connection test



new workflow: 
The important changes are planning before writing, evaluating after writing, and revising based on specific feedback.

cover letter is generated based on resume.
         Personal library
        Confirmed evidence
                │
                ▼
Job description ──► Requirement analysis
                          │
                          ▼
                   Candidate fit score
                          │
                          ▼
                    Decide to apply
                          │
                          ▼
                   Content selection
                   Resume strategy
                          │
                          ▼
                  Generate resume ◄─────────┐
                          │                 │
                          ▼                 │
                  Independent review        │
                          │                 │
                          ▼                 │
                   Resume fit score         │
                          │                 │
                     Needs work? ── Yes ──► Revise
                          │
                          No
                          │
                          ▼
                   Approve resume
                          │
                          ▼
                 Generate cover letter
                          │
                          ▼
                  Consistency check
                          │
                          ▼
                     Final export

library structure
**should courses be counted. only record keywords? like raft, idempotency, fault tolerance.**
**experience**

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


Improve the project-reading prompt

Let AI interview you about missing information, to build and rich personal knowledge base.


3.5 Preserve manually confirmed information
a continuous project, imported one month ago, and do the import action again, and use this workflow.

There is an implementation issue worth fixing early.

In [library.py (line 128)](jobdesk/jobdesk/services/library.py#L128), replace_entries() deletes existing entries and inserts newly extracted ones with confirmation reset.

This means reprocessing a project can remove your manual edits and previous confirmations.

I would introduce the following workflow.
Existing confirmed entry
          +
Newly extracted information
          │
          ▼
      Compare changes
          │
          ▼
  Accept / Reject / Merge
Your personal corrections should survive future synchronization.


**during the devlopment of a project, ask ai to import the project to library. not only the repository but also the conversation with AI.**



4.1 Analyze the job requirements first
Currently, Jobdesk extracts approximately 10–25 keywords from a posting.

I would extract a structured requirement list as well.

For example, for a hypothetical backend internship.
ID	Requirement	Importance	Category
R1	Python or Java	Required	Language
R2	REST API development	Required	Backend
R3	SQL databases	Required	Database
R4	Distributed systems	Preferred	Architecture
R5	AWS	Preferred	Cloud
R6	Communication skills	Required	Collaboration
R7	Currently enrolled in a degree	Mandatory	Eligibility


Each requirement should retain the original wording from the posting.

This becomes the shared foundation for matching, generation, and evaluation.



4.2 Add a resume planning step
Before generating any resume text, ask AI to prepare a content plan.

For example, using hypothetical library evidence.
Requirement	Selected evidence	Where to demonstrate
Python	Personal application project	Project 1
REST APIs	FastAPI backend implementation	Project 1
SQL	Database optimization project	Project 2
Distributed systems	Distributed task execution project	Project 3
AWS	Infrastructure deployment	Project 3
Communication	Team coordination	Experience
Degree enrollment	Current graduate program	Education


The plan should also explain which projects were excluded and why.



4.4 Improve the shortening prompt
I would pass the following information into the shortening step.
- Job requirements and their importance.
- Resume content plan.
- Current resume.
- Requirement coverage of each bullet.
- Target length.
Then instruct it to:
Preserve evidence for mandatory and required qualifications.

Shorten in this order:

1. Remove redundant wording.
2. Remove generic summary statements.
3. Merge overlapping bullets.
4. Remove low-priority achievements.
5. Remove lower-priority projects if necessary.

Do not remove the only evidence of an important requirement
without reporting the resulting coverage gap.



4.5 Make resume sections flexible
**need a place to control the resume format?**

Your existing Word template is worth preserving. However, I would allow more flexible content allocation.
Section	Current approach	Suggested approach
Summary	2–3 sentences	Optional, based on value
Skills	3–5 lines	Prioritize relevant skills
Projects	AI selects projects	Rank by requirement coverage
Experience	Most recent first	Keep chronology, prioritize relevant bullets
Education	Fixed	Allow relevant coursework when useful
Bullet count	Based on original resume	Allocate according to relevance


For a graduate student applying for software engineering positions, I would particularly experiment with whether removing the summary creates space for stronger technical achievements.




5. Cover letter generation
Currently, the cover letter generator receives the job description, library, and writing guide.

It doesn't receive the generated resume. See [documents.py (line 252)](jobdesk/jobdesk/services/documents.py#L252).

This can produce repetition, inconsistent emphasis, or even conflicting descriptions of the same experience.
5.1 Generate it after the resume
I would use these inputs.
Job description
       +
Confirmed library
       +
Approved tailored resume
       +
Important job requirements
       +
Cover letter guide
       │
       ▼
Generate cover letter



**coverletter prompt comes from this part**
**personal motivation, genuine personal context.**

Crafting the perfect cover letter
Your cover letter serves as a handshake, an introduction to the professional persona encapsulated in your resume. It's an avenue to express your genuine interest in a position or a particular company, portraying the value you can add to the organization. Unlike the formal tone of a resume, a cover letter allows for a unique, creative expression of your personal brand, ensuring it complements rather than replicates your resume.

Tailoring is key in crafting a compelling cover letter. It is about aligning your skills and aspirations with the role at hand, going beyond mere name switches. Hence, delve into the company's ethos, the industry, and the specific role, letting your cover letter reflect a clear understanding and a deliberate choice. You need to show that you have done your research and you understand the company mission and how you will contribute toward that goal.

Expert tip
The cover letter should highlight the resume, rather than duplicate the content (which is what is seen too often). In some cases, the cover letter will be the first document, and sometimes, the only document an employer or recruiter sees, and as such, should make a stellar first impression.

Here's a structure to transform your cover letter into a compelling narrative:

Capture Attention: In your opening paragraph, succinctly present the primary reasons you are an ideal candidate for the job.
Express Your Value: Highlight what you bring to the table, how you can contribute to the company's goals.
Narrate Succinctly: People resonate with stories. Share a brief, relevant narrative that leaves the reader intrigued. Similar to your resume, you should very rarely go beyond the one page limit.
Common pitfalls to avoid on your cover letter
The Generic Trap: Tailor your cover letter to the job and company. Avoid a one-size-fits-all approach.
Repetition: Your cover letter should accentuate your resume, not echo it.
Over-verbosity: Keep it crisp, to the point, and under a page.
Sloppiness: Errors in spelling or grammar reflect poorly on your attention to detail. Proofread meticulously.
Practical tips
Align your qualifications with the employer's needs.
Keep it engaging. Avoid cliches and standard phrases. Your first paragraph should capture the attention of the employer.
Ensure your cover letter is free from errors. Enlist a friend to review it or put it aside and review with fresh eyes later.
Cover letter example and evaluation
Example of an ML Engineer Cover Letter:

Paragraph 1: The Hook and personal touch
Growing up in Argentina, questions about economics are part of everyday life long before you become an Economics student. While many developing countries suffer the consequences of natural disasters or geopolitical conflicts, most - generations of Argentines have spent their entire lives avoiding the consequences of the crisis caused by macroeconomic imbalances in our country. Possibly due to this history, it is practically impossible to spend a day of your life without listening to a friend or family member make predictions about what the exchange rate between the peso and the dollar should be, or their opinion about what should be done by the Central Bank to lower inflation.


Paragraph 2: Motivation, background and growth story
Curiosity to find an answer to these daily questions was what motivated me to start my Degree in Economics at the University of Buenos Aires. I did my entire university career while working at the [BANK], experience that was exhausting and challenging in similar proportions. During my eight years working in a financial institution, I have seen first-hand how new technologies and Big Data tools have been transforming the way in which corporate decisions are made. That aroused my curiosity in the different Machine Learning techniques and for that reason I moved to Madrid to perform my Master in Big Data. After that, I was approached by a recruiter that gave me the opportunity to unleash my skills in the gaming industry in London.

Paragraph 3: Showcase achievements, impact and stakeholder management
[GAMING COMPANY] gave me an incredible opportunity. For the first time in my career, I was able to connect my childhood memories as a gamer with my professional skills. The capable leadership at [GAMING COMPANY] quickly identified my project management and analytical skills and they gave me huge responsibilities. I worked closely with the Chief Strategy Officer and the Head of External Developer Relations to identify potential publishing and M&A opportunities. During my watch we closed two strategic deals that are now contributing with more than 10% of the portfolio revenue. After that incredible experience, I was invited to join a start-smaller SaaS mobile data company called [SAAS COMPANY]. It was a hard decision but the challenge of joining a start-up and helping they grow and expand globally was an opportunity that I could not decline.

Paragraph 4: Motivation to join the company aligned with personal values
After [SAAS COMPANY] I had the opportunity to apply my skills in the Fintech industry. Coming from Argentina, where the population suffer the consequences of the absence of good credit, I was extremely excited about [BNLP FINTECH]’s mission of democratizing free-credit in the UK and the U.S.



6. Resume evaluation — the most important missing feature
I would introduce two separate scores.
	Candidate fit score	Resume fit score


  The current matching prompt in [prompts.py (line 137)](jobdesk/jobdesk/ai/prompts.py#L137) contains instructions such as:
Most candidates land between 40 and 65.

And:
80-100: strong fit, very likely to get an interview.

I would remove both statements.


**rubric, should we optimize it ats-oriented or the rules here?**
Dimension	Weight	Evaluation
Required qualifications	30	Coverage and strength of evidence
Preferred qualifications	10	Additional relevant qualifications
Technical depth	15	Implementation details and engineering decisions
Achievements and impact	15	Concrete outcomes and contributions
Relevance	10	Effective use of limited space
Clarity and readability	10	Concise, understandable writing
Keyword alignment	5	Accurate job-specific terminology
Formatting	5	Layout, length and text extraction
Total	100	


6.2 Evaluate evidence quality
Finding a keyword is insufficient.

Consider a requirement for PostgreSQL experience.
Resume evidence	Assessment
PostgreSQL is absent	Missing
PostgreSQL appears in Skills	Mentioned
Built an application using PostgreSQL	Demonstrated
Optimized PostgreSQL queries using execution plans and indexes	Strong
Demonstrates optimization with verified benchmark results	Strong with measurable impact


The current keyword report would mark the last four examples as found. A meaningful evaluator should distinguish them.

I would use an evidence scale.
0 — No evidence
1 — Mentioned
2 — Applied in a relevant context
3 — Demonstrated with specific technical details
4 — Strong evidence with outcome or meaningful complexity
The AI should classify the evidence and explain its reasoning. Python should calculate the weighted score from those classifications.

This makes the calculation more consistent and transparent.
6.3 Evaluate the actual exported resume
Currently, [documents.py (line 163)](jobdesk/jobdesk/services/documents.py#L163) constructs text from the generated resume content for keyword checking.

That representation excludes fixed template content such as education, and it may not reflect manual Word edits.

I would evaluate the exported document itself.
Final Resume.pdf
       │
       ├── Extract text
       ├── Check reading order
       ├── Check page count
       ├── Check section completeness
       ├── Check requirement coverage
       └── Evaluate content quality
Your project already includes pypdf, so basic PDF text extraction can be implemented using the existing dependency.

I would describe the result as a resume compatibility assessment. An employer's actual ATS ranking remains unknown.
6.4 Use an independent reviewer
The reviewer should initially receive only:
- Job description.
- Structured requirements.
- Final resume.
- Evaluation rubric.
It should not receive your full library, previous match score, or the generator's explanation.

Otherwise, the reviewer might give you credit for experience that a recruiter cannot see on your resume.
Suggested evaluation prompt
You are an independent technical resume reviewer.

Evaluate the candidate using only the resume and job description
provided below.

Do not assume the candidate has experience that is absent from
the resume.

For each job requirement:

1. Identify the exact supporting resume text.
2. Classify the strength of evidence from 0 to 4.
3. Explain what is demonstrated.
4. Explain what remains unclear or missing.
5. Suggest a specific improvement where appropriate.

Distinguish between mentioning a technology and demonstrating
its practical use.

Evaluate:
- Required qualification coverage
- Preferred qualification coverage
- Technical depth
- Achievements and impact
- Relevance
- Clarity
- Keyword alignment

Identify the three most important weaknesses.

Do not estimate interview probability.
Do not assume a particular score distribution.
Do not invent qualifications or suggest unsupported claims.

Return structured results with supporting quotations.
After that, a separate comparison against the library can discover missing opportunities and unsupported claims.



6.5 Show actionable feedback
I would design the evaluation page like this.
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
│ Keyword alignment          ██████████   5/5      │
│ Formatting                 ██████████   5/5      │
╰──────────────────────────────────────────────────╯
Below that, show a requirement-by-requirement comparison.
Requirement	Library	Resume	Suggested action
Python	✅ Strong	✅ Strong	Keep
REST API	✅ Strong	🟡 Mentioned	Add implementation details
PostgreSQL	✅ Strong	❌ Missing	Include database project
AWS	🟡 Partial	🟡 Partial	Clarify deployment experience
Kubernetes	❌ Missing	❌ Missing	Do not add
Enrollment	✅ Confirmed	✅ Present	Keep


This is where your personal library becomes especially valuable.

The system can distinguish between three completely different problems.
- Missing qualification — You don't have the experience.
- Missing presentation — You have the experience but the resume omits it.
- Weak presentation — You included the experience but didn't demonstrate it effectively.
Only the latter two can be solved through rewriting.
7. Add an automatic improvement loop
Once evaluation exists, Jobdesk can improve a resume based on specific feedback.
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
I would allow at most one or two automatic revision rounds initially.

Unlimited revisions can encourage keyword stuffing, unnecessary rewriting, and optimization for the evaluator's preferences.

Each version should be preserved.
Version	Score	Changes
Original	58	Base resume
V1	72	Tailored project selection
V2	81	Improved technical evidence
Final	81	Manually approved


You should be able to compare versions, restore an earlier version, and accept or reject individual suggested changes.

Any revision that introduces unsupported claims should be flagged regardless of score.