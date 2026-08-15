# CST8917 Assignment 2 — Dual Implementation of an Expense Approval Workflow

| Field | Value |
| ----- | ----- |
| **Name** | IDRIS JOVIAL SOP NWABO |
| **Student number** | 041199877 |
| **Course** | CST8917 — Serverless Applications |
| **Project title** | Compare & Contrast: Expense Approval Pipeline (Durable Functions vs Logic Apps + Service Bus) |
| **Date** | August 2026 |

---

## Demo Video

🎥 [Watch Demo Video](https://www.youtube.com/watch?v=SPZUjffuQ8I)

---

## Version A Summary — Azure Durable Functions

Version A implements the expense approval pipeline as a **code-first orchestration** using the Azure Durable Functions Python v2 model (`df.DFApp`).

**Flow**

1. `POST /api/expenses/submit` (client) starts `expense_approval_orchestrator`.
2. Activity `validate_expense` checks required fields and category allow-list.
3. Amounts **under $100** are auto-approved; `notify_employee` logs/sends the outcome email.
4. Amounts **≥ $100** use the **Human Interaction pattern**: `wait_for_external_event("ManagerApproval")` raced with a **durable timer** via `task_any`.
5. `POST /api/expenses/{instanceId}/decision` raises the manager event (approve/reject).
6. If the timer wins, the expense is **escalated** (auto-approved and flagged).

**Design decisions**

- Keep the orchestrator **deterministic**: timeout minutes are resolved in the HTTP client and passed as input (never read from `os.environ` inside the orchestrator).
- Default timeout is **2 minutes** so scenario 4 (escalation) is testable without waiting hours; override with `approvalTimeoutMinutes` or `APPROVAL_TIMEOUT_MINUTES`.
- Notifications default to **structured log output** (`NOTIFICATION_MODE=log`) for local demos; optional SendGrid path is available for Azure.
- Activity chaining keeps validation, decision, and notification as separate, replay-safe steps.

**Challenges**

- Learning which APIs are illegal in orchestrators (I/O, env vars, non-deterministic time) versus clients/activities.
- Coordinating REST Client tests: manager scenarios need the instance id from the start response before calling `/decision`.
- Escalation tests require waiting for the durable timer — short timeouts are essential for demos.

**Run locally**

```bash
cd version-a-durable-functions
cp local.settings.example.json local.settings.json
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# Start Azurite, then:
func start
```

Execute scenarios in `test-durable.http`.

---

## Version B Summary — Logic Apps + Service Bus

Version B implements the **same business rules** with a **visual/declarative** orchestrator.

**Components**

| Component | Role |
| --------- | ---- |
| Service Bus queue `expense-requests` | Ingress for expense messages |
| Logic App `expense-approval-workflow` | Orchestrates validation, branching, wait, email, publish |
| Azure Function `validate-expense` | Shared validation rules (called by the Logic App) |
| Optional `submit-expense` | Enqueues messages for HTTP-driven tests |
| Service Bus topic `expense-outcomes` | Fan-out of final outcomes |
| Subscriptions `approved-sub` / `rejected-sub` / `escalated-sub` | SQL filters on custom property `status` |
| Outlook / Office 365 connector | Employee (and manager) email notifications |

**Manager approval approach**

Logic Apps has no durable `wait_for_external_event`. I used a **parallel race**:

- Branch A: **Wait for an HTTP request** (callback URL emailed to the manager with approve/reject JSON instructions).
- Branch B: **Delay** for the timeout period → set status `escalated`.

Whichever branch completes first determines the outcome. This is the closest declarative analogue to Durable Functions’ `task_any([event, timer])`. I considered Office 365 Approvals but preferred HTTP webhooks because they are easier to drive from REST Client / Postman and do not depend on a specific Approvals mailbox experience.

**Challenges**

- Designer wiring (expressions, parallel scopes, Service Bus custom properties) is slower to iterate than editing Python.
- End-to-end testing requires a live Azure namespace, Logic App, and mailbox connector — local Core Tools alone cannot run the full Version B path.
- Run history is excellent for demos but awkward for automated regression compared to `.http` files against Durable Functions.

See `version-b-logic-apps/SETUP.md` for portal steps and `screenshots/` for evidence to capture.

---

## Comparison Analysis

Building the same expense approval pipeline twice made the differences between code-first and declarative orchestration concrete rather than theoretical. The business rules were identical—validate input, auto-approve under $100, wait for a manager with a timeout, escalate when nobody answers, and email the employee—but the day-to-day experience of expressing those rules diverged immediately.

### Development Experience

Version A was faster for me once the Durable Functions mental model clicked. I could keep validation, orchestration, and the manager HTTP endpoint in one `function_app.py` file, use the same patterns as Lab 2, and change behaviour with a few lines of Python. Debugging meant reading function logs and polling `/status`. Version B looked approachable in the Logic Apps designer—drag a Service Bus trigger, add conditions, drop in an HTTP action—but every connector authentication, parallel scope, and expression fix cost a portal round-trip. I felt more confident Version A’s logic was correct because I could read the orchestrator top-to-bottom like a state machine. In Version B I was confident only after stepping through a successful run history and confirming each green check. For a workflow this size, Durable Functions gave me higher velocity; Logic Apps would likely win for a non-developer building a short integration with many SaaS connectors and no custom code.

### Testability

Local testability was the sharpest contrast. Version A runs against Azurite with Azure Functions Core Tools; `test-durable.http` covers all six scenarios, including manager approve/reject via `/decision` and escalation with a one-minute timer. That loop is close to normal API testing. Version B’s validation function is equally easy to test locally (`test-expense.http` Part A), but the **orchestration itself** only runs in Azure. I could not meaningfully automate the Logic App parallel wait or topic filters without deploying resources and clicking through run history. Automated tests are realistic for Durable Functions (status assertions on orchestration output). For Logic Apps, automated testing is possible with REST management APIs or Playwright-style checks, but it is not something I could stand up quickly for this assignment. Practically, Version A was far easier to regression-test before recording a demo.

### Error Handling

Durable Functions gives fine-grained control: activity failures surface in orchestration history, retries can be configured per activity, and the orchestrator can branch on validation errors before any side effects beyond a notification. Poison scenarios are mostly about activity exceptions and replay. Logic Apps provides designer-level retry policies on actions, scopes with run-after configurations (`Succeeded`/`Failed`/`TimedOut`), and dead-lettering on Service Bus when a run fails after receiving a message. That messaging reliability is a real strength of Version B: the queue buffers spikes and isolates the Logic App from the producer. For application-level recovery (compensate, escalate, notify), I still felt I had more explicit control in code. Version B’s error handling is excellent for connector flakes; Version A’s is better for encoding nuanced domain recovery in one place.

### Human Interaction Pattern

This dimension is where Durable Functions felt purpose-built. `wait_for_external_event` plus `create_timer` and `task_any` is literally the Human Interaction pattern from the documentation. The instance id becomes a correlation handle; the manager API is a thin `raise_event` wrapper. In Logic Apps I had to **simulate** that pattern with a webhook wait raced against Delay. It works, and it is teachable, but it is more fragile: callback URLs must be emailed correctly, parallel branch completion semantics are easy to mis-wire, and cancelling the losing branch is less natural than `timeout_task.cancel()` in Durable Functions. Waiting for a manager was therefore more natural in Version A. Version B’s Approvals connector could be more natural for Outlook-centric organisations, but it would have made scripted demos harder.

### Observability

Both platforms expose useful timelines, but they emphasise different audiences. Durable Functions instance status, custom status (`waitingForManager`, deadline), and history tables are strong for developers who already live in Application Insights and HTTP tooling. Logic Apps **run history** is the better stakeholder demo: each condition, email, and Service Bus publish appears as a visual step with inputs/outputs. Diagnosing “why did this expense escalate?” was quicker to *show* in Logic Apps and quicker to *script* in Durable Functions. Topic subscription counts in Version B also gave a clear operational signal for approved/rejected/escalated volume that I did not build in Version A (I would add a status topic or table sink if Version A went to production).

### Cost

Assumptions (Azure Pricing Calculator, approximate Consumption pricing, Canada Central / East US parity for order-of-magnitude estimates):

- **Version A:** Functions Consumption + storage for durable state + Application Insights. Negligible email cost if logging only; SendGrid/ACS extra if used.
- **Version B:** Logic Apps Consumption actions + Service Bus Standard namespace (required for topics) + Function executions for validation + Outlook connector (included with Microsoft 365 for demos).

At **~100 expenses/day (~3,000/month)**:

- Most executions are short. Durable Functions and Logic Apps are both likely in the **low single-digit USD/month** range for compute, often within free grants for students.
- Service Bus **Standard** is the notable floor cost for Version B (order of **~$10/month** for a basic namespace), even at low volume, because topics need Standard tier.
- Durable storage transactions remain cents at this volume.

At **~10,000 expenses/day (~300,000/month)**:

- Assume ~40% need manager wait (longer-lived orchestrations / Logic App runs), ~60% auto-approve.
- Version A scales mainly on executions + durable storage/history; still typically **tens of USD/month** on Consumption unless history retention and chatty activities inflate storage.
- Version B costs rise with **actions per run** (each condition, HTTP call, email, publish counts). A run with validation + branches + email + topic publish can be a handful of billable actions; at hundreds of thousands of runs, Logic Apps Consumption can overtake Functions. Service Bus messaging costs also grow with throughput but usually remain modest versus action-heavy Logic Apps.
- If manager waits average hours, Durable Functions’ idle wait is cheap (timer/event, not compute burned). Logic Apps waiting on a webhook similarly does not burn CPU, but designer complexity and action counts still dominate the bill.

**Bottom line:** at class/demo scale, Version B’s Service Bus Standard namespace dominates relative cost; at high scale, Version B’s per-action billing and connector chatter are more likely to exceed a lean Durable Functions design unless the Logic App is carefully trimmed.

---

## Recommendation

If a team asked me to put this expense approval pipeline into production, I would choose **Azure Durable Functions (Version A)** as the default. The workflow is stateful, correlation-heavy, and centred on a human approval with a timeout—the exact niche Durable Functions was designed for. Expressing validation, auto-approval, `task_any` racing, and escalation in code kept the domain rules reviewable in pull requests, easy to cover with HTTP scenario tests, and cheap while orchestrations sit idle waiting for managers. Operationally I would add Application Insights dashboards, persist outcomes to Table Storage or a topic for reporting, and wire real email (ACS Email or SendGrid) in the notification activity.

I would choose **Logic Apps + Service Bus (Version B)** instead when the problem is primarily **integration**: many SaaS systems, heavy email/Teams/Approvals usage, and business analysts owning the flow. Service Bus as a front door is excellent when producers are heterogeneous or need buffering, and filtered topic subscriptions are a clean way to fan outcomes to payroll, audit, or BI without changing the orchestrator. For an Outlook-first culture, the Approvals connector might beat a custom manager HTTP API. I would not pick Version B solely for the approval timeout—Durable Functions remains more natural there—but I would pick it when connector breadth and visual run history for non-developers outweigh code-centric ownership.

---

## Repository layout

```
CST8917-FinalProject-IdrisSopNwabo/
├── README.md
├── version-a-durable-functions/
│   ├── function_app.py
│   ├── requirements.txt
│   ├── host.json
│   ├── local.settings.example.json
│   └── test-durable.http
├── version-b-logic-apps/
│   ├── function_app.py
│   ├── requirements.txt
│   ├── host.json
│   ├── local.settings.example.json
│   ├── test-expense.http
│   ├── SETUP.md
│   ├── logic-app.definition.json
│   └── screenshots/
└── presentation/
    ├── slides.pptx
    └── video-link.md
```

---

## References

- [Azure Durable Functions overview](https://learn.microsoft.com/azure/azure-functions/durable/durable-functions-overview)
- [Human interaction in Durable Functions](https://learn.microsoft.com/azure/azure-functions/durable/durable-functions-overview#human)
- [Durable timer / `create_timer`](https://learn.microsoft.com/azure/azure-functions/durable/durable-functions-timers)
- [Azure Logic Apps documentation](https://learn.microsoft.com/azure/logic-apps/)
- [Service Bus topics and subscriptions](https://learn.microsoft.com/azure/service-bus-messaging/service-bus-queues-topics-subscriptions)
- [Azure Pricing Calculator](https://azure.microsoft.com/pricing/calculator/)
- [Azure Functions Python programming model v2](https://learn.microsoft.com/azure/azure-functions/functions-reference-python)
- Course materials: CST8917 Labs 1–4 (Durable Functions image pipeline; Service Bus + Logic Apps booking lab)

---

## AI Disclosure

AI tools (Cursor / Composer) were used to help scaffold the repository structure, draft Durable Functions and validation Function code consistent with Labs 2–3 patterns, generate the Logic Apps setup documentation and reference workflow JSON, draft the comparison analysis and recommendation prose, and produce the PowerPoint slide deck. I reviewed, edited, and take responsibility for all code, written analysis, architecture choices (including the Logic Apps webhook + Delay race for manager approval), and the final presentation content. No Azure secrets or `local.settings.json` files were committed.
