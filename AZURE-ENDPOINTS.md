# Azure deployment endpoints

**Resource group:** `CST8917-Assignment-2` (Canada Central)

## Version A — Durable Functions

| Item | Value |
|------|-------|
| Function App | `func-expense-a-2249083` |
| Submit | `https://func-expense-a-2249083.azurewebsites.net/api/expenses/submit` |
| Manager decision | `https://func-expense-a-2249083.azurewebsites.net/api/expenses/{instanceId}/decision` |
| Status | `https://func-expense-a-2249083.azurewebsites.net/api/expenses/{instanceId}/status` |

## Version B — Logic Apps + Service Bus

| Item | Value |
|------|-------|
| Function App | `func-expense-b-2249083-cc` |
| Validate | `https://func-expense-b-2249083-cc.azurewebsites.net/api/validate-expense` |
| Submit (enqueue) | `https://func-expense-b-2249083-cc.azurewebsites.net/api/submit-expense` |
| Notify | `https://func-expense-b-2249083-cc.azurewebsites.net/api/notify-employee` |
| Publish outcome | `https://func-expense-b-2249083-cc.azurewebsites.net/api/publish-outcome` |
| Service Bus | `sb-expense-2249083-cc` |
| Queue | `expense-requests` |
| Topic | `expense-outcomes` (subs: approved-sub, rejected-sub, escalated-sub) |
| Logic App | `logic-expense-2249083` |

### Manager approval note (Version B)

Deployed path for amounts ≥ $100 waits **2 minutes** then **escalates** (Delay).
To demo live approve/reject in the portal: open the Logic App designer → manager branch → replace `Approval_Timeout_Delay` with **Wait for an HTTP request** raced in a Parallel branch against Delay (see SETUP.md).

### Leftover from earlier attempt

`ODL-Azure-2249083` (Canada East) still has unused `stexpense*` / `func-expense-b-2249083` / `sb-expense-2249083` resources you can delete if you want to tidy the lab subscription.
