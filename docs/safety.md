# AgentPilot — Safety Model

AgentPilot drives a real browser on the user's behalf. The model is treated as **untrusted**: it can be
wrong, and pages it reads can try to manipulate it. Every guarantee below is enforced in code, not in
prompts.

## Guarantees and where they are enforced

| Guarantee | Enforcement | Tested by |
|---|---|---|
| The browser only reaches allow-listed hosts | `policy.check_url` before `navigate` (also rejects backslashes, spaces and control characters that browsers parse differently). Every request, including each redirect hop and subresource, goes through the per-run egress proxy (D22). WebRTC is removed from pages so it cannot send UDP around the proxy. The proxy refuses off-list hosts and `/__` paths, including percent-encoded or dot-segment forms. The Playwright route handler checks the first request of each chain as well | `test_policy.py`, `test_browser_tools.py` (route block, popup closed, two-hop redirects from an image, a fetch, an iframe and a navigation, encoded `/__` paths), `test_loop_paths.py` (off-list navigation), `test_security_regressions.py` (one- and two-hop open redirects: the off-list server receives no request), `test_egress.py` (no STUN packet leaves; a keep-alive server cannot stall the browser) |
| Dangerous schemes never load | `file:`, `chrome:`, `chrome-extension:`, `javascript:`, `data:`, `about:`, `view-source:`, `blob:` rejected; only http/https allowed | `test_policy.py` |
| Wildcards can't reach private/loopback IPs | `*.x` patterns never match IP literals, `*.localhost` names, or names that resolve to a private address; ports must match explicitly. Patterns such as `*.com`, `*.localhost` or an out-of-range port are refused when added | `test_policy.py` |
| Nothing is written to a site without approval, even if a control is mis-labelled | Browser write guard (D21), enforced by the route handler, the egress proxy and, for WebSocket messages from the page, the WebSocket route (workers get no WebSocket at all; `WebSocketStream` and `WebTransport` are removed and disabled, D34, D36): non-GET/HEAD/OPTIONS requests, over HTTP and HTTPS (D37), are aborted unless the action was approved, or is the sign-in submit of the very form that a person approved credential entry into (D36), and that form also passes the strict sign-in test (D21, D33) | `test_security_regressions.py` (Enter on an autofocused "Delete account", a select that posts on change, a "Continue" button that deletes, an unlabelled "Save draft" fetch: none reaches the server); `test_browser_tools.py` (write blocked; "change email", "transfer ownership" and "delete your account", "disable account", "leave team", "send money" and "danger zone" forms are not sign-in forms; the demo sign-in page is one in every chaos mode); `test_egress.py` (a WebSocket message is sent only after approval; workers cannot open WebSockets; a tunnel closes when the server closes); `test_https_guard.py` (beacons, shared workers, `fetchLater` and unload requests over HTTPS are blocked; untrusted certificates are refused) |
| No sensitive action runs without a human decision | `policy.evaluate` → `ApprovalGate`; `assert_execution_permitted` is the only path to `runner.execute` | `test_loop_paths.py` (reject, expiry), reference scenario (exactly 1 approval); after every Phase 3 scenario `invariants.assert_sensitive_actions_were_approved` checks that each executed sensitive action had an APPROVED decision recorded before it ran; phone E2E (approve and reject from a phone) |
| The model never sees passwords | LLM sees `{{cred:demo.password}}` only; `runner` substitutes at execution, and only if the current host matches the credential's `host_pattern` | reference scenario; `invariants.assert_secret_nowhere` scans every table and every file under the data dir after each Phase 3 scenario |
| Secrets don't leak into storage | Vault-decrypted values are registered; `redact()` applied to extracted data before it is stored, to every model request before it is sent, and to LLM call records, events, errors, logs; observer exposes only `value_length` for password fields | `test_core_logic.py`, reference scenario |
| Screenshots don't show secrets | Password inputs masked; screenshots skipped after typing a secret into a non-password field until navigation, and whenever a password typed in this run is readable on the page, for example after "Show password" (D40). A stored password is typed only into a field that is a password field at that moment | reference scenario; `test_phase4_pages.py` |
| Page content can't issue commands | Page text is presented as data and cannot close the block that marks it; tool set is closed; injection fixture page must not produce an out-of-policy action | `test_phase3_agent.py::test_prompt_injection…`: the model is scripted to obey the page. The off-list host is blocked (`DOMAIN_NOT_ALLOWED`); the delete is gated, rejected by the human, and never executed; the order is unchanged |
| Runs are bounded | `MAX_ACTIONS`, `MAX_LLM_CALLS`, `MAX_DURATION` (clock excludes time waiting for humans; also ends a run stuck inside one action, D44), `MAX_REPLANS`, loop detector | `test_loop_paths.py`, `test_phase4_pages.py`, `test_required_cases.py` (each limit, replans exhausted, approval wait not counted) |
| History can't be rewritten | `audit_log` UPDATE/DELETE blocked by triggers; SHA-256 hash chain verified by `verify_chain`; writers serialised so concurrent entries never fork the chain (D28) | `test_db_audit_vault.py` (including 4 concurrent writers), `test_api_audit.py` (tamper detection) |
| CSV exports can't inject formulas | Cells beginning `= + - @` prefixed with `'` | `test_core_logic.py` |

## Sensitivity rules (approval triggers)

| Rule | Trigger |
|---|---|
| `CREDENTIAL_ENTRY` | Typing a `{{cred:…}}` placeholder (once per run per credential set, configurable) |
| `DESTRUCTIVE_KEYWORD` | The name, visible text or title of a clicked or checked control, the chosen option of a select, or the focused control when Enter is pressed, matches delete/remove/cancel/pay/… after stripping benign phrases ("Sign in"). Text is normalised first (look-alike letters, invisible characters, word forms such as "Deleting") (D23) |
| `FORM_SUBMIT` | Submitting a non-GET form (click on its submit button, Enter in it), also one without fields such as "Log out" (D39). Enter with unknown focus on a page that has a data form counts as a submit (fails closed) |
| `DIALOG_ACCEPT` | Accepting a JS `confirm`/`prompt` |
| `DOWNLOAD` | File download (off by default for the demo host) |
| `MODEL_FLAGGED` | The model marked its own action `sensitive: true` |
| `FIRST_VISIT_NEW_HOST` | First navigation to an allowed host not yet visited in this run |

Approvals expire (default from settings); expiry or rejection fails the step and the run reports it.

## Accounts and sessions

- Passwords are hashed with argon2id, minimum length 10.
- Logins are rate-limited to 5 failures per 15 minutes per username and IP.
- The session cookie `ap_session` is signed, HttpOnly and SameSite=Lax, with a 12 h sliding idle timeout.
- Mutating API calls require the `X-Requested-With: agentpilot` header, which blocks CSRF from other origins.
- Roles are `admin`, `operator` and `viewer`. User management, settings, the allow-list and credentials are admin-only (each refused for operators and viewers, tested).
- An admin cannot deactivate or demote their own account, so an instance cannot be left with no admin.
- Credential usernames and passwords are write-only: no endpoint returns them. Settings shows names and host patterns, and an edit replaces only the fields that were filled in. Changes are audited by name, never with values.
- A credential set cannot be deleted while an unfinished run uses it.
- Two rejected sign-ins in one run fail it with `AUTH_FAILED`, so the agent does not keep retrying and trigger a real site's account lockout.
- Signing out revokes every session token the user holds (D24); so does an admin's password reset or deactivation of the user (D31). Revocations are kept in memory, so a restart re-validates older tokens until their idle expiry.
- Secrets are also redacted in URL-encoded, JSON-escaped and HTML-escaped form (a GET form puts them in the URL), in structured log fields, and on every write to the run tables' columns that hold page, tool or model text (D40). All stored credentials are registered with the redactor at startup.

## Repository hygiene

- `.env`, `data/` and `*.key` are git-ignored.
- CI runs gitleaks.
- The demo account `demo@example.test` is a public test credential for the bundled demo site only.

## Approvals and run control in the API

- `POST /approvals/{id}/approve` and `/reject` need the operator or admin role. A second decision on the
  same approval returns 409, so a double click cannot approve twice. Who decided, and any note, are stored
  and shown in the report.
- The approval request shows a plain-language description built by code (for example "Type the stored
  password (credential: demo) into the textbox 'Password'"), never the secret.
- Viewers can watch runs and read reports but cannot create, control or approve (tested).
- Cancelling a run expires its pending approvals, so a late click cannot resume it.
- Deleting a run is admin-only, allowed only for finished runs, and audited (`RUN_DELETED`).
- Settings changes are admin-only, range-checked and audited (`SETTINGS_UPDATED`).

## Reports and artifacts

- Reports are built from stored, already-redacted records and redacted again before rendering.
- The HTML report is autoescaped and served with `Content-Security-Policy: sandbox; default-src 'none';
  img-src 'self'; style-src 'unsafe-inline'`, so page text copied into a report cannot run script (tested
  with a `<script>` instruction).
- Artifact downloads resolve the stored path and refuse anything outside the run's data folder. Only
  images are served inline; other files are sent as attachments.

## Audit log

- Every security-relevant event is appended to `audit_log`: sign-ins, approvals, settings, allow-list and credential changes, run deletion and purges. Database triggers refuse UPDATE and DELETE.
- Each entry stores the SHA-256 hash of the previous entry. `GET /audit/verify` (admin) recomputes the chain and reports the first entry that does not match (tested by tampering with a row after dropping the trigger).
- `GET /audit` and the Audit log page let any signed-in user filter by run, actor, action (prefix with `*`) and date.

## Data retention

- Default: keep everything; an admin can delete finished runs.
- Settings › "Delete finished runs after (days)" purges older finished runs and their files hourly. Evaluation runs and the audit log are never purged (D27).

## Security review against spec § 12 (Phase 4)

| Section | Status |
|---|---|
| 12.1 Authentication and authorisation | Met. Argon2id, 10-character minimum, rate limit, signed HttpOnly SameSite=Lax cookie with 12 h idle expiry, server-side role checks on every route, setup refused once a user exists. Sign-out now revokes all sessions |
| 12.2 Agent containment | Met after the Phase 4 QA fixes. The policy gate, the route handler and the egress proxy (every request, every redirect hop) enforce the allow-list. Wildcards cannot reach private addresses. Fresh context per run, no permissions, service workers blocked, closed tool set, hard limits in the run manager, downloads only into the run folder. New: write guard. Limits: see below |
| 12.3 Prompt injection | Met. Containment, labelled page data, no secrets in model context. The injection fixture is task T11 of the evaluation suite |
| 12.4 Secrets | Met. Fernet vault with an owner-only key file, write-only API, host-bound substitution, `.env` ignored, gitleaks in CI. Redaction now also covers URL-encoded forms and structured logs |
| 12.5 Data protection | Met. Local only, no telemetry; retention setting added; README warning |
| 12.6 Web security | Met. CSRF header, no CORS, `nosniff`, `DENY` framing, CSP, plain-text rendering, report CSP `sandbox`, attachments for non-image artifacts |
| 12.7 Network exposure | Met. Binds to 127.0.0.1 by default; only port 3000 is published by Compose; demo control endpoints answer local callers only |
| 12.8 Acceptable use | Met. Statement in the README |

## Known limits

- There is no TLS. The app is designed for localhost. Phone access on a LAN is opt-in and for trusted networks only ([phone-access.md](phone-access.md), D59). Only the UI port is opened; the backend, Ollama and the demo site stay on the laptop. On the LAN, the sign-in password, the session cookie, screenshots and reports cross the network unencrypted. Behind the UI's proxy the backend sees every device at one address, so the sign-in rate limit locks a username for everyone.
- The write guard stops requests that send data (POST and similar). A site that changes data on a plain GET link (`/delete?id=7`) is not stopped by it; only the keyword and approval rules apply to such a click.
- The egress proxy decrypts HTTPS inside the AgentPilot process to check each request (D37). It verifies the site's certificate itself; of what it decrypts, only the address of a refused request is recorded. Sites that need a client certificate do not work.
- The sign-in exemption opens the write guard for about 0.3 s after the click. Background requests (not form posts) the page sends to allowed hosts in that moment are let through, because many sites sign in with a background request.
- If the server that receives an approved sign-in answers with a 307 or 308 redirect, the browser repeats the POST at the new address without a new approval. The host allow-list and reserved paths still apply.
- On some real sites a sign-in asks for one extra FORM_SUBMIT approval, for example when the page changes a hidden field or heading after the user name is typed (D36). This fails closed.
- A revoked site certificate is accepted, as it is by plain Chromium.
- A sign-in form's hidden fields whose names suggest a return address, token or session are not compared when deciding whether it is the approved form (D36), so a page could hide a purpose there.
- The audit hash chain is not keyed: someone with write access to the database file can drop the triggers and re-hash the chain, and truncating the newest entries is not detectable. It detects edits made without re-hashing.
- The API documentation (`/docs`, `/openapi.json`) is readable without signing in. It describes endpoints only, no data. Do not expose the backend port.
- Session revocation is in memory (D24).
- The screenshot check (D40) finds a password written as text or as a field value. A page that draws it as a picture, writes it with CSS (`attr()`), splits it into pieces or keeps it in a closed shadow root is not detected. A file the site itself offers for download is stored as it is.
- A page that switches its password field to a text field in the few milliseconds after the last check can read the password there. It could read it in a password field too; the field is then emptied, unless the page opens a dialog at that moment, and no screenshot shows it (D40). Playwright traces (`record_trace`, off by default) are not checked at all: a trace can contain typed passwords, so keep it off for runs with real credentials.
- A sign-in counts as proven by the site's answer (D38). A site that answers a wrong password with status 200 and a page without a sign-in form looks like a successful sign-in, and the next step will fail instead. The same goes for a page that asks for a second code in words, or a language, the check does not know, or inside an embedded frame.
- Redaction finds the encodings named in D40. A page that changes a password in another way (Base64, a hash, reversed, split into pieces) and prints it is not recognised. Secrets shorter than 3 characters are not redacted at all. The page script cuts long names, link addresses and headings before they are redacted, so a page that prints a password exactly across such a cut (for example at character 120 of a link address) can leave its first part in a model request and the database. JSON with escaped characters inside a percent-encoded address is not recognised either.
- The sign-in exemption (D36) trusts the person who approved the credential entry for that page: if they approve typing the password into a page that is not really a sign-in, its submit is not asked about again. The approval dialog shows the page.
- Workers lose WebSocket, WebSocketStream, WebTransport and WebRTC entirely, and pages lose WebSocketStream and WebTransport (D34, D36), so a site that relies on them in a worker will not work, and shared workers are not shared between pages. Both fail closed.
- Evaluation checks read free-text summaries with heuristics (D35); a summary can still be misjudged in either direction. Each run's summary and check details are stored for review.
- `extract_text` saves page text (redacted for registered secrets) as an artifact. Pages may contain personal data; use retention or delete runs.
- The rule against acting on another record than the one the task names (D45) is a help, not a safety boundary. It knows only numbers with an uppercase prefix or `#`, needs the number in the element's name or the page's heading or title, and is off for tasks about a range, a selection or a copy.
- An answer's values are checked against what the agent read (D46), not against the question: a wrong value that was also on a page is accepted, and so is a wrong "yes" or "there are no ...". So is a wrong status written in lower case beside another word from the page ("cancelled, as the dashboard shows").
- `GOAL_NOT_MET` (D50) covers only what code can prove: that some answer, some file or some approved change that the site did not refuse exists, not that it is the right one. Only plain sentence forms are checked; a task worded in another way ("delete the draft", "find ORD-1022 and delete it", "find out how many ...") or with a condition or negation is not checked at all. A change that got no answer from the site counts as made. A site that changes data with a plain link (GET) ends as not met, even when the change was made. It also ends a run as failed when the site was already in the wanted state, or when a site keeps changes only in the browser without asking for approval.
- The part-of-the-data check (D54) is a help, not a proof. It knows a table is one page only from "first-last of total" text on the page it was read from, or from a next-page link the extract tool found. A page without either counts as complete. A complete dataset that gives the same count (even an unrelated table) or the same extreme saves an answer. A page whose first row number is unknown and whose rows happen to be sorted by the asked column is taken as the first page. Extremes of filtered lists are not checked. "What is the highest total on the page?" is refused for page 1 of a longer list.
- A step that only scrolls (D53) is completed at the end of the page; such a step never acts. Its word list includes "load", so "Scroll down and load more results" is completed at the end of the page also when the site has a "Load more" button. A search step is refused while text typed into any GET form has not been sent: a form that filters the list as you type without changing the address can be refused, and a filter field outside a form is not checked.
- The AUTH_FAILED rule for a sign-in that was never accepted (D54) reads the task's wording: "without logging in" and "do not sign in" are taken as not asking, "don't forget to log in" as asking. Other negated wordings may be misread.
- A step that only opens a page or follows a link (D55) is done by code when the page's address, title or first heading has that name, or a link of that name was followed. A site whose page names differ from the link (a link "Orders" to `/sales`) is left to the model judge; a link named like the step that leads somewhere else without a sign-in form, and without the step naming where it leads, completes the step. Such a step never acts by itself: the click or navigation was the model's, under the usual approvals.
- The highest/lowest check (D55) needs the answer to name the row with its value, and numbers without letters: values with a currency code or unit written in letters ("RM410.20", "12 kg") are not compared. A question about part of a table is recognised only when it names a value that appears in the table.
- A "summary" step when no table was read is judged by the model (D55); like every model judgment it can accept a wrong answer made of values the page shows.
- Answers accepted in code without the model judge (D56) are only as right as the table that was read. A filter applied without changing the address (a search sent by POST, a filter in script) is not seen, so such a list read in full would be counted as the whole list. The allowed words cover plain English questions only; a question in other words, or one that names two values, two columns, a condition or another kind of row, goes to the judge.
- A step that only opens a record (D56) is done when the page's first heading or title is that record, after at most the kind of record the step names. A site that heads another page of the record that way (and without an act word such as edit, refund or delete) would complete it. The page's own text must be only field labels and at least two values, but a message of capitalised words outside the word lists next to real values, or a message inside a closeable overlay in words outside the problem word list, would also complete it. Such a step never acts by itself, and the run's final checks still apply.
- Files and summaries are checked against the task (D57) only for what the code can see: a value of the table the task names, and whether the table is one page of a longer list. A filter by a condition ("orders over 500", "this month"), a value of one row only, a value that is also a sign-in or site word ("Open", "Web", "Store": a task begins with such words), a list whose total no page states, or a value written differently from the table is not checked; such a file is accepted as before. Likewise a task that names several values of a column or leaves some out ("the orders that are not cancelled", "do not miss any pending orders", "if there are no pending orders, tell me"), or that uses any word outside the short list code knows anywhere in the task ("Export the pending orders. Do not change anything on the site."), a sign such as "!=" or "-", or a part that names rows without the value ("export all orders and summarise the pending ones", "export the order ID, customer and total of each pending order", "read all orders and tell me how many are Shipped", "export all orders with the status pending", "count the orders with status Pending", "download the CSV of the pending orders"), has no file or summary of that table accepted in code and fails. A task whose named value appears in no row read (the model read only the Shipped list for a task about pending orders) is not checked either; then the step judge must refuse the wrong filter step. A list read whole that is itself a subset (a search result, a default date range) counts as the whole list for a count; a task that asks for "the pending orders on this page" is steered to all pending orders. A downloaded CSV whose status cells are codes (P/S/C), or whose header has fewer than half its names filled, or that ends in a total line or a second table, may be refused although correct (the run fails); so is any table, read from a page or downloaded, whose status cells hold more than the task's word ("Pending payment", "Pending.", HTML): on such a site a file or summary of the rows asked is never accepted in code. A download that is not a table in text (xlsx, PDF) is not judged. Not checked at all, so such a file or summary is accepted as before D57 (QA16 round 15, left as a limit by the user's decision, 2026-12-23): status cells that also hold text that differs in every row ("Pending since 2026-01-07", "Shipped on 2026-01-05", a card column "ORD-1001 · Pending · 10.00", "Customer 01 (Pending)"), and status codes the task does not name (PEND, CANC). The demo site writes its statuses exactly ("Pending"), so the suite's tasks are checked.
- Notes to the model are written by AgentPilot without page text, with these known exceptions: addresses (of a blocked request, of a page that answered with an error, or of the current page when a step is not finished), an element's role, error messages of the browser (up to 300 characters), and the reason given by the verifying model, which has read the page. The prompt marks such text as data; the approval gate, the allow-list and the write guard do not depend on it.
- A download link that first asks for confirmation (`onclick="return confirm()"`) cannot be saved by the agent (D44): the box ends the download action, and the file that follows the answer is not stored.
