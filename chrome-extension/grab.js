/*
 * Reads the job posting from the current page. popup.js injects this function
 * into the job's tab, so it must not use anything defined outside it.
 * Returns {text, from}; `from` says where the text came from.
 */
function grabPosting() {
  const clean = (t) =>
    String(t || "")
      .replace(/\u00a0/g, " ")
      .replace(/[ \t]+\n/g, "\n")
      .replace(/\n[ \t]+/g, "\n")
      .replace(/[ \t]{2,}/g, " ")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  const textOf = (el) => (el ? clean(el.innerText || el.textContent) : "");
  const first = (selectors, min) => {
    for (const css of selectors) {
      let el = null;
      try {
        el = document.querySelector(css);
      } catch (e) {
        continue;
      }
      const text = textOf(el);
      if (text.length >= min) return text;
    }
    return "";
  };

  // 1. Text the user selected wins.
  const selection = clean(window.getSelection ? window.getSelection().toString() : "");
  if (selection.length >= 200) return { text: selection, from: "selection" };

  // 2. LinkedIn (signed in): the job's header card plus its description.
  if (/(^|\.)linkedin\.com$/.test(location.hostname)) {
    const head = first(
      [
        ".job-details-jobs-unified-top-card__container--two-pane",
        ".job-details-jobs-unified-top-card__primary-description-container",
        ".jobs-unified-top-card",
        ".top-card-layout__entity-info",
      ],
      20
    );
    const body = first(
      ["#job-details", ".jobs-description__content", ".jobs-box__html-content", ".description__text", ".show-more-less-html__markup"],
      200
    );
    if (body) return { text: clean([head, body].filter(Boolean).join("\n\n")), from: "linkedin" };
  }

  // 3. Structured job data (schema.org JobPosting), which most career sites include.
  const postings = [];
  const collect = (node) => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) return node.forEach(collect);
    if ([].concat(node["@type"] || []).includes("JobPosting")) postings.push(node);
    if (node["@graph"]) collect(node["@graph"]);
  };
  document.querySelectorAll('script[type="application/ld+json"]').forEach((s) => {
    try {
      collect(JSON.parse(s.textContent));
    } catch (e) {
      /* ignore broken data */
    }
  });
  const job = postings[0];
  if (job && job.description) {
    let source = String(job.description);
    // Some sites escape their HTML (&lt;p&gt;). Reading that once would show the tags as text.
    if (!/<[a-z]/i.test(source) && /&lt;(p|div|br|ul|ol|li|h[1-6]|span|b|strong)\b/i.test(source)) {
      source = new DOMParser().parseFromString(source, "text/html").body.textContent;
    }
    const html = source
      .replace(/<\s*br\s*\/?>/gi, "\n")
      .replace(/<\s*li[^>]*>/gi, "\n\u2022 ")
      .replace(/<\/\s*(p|div|h[1-6]|ul|ol|tr)\s*>/gi, "\n");
    // DOMParser never runs scripts, so the site's HTML is only read as text.
    const doc = new DOMParser().parseFromString(html, "text/html");
    doc.querySelectorAll("script, style, template").forEach((el) => el.remove());
    const description = clean(doc.body ? doc.body.textContent : "");
    const org = job.hiringOrganization && (job.hiringOrganization.name || job.hiringOrganization);
    const place = [].concat(job.jobLocation || [])
      .map((l) => {
        const a = (l && l.address) || {};
        const country = a.addressCountry && (a.addressCountry.name || a.addressCountry);
        return [a.addressLocality, a.addressRegion, country].filter((x) => typeof x === "string" && x).join(", ");
      })
      .filter(Boolean)
      .join("; ");
    const lines = [];
    if (job.title) lines.push(`Job title: ${job.title}`);
    if (typeof org === "string" && org) lines.push(`Company: ${org}`);
    if (place) lines.push(`Location: ${place}`);
    if (job.jobLocationType === "TELECOMMUTE") lines.push("Remote");
    if (job.employmentType) lines.push(`Employment type: ${[].concat(job.employmentType).join(", ")}`);
    if (job.datePosted) lines.push(`Date posted (from the site's job data): ${String(job.datePosted).slice(0, 10)}`);
    if (job.validThrough) lines.push(`Listing expires (from the site's job data): ${String(job.validThrough).slice(0, 10)}`);
    if (description.length >= 100) return { text: clean(lines.join("\n") + "\n\n" + description), from: "job data" };
  }

  // 4. Common job-description containers, then the page's main content.
  const titleLine = document.title ? `Page title: ${clean(document.title)}\n\n` : "";
  const body = first(
    [
      '[data-automation-id="jobPostingDescription"]', // Workday
      "#jobDescriptionText", // Indeed
      ".job__description", // Greenhouse
      ".posting-page", // Lever
      '[class*="job-description" i]',
      '[id*="job-description" i]',
      '[class*="jobdescription" i]',
      '[class*="job_description" i]',
      "main",
      "article",
      '[role="main"]',
    ],
    300
  );
  if (body) return { text: titleLine + body, from: "page" };
  return { text: titleLine + textOf(document.body), from: "whole page" };
}
