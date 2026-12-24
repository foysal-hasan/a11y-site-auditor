# API of Accessibility auditor

Create a key on the account page and send it as `Authorization: Bearer <key>`. Errors have a `code` and a `message` that can be shown to people. A running service describes every field at `/docs`.

| Status | Meaning |
|---|---|
| 202 | Accepted; the result follows in the background |
| 401, 403 | Not signed in, or not allowed |
| 402 | A limit of the plan is reached |
| 404 | Not found, also for things of other customers |
| 409 | Somebody else changed it first |
| 422 | The input cannot be used; the message says why |
| 429 | Too many requests; `Retry-After` says how long to wait |

## Accessibility auditor

| Route | What it does |
|---|---|
| `GET /api/v1/a11y-site-auditor/rules` | Every check, with its WCAG criterion, who it affects and how to fix it. |
| `POST /api/v1/a11y-site-auditor/audits` | HTML and CSS files, or one zip, up to 5 MB. Nothing is fetched from the web. Read the audit until its status is no longer `checking`. Audits with the same site name are compared. |
| `GET /api/v1/a11y-site-auditor/audits` | List Audits |
| `POST /api/v1/a11y-site-auditor/audits/example` | An invented bakery site with deliberate problems, to try the product with. |
| `GET /api/v1/a11y-site-auditor/audits/{audit_id}` | The status, the numbers for each rule and page, and what could not be checked. |
| `DELETE /api/v1/a11y-site-auditor/audits/{audit_id}` | The last audit of a site also takes the decisions about it. |
| `GET /api/v1/a11y-site-auditor/audits/{audit_id}/findings` | The most important come first. |
| `GET /api/v1/a11y-site-auditor/audits/{audit_id}/findings/{finding_id}` | Get Finding |
| `PUT /api/v1/a11y-site-auditor/audits/{audit_id}/findings/{finding_id}/dismissal` | Counts for every audit of the site. |
| `POST /api/v1/a11y-site-auditor/audits/{audit_id}/findings/{finding_id}/advice` | Sends the finding and the code around it to the AI. Read the finding until `ai_status` is no longer `working`. A code change is only returned if checking the changed page shows that it works. |
| `GET /api/v1/a11y-site-auditor/audits/{audit_id}/changes` | Null if there is no earlier audit of this site. |
| `GET /api/v1/a11y-site-auditor/audits/{audit_id}/report.md` | The open findings as a Markdown file. |
| `GET /api/v1/a11y-site-auditor/audits/{audit_id}/fixes.patch` | The tested fixes, for `patch -p1` or `git apply`. |
| `GET /api/v1/a11y-site-auditor/audits/{audit_id}/fixed-pages.zip` | The pages that have tested fixes, with the fixes applied. |

## Sign in

| Route | What it does |
|---|---|
| `POST /api/v1/auth/register` | Create an account and an organization. Always answers the same, also when the address is known. |
| `POST /api/v1/auth/verify` | Confirm an email address with the token from the message. |
| `POST /api/v1/auth/login` | Sign in and get the session cookie. |
| `POST /api/v1/auth/logout` | End this session. |
| `POST /api/v1/auth/request-reset` | Send a link for a new password, if the account exists. |
| `POST /api/v1/auth/reset` | Choose a new password with the token from the message. Ends every session. |
| `POST /api/v1/auth/accept-invitation` | Join an organization with the token from the invitation. |

## Account

| Route | What it does |
|---|---|
| `GET /api/v1/account/me` | Who is signed in, and for which organization. |
| `GET /api/v1/account/members` | The people in your organization. |
| `POST /api/v1/account/invitations` | Invite somebody by email. Needs the admin role. |
| `DELETE /api/v1/account/members/{user_id}` | Remove somebody from your organization. Needs the admin role. |
| `GET /api/v1/account/api-keys` | Your organization's API keys, without the keys themselves. |
| `POST /api/v1/account/api-keys` | Create a key for your own programs. It is shown only once. |
| `DELETE /api/v1/account/api-keys/{key_id}` | Make a key useless at once. |
| `GET /api/v1/account/ai-usage` | AI cost of your organization this month, and its limit. |
| `GET /api/v1/account/history` | The latest 100 changes to members, keys and plan. |
| `GET /api/v1/products` | The products of this service. |
