# Issta Trip Rescue: spec

## 1. Business

- **Issta** is Israel's largest travel agency and a charter **organizer**: it buys seat blocks (about 10% of Israir's narrow-body seats, under a deal to 2036) and sells them in flight + hotel packages.
- **Users**: travelers who already bought a package.
- **Problem**: when a flight is cancelled or delayed, reps fix packages one by one while the phones are flooded. Hotels charge no-show fees, free seats fly empty, and under the Aviation Services Law (2012) late notice costs up to 3,670 NIS per traveler.

## 2. The solution

When an Issta flight is disrupted, an AI agent prepares a repaired trip (flight, hotel) for every affected traveler: up to 2 alternatives plus a refund. The traveler picks one from a link. Unsolved cases get a "contact an Issta representative" email.

- **In scope**: cancellation, delay and early departure (outbound and return), rebooking onto Issta's own seat blocks, hotel changes and late-arrival notices, legal rights in code explained with RAG.
- **Out of scope**: car rental, selling packages, payments and refund transfers, SMS, traveler accounts, real airline and hotel APIs (simulated), other airlines and MCP (stretch goals).

About 1,000 travelers, **seeded** at each start (add-only) on **real** flights, so real cancellations hit them.

**Assumptions** (these cases are not handled): (1) A flight is disrupted once, except: a worse report replaces a delay under 5h; after a 5h+ delay or early departure, a cancellation adds a contact message. (2) Only direct international Israir flights to or from Ben Gurion (domestic Eilat flights follow separate regulations). (3) Flight duration is fixed: arrival delay equals departure delay. (4) All times are Israel time. (5) No strikes, and no refusals for religious, medical or security reasons. (6) Disruptions are handled in arrival order. (7) "Extraordinary circumstances" never apply. (8) The feed's scheduled time of a flight never changes. (9) Amounts are known only for 2026 and listed airports.

**Business assumptions** (not law): the 920 / 1,840 / 3,060 NIS package ticket price covers the whole ticket; food and transfer costs are fixed amounts; a refund before the trip also cancels the hotel, returns what was paid, and Issta bears the penalty.

## 3. User flow

```mermaid
flowchart LR
    F["Feed or airline<br/>reports cancel"] --> T["trips-service<br/>opens cases"] -->|SQS| A["agent-service<br/>plans, holds"] --> E["Traveler gets<br/>email link"] --> C["Traveler chooses<br/>in trips-service"] --> D["agent-service<br/>confirms or cancels"]
```

**Delay** 2-5h: rights message (food, phone); 5-8h: also alternatives and refund; 8h+: as a cancellation. **Early departure** over 5h: rights message; for a refund or alternative, contact a representative.

- **Refund**: before the trip, the return seat and hotel are cancelled; to keep the hotel, contact a representative first. On the return flight: half the ticket, hotel unchanged.
- **Abroad** (outbound has departed): alternatives include extra hotel nights; the message lists what is owed while waiting.
- **Expiry**: a hold ends after 24h, 3h before the alternative departs, or 1h before the delayed flight, whichever is first (checked every 5 min). A late click gets `409`.
- **Contact email** (with rights and refund when relevant; the refund stays selectable): no valid alternative, expired offers, no hotel room or change, second disrupted flight, failed choice, refund abroad, or no choice by 18:00 when a room is needed tonight (offers stay).

## 4. Service architecture

```mermaid
flowchart LR
    L[flight-watcher Lambda] -->|status| T[trips-service]
    S[suppliers-sim] <-->|schedule-change webhook| T
    T -->|one job per flight| Q[[SQS + DLQ]] --> A[agent-service]
    T -->|execute: HTTP| A
    A -->|HTTP| T
    A -->|HTTP| S
    A --> X[RAGFlow / Bedrock / Langfuse]
```

| Service | Responsibility and owned data |
|---|---|
| `trips-service` | Traveler page, email (SES). Merges feed rows; keeps flights with bookings. Owns bookings, segments, hotel stays, disruptions, cases, offers, notifications |
| `suppliers-sim` | Israir seat blocks, hotels (owns holds and reservations); the airline that sends schedule changes; blocks flights the feed reports |
| `agent-service` | LangGraph agent, legal rules engine, saga executor. No business data |
| `flight-watcher` | Lambda, every 15 min: queries data.gov.il (`CHOPER` = `6H`), drops domestic rows (`CHLOCCT` = `ISRAEL`), posts the rest. No data |

## 5. AI in the product

| Step: code decides what is **allowed**, the agent what is **best** | Who |
|---|---|
| Rights, compensation, exemptions (14/7 days, 2/5/8h, distance), costs, hotel change, holds | Code |
| Candidates: same airport, within 48h, 4h+ from now, free Issta seat. Ranked: no compensation owed, then same day, then the rest | Code |
| One call per flight picks up to 2 flights per booking (passenger count, hotel policy, nights lost). No booking is split; all get a first option before any gets a second | **Agent** |
| Message: code writes the facts; for a cancellation the agent explains law and hotel policy, once per situation | **Agent + RAG** |
| Guardrail: only allowed flights, booking rules kept; no amounts, dates or times in AI text; only retrieved law sections cited | Code |

- **Cost checks** (per traveler). *Repair expenses* = hotel penalty + extra nights + assistance. An alternative goes out automatically only if (1) repair expenses are at most 2,000 NIS, and (2) before the trip, also: repair expenses + its compensation ≤ ticket refund + compensation if nothing were offered + hotel penalty + assistance on a refund. The refund is never capped.
- **Legal**: no handling fee on airline cancellations (Supreme Court, 5.10.2026). Compensation follows the alternatives actually held, rechecked at sending. **Half compensation** (§6(b)), per offer, if no §6(c) exemption: an accepted alternative landing at most 2h / 3h / 4h late (up to 2,000 km / 4,500 km / longer).
- **LangGraph**: `rules → candidates → allocate → check → hold`, then per booking `hotel → explain → guardrail → publish | contact`. **Langfuse**: one trace per flight, a span per node (prompts, tool calls, latency, cost; target $0.02 or less per case).

## 6. Requirements

| # | Functional requirement |
|---|---|
| FR1 | Every 15 min, merge rows of one flight: number (`6H890` = `6H 890`), direction, scheduled time. Delay is from ticket time. Rows disagree on cancellation: contact email, no offers; else most severe |
| FR2 | Airline webhooks (`CNL`, `TIM`) cover flights beyond the feed (3.5 days) |
| FR3 | One disruption per flight (number, direction, scheduled time), one case per affected booking and disruption; plan saved before holds, reused on retry |
| FR4 | Up to 2 held alternatives plus a refund, sent by email link. The choice is saved, then run (saga): undo a failed alternative, retry a failed cancellation, release unused holds |
| FR5 | Every notification stored with `sent_at`, append-only (proof of notice) |

| Non-functional requirement | Target |
|---|---|
| Speed | Detection: feed change → case opened in 20 min or less. Response: case opened → offers emailed in 2 min or less, for 95% of cases (p95) |
| Idempotency | A repeated event, choice or hold (key: case + flight) changes nothing |
| Seat safety | Two holds on the last seat: one succeeds, one gets `409 Conflict` (enforced by a DB constraint) |
| Errors | One JSON shape everywhere: `{"error": {code, message, details, request_id}}` |
| Access | Traveler: long random one-case link that expires; choosing needs a button. Webhook and Lambda: secret key |
| Network, data | Outside: `trips-service`, SSH (keys). RAGFlow port: private, t3.medium only. AWS: IAM role. No HTTPS in demo. No secrets in git, no names or emails in Langfuse |

| Off the happy path | Behavior |
|---|---|
| Feed down, or a flight missing | Retry next run; missing never means cancelled |
| Bedrock fails twice, bad allocation | By rank, larger booking first, then number |
| Bad AI text (after one retry), RAGFlow down | Fixed template with law sections |
| Hold conflict | Next candidate, plan updated; if none: refund plus contact email |
| `OPEN` over 10 min | Contact email; late offers ignored |
| 3 failed tries | Job to DLQ; choice: contact email; email: log |

## 7. Data model

| Entity | Key fields |
|---|---|
| BOOKING | contact traveler (name, email), passenger_count, package price, status |
| SEGMENT | flight_no, direction, ticket departure and arrival (the Ben Gurion one is the scheduled time), status (confirmed / time changed / cancelled) |
| HOTEL_STAY | dates, price paid, policy (free-cancel deadline, penalty) |
| DISRUPTION | flight_no, direction, scheduled_time, type, new_time, source, notice_at, allocation_plan |
| CASE | status (`OPEN`, `OFFERED`, `CHOSEN`, `DONE`, `CONTACT`, `INFORMED`) |
| OFFER, NOTIFICATION | kind, hold ids, cost, compensation, expires_at; channel, sent_at (append-only) |

Relations: BOOKING → 2 SEGMENT (outbound, return), 1 HOTEL_STAY, 1 CASE per disrupted flight (a second case only sends the contact email); DISRUPTION → many CASE; CASE → many OFFER, NOTIFICATION.
`suppliers-sim` owns SEAT_BLOCK, SEAT_HOLD, HOTEL_RESERVATION. One schema per service.

## 8. Cloud architecture

```mermaid
flowchart LR
    subgraph AWS["AWS us-east-1"]
        L[EventBridge + Lambda] --> EC2["EC2 t3.medium, IAM role:<br/>trips, agent,<br/>suppliers-sim, Postgres"] <--> M["SQS + DLQ,<br/>Bedrock, SES"]
        EC2 -->|private network| RF["EC2 t3.xlarge:<br/>RAGFlow only"]
    end
    GH[GitHub Actions] -->|CD| EC2
    GH -->|CD| L
    EC2 --> LF[Langfuse cloud]
```

- CI on every PR; CD on merge deploys only to the t3.medium and the Lambda, never the t3.xlarge. Prefix `asaf-issta-`; SES sandbox.

## 9. Test plan

| Level | What |
|---|---|
| Unit | Legal thresholds, half compensation, ranking, cost checks (table-driven); feed normalizer on real dirty rows |
| Agent | Valid allocation, guardrail rejection, wrong text → template, Bedrock timeout → fallback; 20 eval scenarios scored in Langfuse |
| API + integration | Endpoints, error shape, duplicate webhook, wrong link or key, seat-hold race, offer expiry, retry with saved plan, saga rollback, refund, contact email after 10 min; after CD, a smoke test sends a `CNL` |

Mocks: fake LLM, RAGFlow, Bedrock, SES, SQS (`moto`). CI runs a real Postgres.
