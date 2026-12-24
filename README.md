# Accessibility auditor

Check the HTML of your site against WCAG 2.2 rules, see who is affected and get tested fixes.

![An audit with its failures, and a tested fix for low contrast](docs/images/main.png)

## What it does

For people who build or look after websites and want to find common accessibility problems in the HTML and CSS.

- **Upload** HTML and CSS files, or one zip of the site's folder.
- **26 checks** based on WCAG 2.2: alt text, labels, names of buttons and links, headings, contrast, keyboard use, language, zoom, captions and more.
- **Failures and "to review" are kept apart.** Some checks need a person to decide, such as whether "click here" is clear from its sentence.
- **Who is affected** and why, for each problem.
- **Fixes** for problems with a mechanical solution. Each was tested by checking the changed page again. Take the changed pages or a patch file.
- **Not a problem:** dismiss a finding with a reason. The decision counts for later audits of the same site.
- **Changes** since the last audit: new, fixed and unchanged.
- **Report** as Markdown.
- **An explanation by AI** for a single finding, if you ask for it.

It is not a certificate. Automated checks find only some problems, and the page says so next to every result.

![The fixes of an audit as a patch](docs/images/fixes.png)

## How it works

```
files or zip ──► unpack, with limits ──► each page in a process of its own ──► findings ──► compare with the last audit
                                           parse HTML, apply CSS, 26 checks         │
                                           try each fix and check again             └──► decisions, patch, report
```

1. Files are unpacked in memory. Unsafe paths, links, encrypted and very large files are refused with a reason.
2. Every page is checked in a child process with limits for time and memory, so one hostile page cannot stop the others.
3. Contrast is worked out from inline styles, style elements and uploaded stylesheets. If a colour or background cannot be decided, nothing is reported.
4. A fix is offered only if the changed page has fewer findings of that rule and no more of any other.
5. A finding is recognised in the next audit by its rule, its page and what the element is, not by its line.

## Where AI is used, and how it is checked

**No AI is used for the audit.** The checks, fixes, comparison and report are ordinary code.

**"Explain with AI"** sends one finding to Claude, which explains it and may propose a corrected opening tag. Code refuses the tag if it changes the element, a link, a name or an event handler, or drops an attribute. It also refuses every tag for images, because the AI has not seen them. What is left is tested like the other fixes. Refusals are shown with the reason. Proposals of the AI are never added to the patch file.

Without AI, the button says that it is not switched on, and everything else works.

## How good it is

`uv run pytest tests/unit/test_a11y_site_auditor.py` compares the rules with 80 short pieces of HTML in `tests/unit/a11y_cases.json`. All 80 give exactly the expected findings.

These pieces are synthetic. The author of the rules wrote and labelled them, so this shows that the rules do what was intended. It does not show how many problems of a real site are found, or how often a finding is wrong there.

The explanations of the live AI model have not been tried.

## Try it with the API

`$KEY` is an API key from the account page, and `$API` is `http://127.0.0.1:8000/api/v1/a11y-site-auditor`.

```sh
curl "$API/audits" -H "Authorization: Bearer $KEY" -F site="Rowan Lane Pool" -F lang=en -F files=@pool.zip
```
```json
{"id": "01a2a696-…", "site": "Rowan Lane Pool", "status": "checking", "page_count": 0, …}
```

```sh
curl "$API/audits/$AUDIT/findings?rule=form-label&limit=1" -H "Authorization: Bearer $KEY"
```
```json
[{"rule": "form-label", "page": "contact.html", "line": 7, "snippet": "<input id=\"name\" name=\"fullname\">",
  "message": "The input field has no label.", "review": false,
  "patch": {"old": "<label>", "new": "<label for=\"name\">",
            "check": "Check that the text in front belongs to this field."}, …}]
```

```sh
curl "$API/audits/$AUDIT/fixes.patch" -H "Authorization: Bearer $KEY" | patch -p1    # in the folder of the site
```
```
patching file classes.html
patching file contact.html
patching file index.html
```

## Limits

- **Sizes.** An upload has up to 5 MB, and unpacked up to 300 pages, 1 MB for each file and 20 MB together. The plan keeps 25, 250 or 1,000 MB of pages in all audits together. An audit keeps up to 1,000 findings for a page and 5,000 in all. If a limit cuts findings off, the audit says so, and the comparison can then show the missing ones as fixed.
- **Only files.** Nothing is fetched from an address and no script runs. Content that a script creates is not checked, and neither are templates such as PHP or Vue files.
- **UTF-8 only.** Other encodings are reported and not checked.
- **CSS.** Rules inside `@media`, `@supports` and `@layer` are ignored. Stylesheets loaded with `@import` are not read, and the audit names them. Overlapping elements, and text in form fields, are not judged for contrast. A site whose colours come from `@media` rules can therefore get wrong contrast failures.
- **HTML is read as written**, not repaired like in a browser. If the closing tag of a paragraph is missing, the next one can inherit its colour here.
- **Language.** The checks for vague links and placeholder alt texts know English words only.
- **Elements that look the same** and have no id, name or address are told apart by their order. If the first of two is removed, a decision about it moves to the second.
- **Fixes were tested one by one**, not together. If two change the same tag, the first is used; audit again to get the other. A patch can fail for files that begin with a byte order mark; take the changed pages instead.

## Data and privacy

- **Stored:** the HTML and CSS of each audit, the findings, and decisions with their reason and the email address of the person. They stay until somebody deletes the audit. The uploaded zip is removed once it is unpacked.
- **Who sees it:** every member of the organization, and programs with its API keys.
- **Sent to Anthropic:** only with "Explain with AI": the finding, its tag, and the source around it, up to 750 characters before and 1,500 after.
- **Deletion:** deleting an audit removes its pages, findings and explanations. The last audit of a site also takes the decisions. Backups keep deleted data for up to 14 days.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/a11y_site_auditor/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
