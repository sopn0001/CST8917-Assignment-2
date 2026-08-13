# Version B — Azure Setup Guide (Logic Apps + Service Bus)

This guide recreates the expense approval workflow in Azure. It mirrors the Service Bus + Logic Apps approach from Lab 3, with an added **manager-approval wait** that approximates the Durable Functions Human Interaction pattern.

## Architecture

```
HTTP submit-expense (optional)
        │
        ▼
Service Bus Queue: expense-requests
        │
        ▼
Logic App: expense-approval-workflow
        │
        ├─► Azure Function: validate-expense
        │
        ├─► amount < 100  → status=approved
        │
        ├─► amount ≥ 100 → Parallel race:
        │         ├─ Wait for HTTP webhook (manager Approve/Reject)
        │         └─ Delay (timeout) → status=escalated
        │
        ├─► Office 365 / Outlook: email employee (+ manager for pending)
        │
        ▼
Service Bus Topic: expense-outcomes
   ├─ Subscription approved-sub   (SQL filter: status = 'approved')
   ├─ Subscription rejected-sub   (SQL filter: status = 'rejected')
   └─ Subscription escalated-sub  (SQL filter: status = 'escalated')
```

## Manager approval approach (design choice)

Logic Apps does **not** offer `wait_for_external_event` + durable timer the way Durable Functions does. For this project I used:

**Parallel branch race: “Wait for an HTTP request” vs “Delay”**

1. The Logic App creates a callback URL (`Wait for an HTTP request`).
2. It emails the manager two links (or one page with instructions) that `POST` `{ "approved": true }` or `{ "approved": false }` to that URL.
3. In parallel, a **Delay** action waits for the timeout (use **2 minutes** while testing escalation; increase for demos).
4. Whichever branch finishes first wins:
   - HTTP callback → approved or rejected
   - Delay wins → **escalated** (auto-approved and flagged)

This is the closest declarative analogue to Durable Functions’ `task_any([event, timer])`.

> Alternative considered: Office 365 **Start and wait for an approval**. That is nicer for real Outlook users, but harder to script in `test-expense.http` and ties the workflow to a specific mailbox tenant. The webhook approach is easier to demonstrate and grade.

---

## 1. Create Service Bus resources

1. Create a **Service Bus namespace** (Standard tier — topics require Standard+), e.g. `idris-expense-sb`.
2. Create a **queue**: `expense-requests`.
3. Create a **topic**: `expense-outcomes`.
4. Create three **subscriptions** on the topic:

| Subscription     | Filter type | SQL filter              |
| ---------------- | ----------- | ----------------------- |
| `approved-sub`   | SQL Filter  | `status = 'approved'`   |
| `rejected-sub`   | SQL Filter  | `status = 'rejected'`   |
| `escalated-sub`  | SQL Filter  | `status = 'escalated'`  |

Remove the default `$Default` / catch-all subscription if present so messages only land in filtered subscriptions.

5. Copy the namespace **RootManageSharedAccessKey** connection string into `local.settings.json` for the validation Function App (`SERVICE_BUS_CONNECTION_STRING`).

---

## 2. Deploy the validation Function App

1. Create a Python 3.11/3.12 Function App (Consumption, Linux).
2. Deploy the code in this folder (`function_app.py`, `requirements.txt`, `host.json`).
3. Set application settings:
   - `SERVICE_BUS_CONNECTION_STRING` = (from step 1)
   - `EXPENSE_QUEUE_NAME` = `expense-requests`
4. Note the function URL for `validate-expense` (function key or anonymous, matching your auth level).

Local testing without Service Bus:

```bash
cp local.settings.example.json local.settings.json
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
func start
```

Use `test-expense.http` Part A against `http://localhost:7071/api`.

---

## 3. Build the Logic App (Consumption)

Create a Logic App named `expense-approval-workflow` and design the following steps.

### Trigger

- **When messages are available in a queue** (Service Bus)
  - Queue: `expense-requests`
  - Leave concurrency at 1 while testing

### Actions (happy path sketch)

1. **Parse JSON** — schema based on the expense payload.
2. **HTTP** — `POST` to your `validate-expense` function with the parsed body.
3. **Parse JSON** — validation response (`valid`, `autoApprove`, `requiresManagerApproval`, `errors`, `normalized`).
4. **Condition** — `valid` equals `true`
   - **False path**
     - Compose status = `rejected` (or `validation_error`)
     - **Send an email** to `employeeEmail` explaining validation errors
     - **Terminate** (or skip topic publish — validation failures are not business outcomes)
   - **True path** → next condition
5. **Condition** — `autoApprove` equals `true`
   - **True**: set `status = approved`, reason = auto-approved under $100 → go to **Finalize**
   - **False**: manager path below

### Manager path (parallel race)

6. **Parallel**
   - **Branch A**
     1. **Wait for an HTTP request** (Method: POST) — save the callback URL
     2. **Send an email** to `managerEmail` with body including:
        - Expense summary (employee, amount, category, description)
        - Instructions: POST JSON to the callback URL  
          Approve: `{ "approved": true, "comment": "..." }`  
          Reject: `{ "approved": false, "comment": "..." }`
        - For demos you can also use two Browser links via a tiny static page, or Postman
     3. **Parse JSON** on the webhook body → set `status` to `approved` or `rejected`
   - **Branch B**
     1. **Delay** — 2 minutes (testing) / longer for production demos
     2. Set `status = escalated`

> In the designer, after the parallel completes, use a condition on which branch produced output, or set variables inside each branch (`finalStatus`, `reason`) and read them after the parallel scope. Cancel leftover waits if your Logic App SKU supports it; otherwise accepting one extra delayed completion is fine for this assignment.

### Finalize (all success outcomes)

7. **Send an email** (Outlook / Office 365) to `employeeEmail` with final status (`approved` / `rejected` / `escalated`).
8. **Send message** to Service Bus topic `expense-outcomes`:
   - Message body: full expense + status + reason JSON
   - **Properties**: add custom property `status` = `approved` | `rejected` | `escalated`  
     (filters on subscriptions key off this property)

---

## 4. Test the six scenarios

| # | How to trigger | What to verify |
| - | -------------- | -------------- |
| 1 | `submit-expense` with amount 45.50 | Logic App auto-approve branch; email; `approved-sub` count +1 |
| 2 | amount 250 → POST approve to webhook | Manager branch; email approved; `approved-sub` +1 |
| 3 | amount 180 → POST reject to webhook | Email rejected; `rejected-sub` +1 |
| 4 | amount 500 → wait for Delay | Email escalated; `escalated-sub` +1 |
| 5 | missing fields | Validation false path; employee notified; no topic message (or document if you publish) |
| 6 | category `entertainment` | Same as #5 |

Capture screenshots into `screenshots/` (see `screenshots/README.md`).

---

## 5. Suggested variable / compose values

**Employee email body (example):**

```text
Hello @{body('Parse_Expense')?['employeeName']},

Your expense request (@{body('Parse_Expense')?['description']}) for
$@{body('Parse_Expense')?['amount']} has a final status of: @{variables('finalStatus')}.

Details: @{variables('reason')}

— Expense Approval Pipeline (Version B / Logic Apps)
```

**Topic message properties:**

| Property name | Value |
| ------------- | ----- |
| `status`      | `@variables('finalStatus')` |
