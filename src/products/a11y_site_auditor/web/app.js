import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/a11y-site-auditor" + path, ...rest);
const POLL_MS = 1200, PAGE = 50, PLACES = 20;
const PEOPLE = { blind: "Blind people", "low vision": "People with low vision", motor: "People who do not use a mouse", deaf: "Deaf and hard-of-hearing people", cognitive: "People with cognitive or learning disabilities" };
const EMPTY = "Nothing here. Automated checks miss many problems, so test with a keyboard and a screen reader too.";
let rules = null, audit = null, part = "problems", oldest = null;

const p = (textContent, className = "") => el("p", { textContent, className });
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const count = (n, one, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;
const upper = (text) => text[0].toUpperCase() + text.slice(1);
const file = (name) => `/api/v1/a11y-site-auditor/audits/${audit.id}/${name}`;

// Add an audit
$("new-form").onsubmit = (e) => {
  e.preventDefault();
  const form = e.target.elements;
  busy(e.submitter, "Uploading…", async () => {
    const body = new FormData();
    body.append("site", form.site.value);
    if (form.lang.value) body.append("lang", form.lang.value);
    for (const f of form.files.files) body.append("files", f, f.name);
    const saved = await api("/audits", "POST", body);
    e.target.reset(); location.hash = `#audit/${saved.id}/problems`;
  });
};
$("example").onclick = (e) => busy(e.target, "Loading…", async () => { location.hash = `#audit/${(await api("/audits/example", "POST")).id}/problems`; });
async function suggestSites() {
  const names = new Set((await api("/audits?limit=100")).map((a) => a.site));
  $("sites").replaceChildren(...[...names].map((value) => el("option", { value })));
}

// List
async function loadAudits(older = false) {
  const list = await api(`/audits?limit=${PAGE}` + (older && oldest ? `&before=${oldest}` : ""));
  oldest = list.at(-1)?.id ?? oldest;
  $("older").hidden = list.length < PAGE;
  if (!older) $("audit-list").replaceChildren();
  const cell = (textContent) => el("td", { textContent });
  $("audit-list").append(...list.map((a) => el("tr", {}, el("td", {}, el("a", { href: `#audit/${a.id}/problems`, textContent: a.site })),
    ...(a.status === "ready" ? [cell(a.page_count), cell(a.failures), cell(a.to_review)] : [el("td", { colSpan: 3, textContent: a.status === "checking" ? "Checking" : "Failed" })]),
    cell(`${new Date(a.created_at).toLocaleString()}, ${a.created_by}`))));
  if (!older && !list.length) $("audit-list").append(el("tr", {}, el("td", { colSpan: 5 }, "No audits yet. ", el("a", { href: "#new", textContent: "Check your first site." }))));
}
$("older").onclick = (e) => busy(e.target, "Loading…", () => loadAudits(true));

// One audit
async function openAudit(id, name) {
  const wanted = PARTS[name] ? name : "problems", current = () => location.hash.startsWith(`#audit/${id}`);
  if (audit?.id !== id || audit.status === "checking") {
    $("ready").hidden = true; $("site").textContent = "Audit"; $("verdict").textContent = ""; $("unchecked").replaceChildren();
    rules ??= await api("/rules");
    let found = await api(`/audits/${id}`);
    while (found.status === "checking" && current()) {
      $("site").textContent = found.site; $("verdict").textContent = "Checking the pages. This can take a few minutes for a large site.";
      await wait(POLL_MS); found = await api(`/audits/${id}`);
    }
    if (!current()) return;
    audit = found;
  }
  part = wanted;
  $("site").textContent = audit.site;
  $("unchecked").replaceChildren(...(audit.problems.length ? [el("details", { open: audit.problems.length < 6 }, el("summary", {}, el("span", { className: "name", textContent: `Not fully checked (${audit.problems.length})` })), el("ul", {}, ...audit.problems.map((textContent) => el("li", { textContent }))))] : []));
  drawVerdict();
  $("ready").hidden = audit.status !== "ready";
  if (audit.status !== "ready") return;
  $("notice").textContent = audit.notice; $("report").href = file("report.md");
  for (const a of $("parts").children) { a.href = `#audit/${audit.id}/${a.dataset.part}`; if (a.dataset.part === part) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); }
  document.title = `${$("parts").querySelector("[aria-current]").textContent}, ${audit.site} - Accessibility auditor`;
  const id2 = audit.id, nodes = await PARTS[part]();
  if (audit?.id === id2 && part === wanted) $("part").replaceChildren(...nodes);
}
function drawVerdict() {
  if (audit.status === "failed") { $("verdict").replaceChildren(el("strong", { className: "fail", textContent: "This upload could not be checked. " }), audit.error); return; }
  $("verdict").replaceChildren(el("strong", { className: audit.failures ? "fail" : "fine", textContent: count(audit.failures, "failure") }), ` and ${count(audit.to_review, "finding")} to review on ${count(audit.page_count, "page")}. Checked ${new Date(audit.created_at).toLocaleString()}.`);
}
$("delete").onclick = (e) => { if (confirm("Delete this audit? If it is the last one of the site, your decisions about the site go too.")) busy(e.target, "Deleting…", async () => { await api(`/audits/${location.hash.split("/")[1]}`, "DELETE"); location.hash = "#audits"; }); };

// Findings load when their group is opened.
function group(head, intro, query, showRule = false) {
  const body = el("div", { className: "body" }), box = el("details", {}, el("summary", {}, ...head), body);
  let last = null, loading = false;
  const more = action("Show more places", (e) => busy(e.target, "Loading…", async () => (await load())?.querySelector("button").focus()));
  async function load() {
    const list = await api(`/audits/${audit.id}/findings?${new URLSearchParams({ ...query, limit: PLACES, ...(last && { after: last }) })}`);
    last = list.at(-1)?.id ?? last;
    const nodes = list.map((f) => findingView(f, showRule));
    more.before(...nodes); more.hidden = list.length < PLACES;
    return nodes[0];
  }
  box.ontoggle = async () => {
    if (!box.open || loading) return;
    loading = true; body.replaceChildren(...intro, more);
    try { await load(); } catch (e) { loading = false; say(e.message, true); }
  };
  return box;
}
function ruleGroup(g, key) {
  const r = rules[g.name], n = g[key], query = { rule: g.name, ...(key === "dismissed" ? { dismissed: true } : { dismissed: false, review: key === "to_review" }) };
  const head = [el("span", { className: `severity ${r.severity}`, textContent: upper(r.severity) }), el("span", { className: "name", textContent: r.title }), el("span", { className: "meta", textContent: `${count(n, "place")}, ${r.level ? `WCAG ${r.wcag} ${r.level}` : r.wcag}` })];
  return group(head, [p(r.impact), el("p", {}, el("strong", { textContent: "Fix: " }), r.fix), p(`Affects: ${r.people.join(", ")}`)], query);
}
const place = (f) => f.page + (f.line ? `, line ${f.line}` : ", whole page");
const patchView = (x) => el("pre", {}, x.old && el("span", { className: "old", textContent: `Before: ${x.old}\n` }), el("span", { className: "new", textContent: `${x.old ? "After:  " : "Add: "}${x.new.trim()}` }));

function findingView(f, showRule) {
  const box = el("div", { className: "finding" }), path = `/audits/${audit.id}/findings/${f.id}`, who = `${place(f)}: ${f.message}`;
  const button = (text, work, waiting) => { const b = action(text, (e) => busy(e.target, waiting, work)); b.ariaLabel = `${text}: ${who}`; return b; };
  async function decide(reason) {
    f = await api(`${path}/dismissal`, "PUT", { reason });
    draw();
    const fresh = await api(`/audits/${audit.id}`);
    if (audit?.id === fresh.id) { audit = fresh; drawVerdict(); }
    box.querySelector(".row button").focus();
    return reason === null ? "Reopened." : "Saved. It counts for later audits of this site too.";
  }
  async function ask() {
    f = await api(`${path}/advice`, "POST");
    while (f.ai_status === "working" && box.isConnected) { await wait(POLL_MS); f = await api(path); }
    draw(); box.querySelector(".row button").focus();
    return f.ai_error ? "" : "The explanation is ready.";
  }
  function form() {
    const input = el("input", { maxLength: 500, required: true, autocomplete: "off" });
    const asked = el("form", { className: "stack", onsubmit: (e) => { e.preventDefault(); busy(e.submitter, "Saving…", () => decide(input.value)); } }, el("label", {}, "Why is this not a problem?", input), el("div", { className: "row" }, el("button", { textContent: "Save decision" }), action("Cancel", () => { draw(); box.querySelector(".row button").focus(); })));
    box.querySelector(".row").replaceWith(asked); input.focus();
  }
  function draw() {
    const open = f.dismissed === null, a = f.advice, no = action("Not a problem", form);
    no.ariaLabel = `Not a problem: ${who}`;
    box.replaceChildren(...[
      showRule && el("p", {}, el("strong", { textContent: rules[f.rule].title }), f.review && " (to review)"),
      el("p", {}, el("strong", { textContent: place(f) })), p(f.message), f.snippet && el("pre", { textContent: f.snippet }),
      !open && p(`Marked as not a problem by ${f.decided_by}: ${f.dismissed}`),
      f.patch && p("Suggested code. It was tested: the changed page has one problem less and no new one."), f.patch && patchView(f.patch), f.patch && p(`To confirm: ${f.patch.check}`),
      f.ai_error && p(`No AI explanation: ${f.ai_error}`, "note"),
      a && el("div", { className: "advice" }, el("p", {}, el("strong", { textContent: "AI explanation" })), p(a.explanation), a.patch && p("Suggested code, tested in the same way:"), a.patch && patchView(a.patch), ...a.refused.map((r) => p(`The AI's code change was refused: ${r}`)), a.to_check && p(`To confirm: ${a.to_check}`)),
      el("div", { className: "row" }, ...(open ? [button(a ? "Ask AI again" : "Explain with AI", ask, "Asking the AI…"), no] : [button("Reopen", () => decide(null), "Saving…")])),
    ].filter(Boolean));
  }
  draw();
  return box;
}

const PARTS = {
  problems() {
    const lists = [["Failures", "failures"], ["To review: a person must decide", "to_review"], ["Marked as not a problem", "dismissed"]];
    const nodes = lists.flatMap(([title, key]) => { const found = audit.rules.filter((g) => g[key]); return found.length ? [el("h2", { textContent: title }), ...found.map((g) => ruleGroup(g, key))] : []; });
    return [...(audit.failures + audit.to_review ? [p("“Explain with AI” sends a finding and the code around it to Anthropic.", "soft")] : [p(EMPTY)]), ...nodes];
  },
  people() {
    return [p("One problem can affect several groups, so it can appear more than once."), ...Object.entries(PEOPLE).flatMap(([key, title]) => {
      const found = ["failures", "to_review"].flatMap((k) => audit.rules.filter((g) => g[k] && rules[g.name].people.includes(key)).map((g) => [g, k]));
      return [el("h2", { textContent: `${title} (${found.reduce((n, [g, k]) => n + g[k], 0)})` }), ...(found.length ? found.map(([g, k]) => ruleGroup(g, k)) : [p("No problems found by these rules.")])];
    })];
  },
  pages() {
    const pages = [...audit.pages].sort((a, b) => b.failures - a.failures);
    return pages.map((g) => group([el("span", { className: `severity ${g.failures ? "critical" : "fine"}`, textContent: count(g.failures, "failure") }), el("span", { className: "name", textContent: g.name }), el("span", { className: "meta", textContent: `${g.to_review} to review` })], g.failures + g.to_review ? [] : [p(EMPTY)], { page: g.name, dismissed: false }, true));
  },
  async changes() {
    const c = await api(`/audits/${audit.id}/changes`);
    if (!c) return [p("There is no earlier audit of this site. Fix something, check the site again with the same name, and the differences show here.")];
    const list = (title, items, n, none) => [el("h2", { textContent: `${title} (${n.toLocaleString()})` }), ...(n ? [el("ul", {}, ...items.map((f) => el("li", {}, el("strong", { textContent: rules[f.rule].title }), `. ${place(f)}. ${f.message}`))), n > items.length && p(`The first ${items.length} are shown.`)].filter(Boolean) : [p(none)])];
    return [el("p", {}, "Compared with ", el("a", { href: `#audit/${c.old}/problems`, textContent: "the audit before this one" }), `. ${count(c.unchanged, "finding is", "findings are")} unchanged.`), ...list("New", c.added, c.added_count, "No new problems."), ...list("Fixed", c.fixed, c.fixed_count, "Nothing was fixed."), ...(c.not_checked_count ? list("Page not in this audit", c.not_checked, c.not_checked_count, "") : [])];
  },
  async fixes() {
    const response = await fetch(file("fixes.patch"));
    if (!response.ok) throw new Error("The fixes could not be loaded.");
    const diff = await response.text(), link = (name, textContent) => el("a", { className: "button", href: file(name), download: "", textContent });
    if (!diff) return [p("There are no mechanical fixes. The problems that are left need a person's decision.")];
    return [p("These fixes were tested one by one. Review them, then take the changed pages, or apply the patch in your site's folder with: patch -p1"), el("div", { className: "row" }, link("fixed-pages.zip", "Download fixed pages"), link("fixes.patch", "Download patch")), el("pre", { className: "long", textContent: diff.slice(0, 200_000), tabIndex: 0, role: "region", ariaLabel: "All fixes" }), diff.length > 200_000 && p("The rest is in the download.")].filter(Boolean);
  },
};

const VIEWS = { new: suggestSites, audits: () => loadAudits(), audit: openAudit };
async function route(event) {
  const [name, id, wanted] = location.hash.slice(1).split("/"), view = VIEWS[name] && (name !== "audit" || id) ? name : "new", same = view === "audit" && audit?.id === id;
  if (view !== "audit") audit = null;
  document.title = view === "audits" ? "Audits - Accessibility auditor" : "Accessibility auditor";
  for (const v of Object.keys(VIEWS)) $(`${v}-view`).hidden = v !== view;
  document.querySelectorAll("header nav a").forEach((a) => (a.hash === `#${view === "audit" ? "audits" : view}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  say("Loading…");
  try { await VIEWS[view](id, wanted); say(""); } catch (e) { say(e.message, true); }
  if (event && !same) $(`${view}-view`).querySelector("h1").focus();
}
addEventListener("hashchange", route);
showUser().then(() => route(), (e) => say(e.message, true));
