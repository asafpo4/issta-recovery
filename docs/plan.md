# Issta Trip Rescue: implementation plan

Written 02-12-2026. The design is `docs/spec.md` (approved 01-12-2026). This plan changes only the **order** of work, never the design or the closed decisions in `CLAUDE.md`. The lecturer asked (02-12-2026): everything runs locally first, and moves to AWS at a later stage.

## Milestones

| Milestone | Where | Window | Due |
|---|---|---|---|
| Step 0: Docker in WSL | Local | 02-12 | before PR 1 |
| M1: core slice | Local | 02-12 to 05-12 | 05-12 (lecturer check) |
| Bedrock check | Laptop | after M1, before M2 | 06-12 morning |
| M2: AI and more rules | Local | 06-12 to 08-12 | 08-12 |
| M3: move to AWS, finish rules | AWS | 09-12 to 12-12 | 12-12 (implementation) |
| Buffer: review prep | AWS | 13-12 to 14-12 | 15-12 (review) |

## How to read the hours

Each PR has two numbers: **build** = my time to write the code and tests, run them and fix CI; **you** = your time to read, understand, run and merge the PR so you can defend it. We work one step at a time, so the elapsed time is about build + you. **After PR 1 and PR 2 we compare these estimates with what really happened and recalibrate the rest.**

| Milestone | Build | You | Total |
|---|---|---|---|
| Step 0 + M1 | 8h | 13h | 21h |
| Bedrock check + M2 | 7.5h | 12.5h | 20h |
| M3 | 8.5h | 17.5h | 26h |

## Ground rules

- Every PR is a branch off `main` with its own tests. CI must be green before merge. No direct commits to `main`.
- From M3 (merge = deploy): **merge only during a work session**, while the t3.medium is on.
- If a PR changes the design, it updates `docs/spec.md` in the same PR.
- No AWS resource in M1 or M2. In M3, you create each one, one runbook block at a time, after you approve it.

## Built for the move: configuration only from `.env`

The same code runs on the laptop and on the t3.medium; only the `.env` file differs.

- Each service has `app/config.py` that reads every address, key and secret from environment variables (loaded from `.env`). No URL, key or secret in the code.
- Each service commits a `.env.example` with placeholder values. `.env` is in `.gitignore`.
- AWS credentials are **never** in `.env`: boto3 finds them by itself (your AWS profile on the laptop; the IAM role on the t3.medium).
- On the t3.medium, CD writes each `.env` from GitHub secrets (M3).

| Variable | Laptop | t3.medium |
|---|---|---|
| `DATABASE_URL` | local Postgres (compose) | Postgres in Docker on the machine |
| `TRIPS_URL`, `AGENT_URL`, `SUPPLIERS_URL` | `http://127.0.0.1:<port>` | same |
| `SQS_ENDPOINT_URL` | the local fake SQS | empty (real SQS) |
| `JOBS_QUEUE_NAME` | `asaf-issta-jobs` (the code looks up the URL from the name) | `asaf-issta-jobs` |
| `AWS_REGION` | `us-east-1` | `us-east-1` |
| `WEBHOOK_KEY` (webhook and Lambda), `DEMO_KEY` (added in M3, not before: the demo page is local only in PR 5) | any local value | from GitHub secrets |
| `LLM_MODE` | `fake` or `bedrock` (default `fake`: the model counts as unavailable, nothing reaches AWS) | `bedrock` |
| `BEDROCK_MODEL_ID`, `BEDROCK_REGION`, `LLM_TIMEOUT_SECONDS` | defaults `amazon.nova-pro-v1:0`, `us-east-1`, `15` | same |
| `BEDROCK_AWS_PROFILE` | your profile name (required for `bedrock` under local, read only in bedrock mode) | empty (the instance role) |
| `RAGFLOW_URL`, `RAGFLOW_API_KEY`, `RAGFLOW_DATASET_ID` | empty: fixed template | private address of RAGFlow |
| `EMAIL_MODE`, `SES_VERIFIED_TO` | `store` (no send) | `ses` + your verified address (sender and only recipient) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | your Langfuse project | same |

## The queue

**Recommendation**: a thin interface with **one** implementation, and the local endpoint chosen by `.env`.

- `queue.py` in trips-service has `send_job(job)`; `queue.py` in agent-service has `receive_jobs()` and `delete_job(job)`. They use boto3 SQS calls.
- The queue URL is looked up from `JOBS_QUEUE_NAME` on first use and cached in memory. Locally the code creates the queue if it is missing (`create_queue` is idempotent). A restart of trips-service rebuilds the cache, so a moto restart is handled after trips-service restarts too. On AWS the code only looks it up and never creates a queue.
- **Locally**, boto3 talks to **moto server**, a fake SQS in a Docker container in `docker-compose.yml`, through `SQS_ENDPOINT_URL`. The tests use moto too (`mock_aws`), as the spec says.
- **On AWS**, `SQS_ENDPOINT_URL` is empty, so boto3 talks to the real queue. No code change.
- Considered: a queue table in Postgres. Rejected: it is a second code path that would be thrown away in M3.

**The real SQS queues and the DLQ are created by hand in M3, PR 13** (`infra/README.md`, block 12; the code only looks them up on AWS). M1 and M2 use one local queue with no DLQ. The "3 failed tries → DLQ" behavior is built in M2 (PR 10) against moto's redrive policy, then checked on real SQS in M3.

**Risk of postponing the real SQS**: moto is close to SQS, not identical. What we cannot see until M3:
- the IAM permissions of the instance role on the queues
- the real visibility timeout and redrive to the DLQ after 3 receives
- long polling
- real duplicate deliveries (handled by the idempotency key: case + flight)

So PR 14 includes one manual test on real SQS: send a job that always fails, and see it land in the DLQ.

## Repo layout

| Path | What |
|---|---|
| `services/trips-service/` | FastAPI, Jinja2 pages (offer, demo), owns bookings and cases |
| `services/suppliers-sim/` | FastAPI, seat blocks, holds, hotels, the airline webhook sender |
| `services/agent-service/` | FastAPI, legal rules, candidates, allocation, saga |
| `lambdas/flight-watcher/` | Standard library only; runs locally as a script in M2. `make_replay.py` writes the demo's one-row feed file (not part of the Lambda) |
| `docker-compose.yml` | Local only: Postgres + moto server |
| `scripts/dev.sh` | Local: `start [--seed]` (Postgres, moto, sync, the 3 services on 127.0.0.1, health waits) and `stop [--db]`. The services create their schemas at startup; the seed is optional |
| `deploy/` | systemd units and `deploy.sh` (M3) |
| `infra/README.md` | Runbook: AWS resources only (M3) |
| `.github/workflows/` | `ci.yaml` (every PR, from M1), `deploy.yaml` (merge to `main`, from M3) |

Each service has `pyproject.toml` + `uv.lock`, `app/`, `tests/`, `.env.example`, and a `schema.sql` run at startup (`CREATE ... IF NOT EXISTS`, one Postgres schema per service, no migration tool).

---

## Step 0: Docker in WSL (02-12, before PR 1)

Today `docker` in the Ubuntu distro is only a Docker Desktop stub that says WSL integration is off. You enable it (Docker Desktop → Settings → Resources → WSL integration → Ubuntu). We verify in Ubuntu:

| Command | Expected |
|---|---|
| `docker compose version` | A version line, no stub message |
| `docker run --rm hello-world` | "Hello from Docker!" |

If it cannot be fixed on day 1: Postgres installed natively in Ubuntu, and moto server run with `uv` (see Risks).

---

## M1: core slice, local (02-12 to 05-12)

**Goal**: one cancellation goes end to end. The airline cancels, cases open, offers are held, the traveler chooses, and the case ends `DONE`.

**Demo at the end**: on the laptop, open the demo page, pick a seeded flight, press "Cancel flight". `suppliers-sim` sends the `CNL` webhook. The page lists the cases, each with its stored notification text and offer link. Open a link and choose an alternative or the refund. The case shows `DONE`, and `suppliers-sim` shows the confirmed seat and released holds.

**Runs with 2 commands**: `scripts/dev.sh start` (add `--seed` the first time and when the flights run out), and `scripts/dev.sh stop`.

**Seeding (M1, PR 2)**: a fixture of real Israir international flights (`services/trips-service/fixtures/flights.json`), downloaded from data.gov.il by a small script that merges each run into the file (read-only, from the laptop). The fixture is the **weekly table** of flights: key = flight number, direction, weekday, time of day. Seeding is a **command run at each start** (`scripts/dev.sh` on the laptop; in M3 a boot or deploy step, decided in PR 13). It reads **only the fixture**, never the feed, so the Lambda does not seed.

> **Assumption (plan only, not proven): weekly schedule.** Each flight repeats every week on the same weekday and time. The feed alone cannot prove it: in the live feed, 108 of 117 flights appear only once in its 4 days.

Seeding rules (the demo page, step 5.5, shows the days to departure of every flight, so the demo can cancel a flight 2 days away, or 10 and 15 days away, to show the 7-day and 14-day rules):

| # | Rule |
|---|---|
| a | Spread the travelers over the next 16 days (a parameter, so that flights 14 or more days ahead exist). For each booking pick an outbound date `d` (the first flight must depart more than about 6 hours from now), an outbound flight = a `D` row of the fixture whose weekday is the weekday of `d`, and a return flight = an `A` row from the same destination on date `d + n` nights (`n` from 4 to 11) whose weekday matches. If there is none, try another `n` or destination. A small share of travelers is already abroad (outbound in the last 3 days, return in the future) |
| b | Flights inside the feed window are confirmed by the feed; flights beyond it are projected from the weekly table. Both only create bookings and seat blocks. Detection does not change: the feed inside its window, the airline webhook beyond it. Missing never means cancelled |
| c | Idempotent per (flight, date): each pair is marked as seeded, so a repeated run adds nothing and a later run adds only the new dates. Cap: about 1,000 travelers (a parameter of the command) |
| d | Some bookings use `SES_VERIFIED_TO` (your verified address); the rest get fake `@example.com` addresses |

The seed also creates Issta seat blocks with some free seats in `suppliers-sim` on the same flights.

**Distance table**: the feed has no distance. `agent-service/app/rules/distances.csv` maps each destination code in the fixture to its great-circle km from Ben Gurion (computed once from airport coordinates, a few checked by hand). Unknown destination: no automatic offer, and the case goes to `CONTACT` (stored notification).

| PR | Branch | Content | Main files | Tests | Hours (build / you) |
|---|---|---|---|---|---|
| 1 | `m1-skeleton-ci` | 3 FastAPI apps with `/health`, `config.py` + `.env.example`, the shared error shape, CI, compose file, spec line 16 change; commits this plan so the staff can see it | `services/*/app/{main,config,errors}.py`, `ci.yaml`, `docker-compose.yml`, `docs/spec.md`, `docs/plan.md` | `/health`; an unknown route returns the error shape | 1 / 1.5 |
| 2 | `m1-seed-and-supplier` | Fixture + weekly table; trips data model + seed command (rules a-d above); `suppliers-sim` seat blocks, holds (DB constraint), confirm, release, and "cancel flight" sending the `CNL` webhook | `trips-service/app/{models,seed}.py`, `fixtures/flights.json`, `scripts/download_flights.py`, `suppliers-sim/app/{seats,airline}.py` | Seed twice gives the same rows; a later run adds only new dates; cap kept; return 4-11 nights later; 6h rule on the first undeparted flight; seat blocks big enough; two holds on the last seat: one `201`, one `409`; webhook sent (HTTP mocked) | 2 / 3 |
| 3 | `m1-disruption-cases` | Webhook endpoint (secret key); one disruption per flight, one case per booking; one job per flight to the queue | `trips-service/app/{webhooks,cases,queue}.py` | Wrong key `401`; duplicate `CNL` changes nothing; one job per flight (moto) | 1 / 1.5 |
| 4 | `m1-agent-rules` | Queue consumer; cancellation rules (refund from the package table, compensation by notice time 14/7 days, distance tiers, amounts by year); candidates; ranking; deterministic allocation; holds; offers posted to trips | `agent-service/app/{queue,consumer,candidates,allocate,hold}.py`, `app/rules/`, `amounts.csv`, `distances.csv` | Table-driven rules; ranking; allocation (no split; all get a 1st option before any 2nd); hold conflict takes the next candidate (HTTP mocked) | 2 / 3.5 |
| 5 | `m1-offer-choice-demo` | Offer page and choice (button, long random link); trips calls agent `execute`; saga happy path; demo page (`app/demo.py`, local only in PR 5; the key is added in M3, when the page opens on the Elastic IP) with cases and notifications | `trips-service/app/{pages,choice,agent}.py`, `templates/`, `agent-service/app/{saga,execute}.py` (`POST /internal/execute`: confirm first, then release; confirm 409 = `409`, supplier trouble or a failed release = `502`), `scripts/dev.sh` | Wrong link `404`, expired link `410`, the token never in the access log (5.1); choosing twice changes nothing; saga confirms one hold and releases the others (HTTP mocked) | 2 / 3 |

**Total M1**: build 8h + you 12.5h = about 20.5h (plus 0.5h of yours for Step 0).

**If M1 runs late, drop in this order**: (1) the queue: trips calls agent over HTTP for now, and the queue comes in M2; (2) the seat race test (the DB constraint stays); (3) the return flight (outbound only).

**Deferred from M1**: SES, Bedrock, explanations, guardrail, RAGFlow, Langfuse, the Lambda and EventBridge, delay and early departure, half compensation, hotels and cost checks, the expiry job, the 10-minute contact rule, saga rollback, DLQ, CD and AWS.

**Not deferred** (minimum bar from day 1): CI on every PR, the error shape, tests with mocks, `.env` configuration.

**AWS in M1**: none. Cost: $0.

---

## Bedrock check (after M1, before M2: 06-12 morning, 10 minutes)

M2 depends on Bedrock, so we check it first: one `converse` call from the laptop with `amazon.nova-pro-v1:0` in `us-east-1`, using your AWS profile. Expected: a short text reply. Cost: a fraction of a cent. **You approve before it runs.** If it fails (access or permission), we fix it before PR 6, and PR 6 starts with `LLM_MODE=fake`.

---

## M2: AI and more rules, local (06-12 to 08-12)

**Goal**: the AI feature (minimum bar) and the off-happy-path rules, all on the laptop.

**Demo at the end**: cancel a flight and see the Langfuse trace (one per flight, a span per case). Switch Bedrock off (`LLM_MODE=fake` with a failing fake) and see the fallback allocation. Run the watcher script against the live feed. Send a 6h delay from the airline simulator and get offers. Let an offer expire, and a late click gets `409`.

| PR | Content | Tests | Hours (build / you) |
|---|---|---|---|
| 6 | LangGraph `rules → candidates → allocate → check → hold`; Bedrock allocation (called from the laptop) with the fallback when Bedrock fails twice or the allocation is bad; Langfuse tracing (no names or emails) | Fake LLM: valid allocation; bad allocation goes to fallback; timeout goes to fallback | 2 / 3.5 |
| 7 | Explain + guardrail; RAGFlow client with a fake in tests; with no RAGFlow (`RAGFLOW_URL` empty) or bad text after one retry: the fixed template with law sections | Guardrail rejects amounts, dates, uncited sections; wrong text → template | 1.5 / 2.5 |
| 8 | `flight-watcher` code + feed normalizer in trips (FR1), run locally as a script against data.gov.il; trips down: one clear error, exit | Normalizer on real dirty rows; watcher with HTTP mocked (ok, connection refused) | 1.5 / 2.5 |
| 9 | Delay (2h, 5-8h, 8h+), early departure (rights message only), half compensation (§6(b)), hotel late-arrival notice | Table-driven thresholds | 1 / 1.5 |
| 10 | Expiry job (every 5 min), `OPEN` over 10 min: contact notification, saga rollback and retry with the saved plan, DLQ after 3 tries (moto redrive) | Expiry `409`; retry reuses the plan; rollback on a failed alternative; job in the DLQ | 1.5 / 2.5 |

**Total M2**: build 7.5h + you 12.5h = about 20h.

**AWS in M2**: no resource is created. Calling Bedrock from the laptop costs cents (first call: the Bedrock check above). Langfuse cloud project: free, created by you on the web.

**Rule: if M2 ends early, pull PR 17 (hotel and cost checks, local logic only) into M2.** M3 is the weakest part (about 26 hours in 4 days).

---

## M3: move to AWS, finish rules (09-12 to 12-12)

**Goal**: everything runs on AWS, deployed by CD, then the remaining rules. The AWS move comes **first** (PRs 11-16), so problems surface with days left.

**Demo at the end**: merge a PR and see the deploy job go green. On `http://<elastic-ip>:8000/demo`, cancel a flight; get the email on your verified address; see the explanation citing law sections from RAGFlow; see the Lambda's runs in its logs.

| PR | Content | Tests | Hours (build / you) |
|---|---|---|---|
| 11 | **Risk checks**: data.gov.il reached from AWS, RAGFlow API reached privately from the t3.medium, permissions, SES verify. Results written in the PR | Manual | 0.5 / 1.5 |
| 12 | `infra/README.md` runbook + resources (table below); each block has a verify command and the expected result | Manual, per block | 0.5 / 3 |
| 13 | CD: `deploy.yaml` + `deploy/deploy.sh` + 3 systemd units; the full clean-instance pipeline (see "What moved") | Health check ends the job; first run on the clean t3.medium, then re-run | 2 / 3 |
| 14 | SES email (`EMAIL_MODE=ses`, only your verified address): one sender thread in `trips-service` (`app/email.py`) with an `email_delivery` table, never sent twice, old notifications skipped; the queues already exist (PR 13). Demo and DLQ steps: `infra/README.md`, blocks 15 and 16 | Fake SES client: retries, timeouts, other travelers, store mode; one manual DLQ test on real SQS | 1 / 1.5 |
| 15 | Lambda deploy (the last step of `deploy.sh`: zip + `update-function-code` from the t3.medium, its answer discarded) + an EventBridge rule every 15 minutes. The function and rule are made by hand (`infra/README.md`, blocks 17 to 20); port 8000 is open to the world only while the rule is on; the demo replays one cancelled row (block 21). The Lambda does not seed; the fixture stays as the weekly table | Watcher tests from PR 8 unchanged; the INFO log line; the deploy step with a fake `aws`; `make_replay.py` | 1 / 2 |
| 16 | RAGFlow: new dataset with the law text, `.env` points at its private address | Fake RAGFlow tests unchanged; one manual explain | 0.5 / 1.5 |
| 17 | Hotel: extra nights abroad, penalty from the policy; cost checks (2,000 NIS, before-trip formula); 18:00 rule | Table-driven cost checks; hotel calls mocked | 2 / 3 |
| 18 | Evals scored in Langfuse (23 scenarios, random problems, real-model runs); CD smoke test sends a `CNL` (built: see "PR 18: what was built") | Smoke test in `deploy.yaml` | 1 / 2 |

**Total M3**: build 8.5h + you 17.5h = about 26h. Most of your time here is AWS console work and runbook blocks. This is more than 4 days allow; see "Cut first" and the M2 rule about PR 17.

**AWS resources (each one: you approve, you create)**

| Resource | How | Cost (approx.) |
|---|---|---|
| Key pair `asaf-issta-key` | Console (AWS tutorial) | $0 |
| Security group `asaf-issta-sg`: SSH from anywhere (key only; GitHub Actions runners have changing IPs and CD connects over SSH), 8000 | Console | $0 |
| Inbound rule on `asaf-ragflow-sg` from `asaf-issta-sg` (RAGFlow port) | Console | $0 |
| IAM role `asaf-issta-ec2-role`: our SQS queues, Bedrock (2 models), SES send, `lambda:UpdateFunctionCode` on `asaf-issta-flight-watcher` only | Console | $0 |
| EC2 `asaf-issta-app`, t3.medium, gp3 30 GB | Console (AWS tutorial) | $0.042/h when on; disk ~$0.08/day always |
| Elastic IP `asaf-issta-eip` | Console (CD tutorial, "Give the instance a fixed address") | ~$0.12/day, also while stopped |
| SQS `asaf-issta-jobs` + `asaf-issta-jobs-dlq` (created in PR 13) | Console (`infra/README.md`, block 12) | ~$0 |
| SES identity: your address | AWS CLI | $0 |
| Lambda `asaf-issta-flight-watcher` + role `asaf-issta-lambda-role` (logs only); its secret set once as an env variable | Console (`infra/README.md`, blocks 17 and 18) | cents |
| EventBridge rule `asaf-issta-every-15m` (disabled when not needed) | Console (`infra/README.md`, block 20) | ~$0 |
| RAGFlow: one new dataset, nothing else touched | RAGFlow web UI | $0 |

**Expected AWS cost, 09-12 to 15-12** (7 days; t3.medium on ~30h, RAGFlow t3.xlarge on ~10h at ~$0.17/h): Elastic IP ~$0.85, t3.medium disk ~$0.55, t3.medium ~$1.25, RAGFlow ~$1.70, Bedrock (M2 + M3), SQS, SES, Lambda: cents. **Total about $5.** The RAGFlow disk is already billed today, so it adds nothing new.

**15-day rule**: RAGFlow was last started and stopped on 07-12, so it must start again by 22-12.

**PR 18: what was built** (evals and smoke test)

| Part | What it is |
|---|---|
| Scores | Q1 (allocation) and Q2 (explanation) are plain code in `app/evals/`: no model judges another model. Q1: valid, first before second, stable, more people before more money, optimal coverage. Q2: required sections cited, no forbidden phrase, template correct |
| 23 scenarios | 12 allocation (A1 to A12) and 11 explanation (E1 to E11: the 8 situations, then 3 rejected texts). Scripted model answers run through the real code (`python -m app.evals`), offline, 23 of 23 pass |
| Random problems | `--random`: 200 generated allocation problems (seed 2026), checked by a second, independent checker; `check_allocation` is tested on random allocations that are broken on purpose |
| Real-model run | `--real`: the same 17 scenarios, N runs each, with the model of the service. Locks: a plan is printed first and a typed `yes` is needed, a hard cap on model calls (default 150), the model id only from `.env`, no PASS or FAIL against a script. `--show-text` prints the text of a wrong run in the terminal only |
| Langfuse | Scores per run, environments `eval-offline` and `eval-real`; names, numbers and fixed codes only, never a prompt or a model text |
| Smoke guard and test | A flight `SMK...` makes the agent skip the model, the seat search and the law search. `deploy/smoke_test.sh` creates one such flight, sends a `CNL`, waits for the case end state and the email status `SKIPPED`, and removes its data. A step in `deploy.yaml` runs it after every deploy (runbook block 25) |

**The decision: the model proposes, the code decides.** The model picks an allocation or writes an explanation. The code checks it (the allocation check, the guardrail) and uses the code's own result (`allocate()`, the fixed template) when the check fails. So the evals measure two things: how often the model's answer is accepted, and whether the final result, which the traveler sees, is right. The final result is a hard requirement. The model's own quality is only reported.

**What "fair" means here.** A fair allocation of scarce seats has four properties, and the evals check each one:
- it is **valid**: no flight gets more travelers than its free seats, and every traveler gets only flights that traveler can take;
- **first choices come before second choices**: no traveler gets a second option while another traveler's first option is left empty;
- **more people before more money**: when seats are short, serving more travelers wins over serving fewer travelers with a higher stake;
- it is **stable**: the same result whatever the order of the list of cases.

**Honest weaknesses** (each has a risk row below)
- `allocate()` is greedy. In random problems it is exactly optimal in about 96 to 98 percent, and in the worst case it serves half of the best possible.
- The guardrail checks the shape of the explanation and now the required sections, but not every false statement. One misleading sentence can still pass in one situation (a real run: "you may choose a replacement flight" when none is offered).
- The law passages are paraphrases, not the official law text. Our law check is by our own reading: it is not legal advice, and a lawyer has not checked it.
- Law section 6(e), extraordinary circumstances, is not handled (spec, assumption 7).
- The offer links are plain `http` (no HTTPS in the demo).
- The price of the real model is not confirmed: the cap on calls, not the price, is the lock.

**PR 19: what was built** (traveler pages, Hebrew, calendar)

| Part | What it is |
|---|---|
| Shared design | One stylesheet, `app/templates/ui.css`, put inline in every page. System fonts, dark mode from the device setting, phone width first |
| Progress and confirm | A strip of three steps: Offer, Review, Confirmed. `GET /offers/{token}/confirm?offer=ID` shows the chosen offer before the choice. It only reads, and refuses in the same cases as the choice |
| Hebrew | `?lang=he`; English is the default. Every link and form keeps the language. All page texts are in one table, `app/texts.py`, in English and Hebrew |
| Rights in Hebrew | A fixed text in `texts.py`: a translation of the template, with the same law sections, chosen by the situation. The English page keeps the stored explanation |
| Emails | Stay English. An email with an offer link gets one more line: the same link with `?lang=he` (`app/messages.py`) |
| Labels | A flight that arrives in Israel says "Arrives in Israel", not "Departs" |
| Calendar | `GET /offers/{token}/calendar.ics`: the chosen flight as one event. The token protects it. No name or email in the file; the UID is a hash of the case id (`app/ical.py`) |
| Hold time and suggestion | The time left of a hold is a static text, computed at page load. When two or more alternatives are held, the first held one gets the tag "Suggested by our system" |
| Demo page | The same design and a Hebrew mode (`/demo?lang=he`). The stored notifications stay English |
| Preview | `scripts/preview_ui.py` renders every page from fixed sample data, with no database and no network, into `preview/ui/` (local only) |

**Design decisions and why**
- **One inline stylesheet.** The CSP allows inline style only (`style-src 'unsafe-inline'`). So no external CSS, no CDN, and no change to the headers.
- **The language is in the query, not a cookie.** The offer link is a bearer secret, and a link should open in the language it was made for. Nothing new is stored.
- **The Hebrew rights text is fixed.** The guardrail checks English only. A model's Hebrew could not be checked, so the Hebrew text comes from the code.
- **"Suggested" follows the plan's order.** The allocation plan puts the first choice first, so the tag shows the plan's choice. It is not a price comparison.
- **No name or email in the calendar file.** The link is the secret, and a calendar file is easy to forward.
- **Hebrew law sentences are marked `review=True`.** A person checks them. The code cannot.

**Honest limits**
- The Hebrew law wording is our own translation. It is marked for review. It is not legal advice.
- No arrival time and no price difference in our data. So the pages show one time, and the refund and the compensation.
- The time left is a static text computed at page load. It does not count down.
- "Suggested" follows the plan's order, not a price.
- Emails stay English. The only Hebrew in an email is one link line.
- Hebrew is not offered for the model's own text. The stored explanation is English only.

**PR 20: what was built** (the seed covers the return flights)

| Part | What it is |
|---|---|
| The problem | Before this PR, a future flight could have only fake bookings. A cancellation of such a flight sent no email to your verified address |
| `pick_cover` | `services/trips-service/app/seed.py`: chooses the bookings that get the verified address, so every flight with a booking has at least one. One booking covers its outbound and its return flight when both need it |
| `repair_verified_coverage` | `app/seed.py`: the same choice, applied to the live data. It changes only bookings with no case, never takes an address away, and a second run changes nothing. It logs counts, never an address |
| Runs at boot and deploy | `asaf-issta-seed.service` runs the repair at every start and every deploy, so the next deploy repaired the live data |
| Block 28 | The checks: query A (flights with no verified booking), query B (counts), query C (a fingerprint of the bookings with a case, which must not change) |
| Live result | 58 bookings got the verified address; 2 flights were left uncovered, and both have only bookings with a case. Query A returned those 2 rows |

**Live proof on 10-12-2026** (runbook block 29)

Two events, each measured on its own. The log line and the citations below belong to the event named in each row.

| Step | Result |
|---|---|
| `check_rag`, RAGFlow on | 8 situation lines, each with sections |
| Event A: a demo cancellation of a return flight, from the demo page, morning of 10-12-2026, RAGFlow on | Alternatives existed. Log line `explanations: model=1 template=0 calls=1 rag=ragflow rejected={}`; the paragraph cites 6(a)(2), 3(b)(2) and 6(c) |
| Event B: the real cancellation of flight 972 (JFK to Ben Gurion, arriving 11-12-2026 at 08:10 Israel time), seen by the watcher | Watcher run by hand (rule still disabled): status ok; rows greater than 0 (135 that day); accepted 1; ignored 1 (flight 971, its matching outbound, also cancelled) |
| Event B: the case | Opened. No alternative existed, so the offer was only the refund |
| Event B: the emailed paragraph | Written by the model; cites 6(a)(2), 6(a)(3) and 3(b)(2). The log line of this case was not checked |
| Event B: the email | Arrived at the verified address within about one minute. The offer link opened from a phone on mobile data |
| RAGFlow off (rehearsal; the case is not recorded) | The template text was used; the offers did not change |

The Langfuse trace of one job (the event is not recorded) shows: `choose` (one model call, 1,427 tokens), `save_plan`, `hold`, `plan_explanations` (RAG: ragflow), `explain` (one model call, 980 tokens), `guardrail`, `finalize_explanations`. The model is called twice per job.

**Honest limits**
- The links are plain `http`.
- The guardrail checks the form of the explanation, not its meaning. The stated reason for "no compensation" can be close to the right one without being exact.
- A flight whose bookings all have cases stays uncovered by the repair (block 28, `M`).
- The repair gives 1 to 2 emails per cancelled flight.

**PR 21: what was built** (new look, demo search, HTML email; `trips-service` only)

| Part | What it is |
|---|---|
| Look | One Apple-inspired style (`app/templates/ui.css`): the Issta green as the only accent, white cards, pill buttons, dark mode. The colors and layout are our own file: no Apple asset, font or blue |
| Logo and footer | On every page. The logo is a `data:` URI, so the CSP got only `img-src data:`. The footer says "Course project demo" |
| Polish after a design review | Compared with a public Apple `DESIGN.md`: centered page titles; the route leads each card and "Option 1" is a small label; neutral demo buttons; calmer tables; the language link in the top bar; a press effect on buttons; "Open offer page" stays on one line |
| Demo search | `GET /demo?q=`: a flight number, an airport code, or an English or Hebrew city name. It filters both flight tables in SQL, before the 200-row limit. A text over 40 characters matches nothing |
| HTML email | Each email has two parts: the stored body as plain text, and an HTML layout of the same lines, built at send time (`app/email_html.py`, `templates/email.html`, inline styles). The offer link becomes one button |
| Inline logo | An attachment with a Content-ID, sent as `BASE64` |
| Fallback | If SES rejects the HTML email, the plain text is sent once, and a warning has the error class only. Throttling and 5xx answers are not rejections: they are retried as before |
| Preview | `scripts/preview_ui.py` also writes two sample emails to `preview/ui/` |

**Design decisions and why**
- **The stored text stays the record.** The HTML is built from it when the email is sent. So there is no database change, and proof of notice (FR5) does not change.
- **A rejected logo must never stop an email.** Hence the plain-text fallback.
- **The email texts were not shortened.** The plan had this step (D). The owner skipped it.

**Honest limits**
- A first real email arrived with a broken logo. The cause we infer: without an encoding, SES sends an attachment as 7-bit text, which damages a PNG. The fix (`BASE64`) was checked on 14-12-2026 with one real test email, sent once from the server outside the deploy: the logo displays. Runbook block 30 stays as the check after the deploy.
- Emails are in English, and light mode only. Email programs differ: some may ignore the rounded button.
- The demo search is cleared after Cancel or Delay.
- The Hebrew city names and footer are our own wording, marked for review.

---

**PR 22: what was built** (the demo page as an operations dashboard; `trips-service` only)

| Part | What it is |
|---|---|
| Summary tiles | Flights today and tomorrow (by the Israel date), cases waiting for the traveler (`OFFERED`), cases with an agent (`CONTACT`). The case counts cover all cases |
| Route map | Inline SVG drawn by the server (`app/route_map.py`): Ben Gurion in the middle, each destination in its real direction, distance by square root. Destinations with flights today are green. Each one links to `/demo?q=<code>` |
| Flights by day | Both directions in one list, sorted by time, one `<details>` block per day. Today and tomorrow are open; a search opens every day with a match |
| Cases | Four columns: case, flight, status chip, offer link |
| Search | A known airport code now matches only that airport (`BER` no longer also finds Bergamo) |
| Unchanged | The three POST forms, the security header, the traveler pages, the emails, the database |

**No longer on the demo page:** the booking, the offers, the notification texts, the hotel stay and reservation, and the hotel cost to Issta. They are still stored; no page shows them. So `GET /demo` no longer calls `suppliers-sim`. The "days to departure" column and its legend are gone too. This replaces the "demo page shows" notes of PR 5 and PR 21 above.

**Honest limits**
- Each direction still lists at most 200 flights, so with a large seed the last day can show fewer flights than exist. The tiles are counted separately.
- After a button press the search is cleared and the later days are closed again.
- The airport coordinates and the label positions on the map are typed by hand; a test checks the distances and that no labels overlap.
- The new Hebrew texts are our own wording, marked for review.

---

## What moved (order only, decisions unchanged)

| Item | Was | Now |
|---|---|---|
| CI on every PR | Stage 1 | M1, PR 1 |
| `.env`-only configuration | (new) | M1, PR 1 |
| Spec line 16: "seeded daily (add-only)" → "seeded at each start (add-only)" | First PR | M1, PR 1 |
| Risk checks (data.gov.il from AWS, Bedrock, SES, RAGFlow private) | First | Bedrock: the Bedrock check, after M1 (from the laptop); the rest: M3, PR 11 |
| Seeding: was "from the Lambda's post" (Question 6: A) | (open) | A command run at each start, reading only the fixture (Question 6 revised); M3: boot or deploy step, decided in PR 13 |
| `docs/plan.md` committed | (new) | M1, PR 1 |
| Runbook, IAM roles, Elastic IP, all AWS resources | Stage 1 | M3, PR 12 |
| CD to EC2 and the Lambda | Stage 1 | M3, PRs 13 and 15 |
| Clean-instance pipeline: clone, install uv, Docker, AWS CLI, `unzip` (only if missing); write `.env` files from secrets; copy and enable the units; Postgres with `--restart unless-stopped`; health check | Stage 1 | M3, PR 13 |
| Units with `After=docker.service`, `Restart=on-failure`, `RestartSec=5`; boot-safe health check | Stage 1 | M3, PR 13 |
| Real SQS queues + DLQ | Stage 1 / early | M3, PR 13 (created by hand) |
| SES | Stage 1 / early | M3, PR 14 |

## Cut first if time runs out (in this order)

1. Eval scenarios: 20 → 5 (PR 18).
2. The 18:00 "room needed tonight" rule (PR 17).
3. Extra hotel nights abroad (PR 17; the late-arrival notice stays).
4. Cost checks: keep only the 2,000 NIS cap (PR 17).
5. CD smoke test (PR 18; the health check stays).
6. Half compensation (PR 9).

**Never cut** (course minimum bar): 2+ services over HTTP, the error shape, the off-happy-path behavior already built, tests with mocks, CI, CD to EC2 (PRs 12-13), Bedrock + Langfuse (PR 6), the UI. RAGFlow (PR 16) is the lecturer's requirement: cut it only after asking him.

## Risks

**To the 05-12 target**

| Risk | What we do |
|---|---|
| About 20.5h (build + your study) in 3 days is tight | Drop in the M1 order above. The core (cancel → offers → choice → `DONE`) comes first |
| Few alternatives: weekly flights to some places give no candidate within 48h | Demo with a destination that has daily flights; the demo page shows the candidate count |
| The data.gov.il download fails, or its format surprises us | Download once on day 1 (PR 2); fallback: a small hand-made fixture from the research notes |
| Docker does not work in the WSL Ubuntu (today: Desktop stub, integration off) | Step 0 on day 1. If it cannot be fixed that day: Postgres installed natively, moto server run with `uv` |
| The weekly-schedule assumption is wrong for some flights | Projected flights only create bookings and seat blocks; detection uses only the feed and the webhook, so a wrong projection gives a booking that is never disrupted, not a false cancellation |
| The fixture covers only some weekdays (one download covers about 4) | Seeding uses only the covered weekdays until the download script is re-run on a Saturday or Sunday (adds Sat, Sun, Mon) |

**PR 18 (evals)**

| Risk | What we do |
|---|---|
| `allocate()` is greedy: not always optimal (96 to 98 percent of random problems, worst case half) | Measured and reported, not hidden. The traveler never gets an invalid result: the check is exact. Better search is out of scope |
| The guardrail checks shape and required sections, not every false statement | The Q2 score catches it in the evals (forbidden phrases). In production one sentence can pass in one situation: stated in the spec |
| The passages are paraphrases, not the official law | The wording was checked against our reading of the law. Said in the spec and here |
| The law check is by our reading: not legal advice | The explanation says only what the passages say. A lawyer's check is not part of this project |
| The offer links are plain `http` | Accepted for the demo (spec: no HTTPS in demo). Long random one-case links that expire |
| The real model costs money, and its price is not confirmed | `--real` prints a plan, needs a typed `yes` and has a hard cap on calls |
| A failed smoke test turns the deploy red, with no rollback | Intended: the new version stays, the line says which check failed. Runbook block 25 |

**PR 19 (traveler pages)**

| Risk | What we do |
|---|---|
| The Hebrew law wording is wrong | Our own translation, marked `review=True` in `texts.py`. A person checks it. It is not legal advice |
| The traveler expects an arrival time or a price difference | Our data has neither. The pages show one time, the refund and the compensation. Said in the limits above |
| A Hebrew model text is shown and not checked | Not possible: the Hebrew rights text is fixed code; the model text stays English |
| The calendar file is forwarded to someone else | The file has no name, no email and no token; the link itself is protected by its token |
| The time left is out of date after a reload | It is a static text from the page load. A reload gives a new one. No script |
| A page is broken on a phone, or in Hebrew | `scripts/preview_ui.py` renders every page for a check by eye (runbook block 27) |

**From moving to AWS late**

| Risk | What we do |
|---|---|
| data.gov.il blocks AWS addresses | Found on 09-12 (PR 11). Fallback: the demo uses the airline simulator (already the plan); say so in the spec |
| Local works, AWS does not (permissions, network, `.env`) | AWS move first in M3; the 13-12 to 14-12 buffer |
| Real SQS behaves differently from moto | Manual DLQ test in PR 14 |
| RAGFlow 15-day rule | Last started and stopped on 07-12; start again by 22-12 |

## Approvals needed from you

| When | What |
|---|---|
| Step 0 | You enable WSL integration; your go before PR 1 |
| PR 1 | A branch from an updated `main` |
| Each PR | The merge (you merge it) |
| Bedrock check | The first Bedrock call from the laptop (a fraction of a cent) |
| PR 11 | Starting RAGFlow; how to check data.gov.il from AWS (from the new t3.medium after PR 12, or a temporary test Lambda) |
| PR 12, 15 | Each runbook block, before you run it |
| PR 16 | The new RAGFlow dataset |

## Status

Plan approved 02-12-2026. All open questions closed. Question 6 revised (02-12-2026): seeding is a command run at each start, reading only the fixture; the Lambda does not seed.
