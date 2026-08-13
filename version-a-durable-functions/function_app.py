# =============================================================================
# Expense Approval Pipeline — Version A (Azure Durable Functions)
# CST8917 Assignment 2 — Python v2 programming model
# =============================================================================
# Patterns demonstrated:
#   - Client (HTTP) starts an orchestration
#   - Orchestrator chains validation → decision → notification
#   - Human Interaction: wait_for_external_event + durable timer (task_any)
#   - HTTP endpoint raises a manager approval/rejection event
# =============================================================================

import azure.functions as func
import azure.durable_functions as df
import json
import logging
import os
from datetime import timedelta

myApp = df.DFApp(http_auth_level=func.AuthLevel.ANONYMOUS)

VALID_CATEGORIES = {
    "travel",
    "meals",
    "supplies",
    "equipment",
    "software",
    "other",
}

REQUIRED_FIELDS = [
    "employeeName",
    "employeeEmail",
    "amount",
    "category",
    "description",
    "managerEmail",
]

AUTO_APPROVE_THRESHOLD = 100.0

# Default timeout for manager approval (minutes). Keep short for demos/tests.
# Override per request with "approvalTimeoutMinutes" in the submit body, or via
# APPROVAL_TIMEOUT_MINUTES on the HTTP client (passed into orchestrator input).
DEFAULT_APPROVAL_TIMEOUT_MINUTES = 2.0


def _client_timeout_minutes(body: dict) -> float:
    """Resolve timeout in the HTTP client (non-deterministic I/O is OK here)."""
    if body.get("approvalTimeoutMinutes") is not None:
        try:
            return float(body["approvalTimeoutMinutes"])
        except (TypeError, ValueError):
            pass
    try:
        return float(os.environ.get("APPROVAL_TIMEOUT_MINUTES", DEFAULT_APPROVAL_TIMEOUT_MINUTES))
    except ValueError:
        return DEFAULT_APPROVAL_TIMEOUT_MINUTES


# =============================================================================
# 1. CLIENT — Start expense approval orchestration
# =============================================================================
@myApp.route(route="expenses/submit", methods=["POST"])
@myApp.durable_client_input(client_name="client")
async def submit_expense(req: func.HttpRequest, client) -> func.HttpResponse:
    """HTTP client that starts the expense_approval_orchestrator."""
    try:
        body = req.get_json()
    except ValueError:
        return func.HttpResponse(
            json.dumps({"error": "Invalid JSON in request body"}),
            mimetype="application/json",
            status_code=400,
        )

    if not isinstance(body, dict):
        return func.HttpResponse(
            json.dumps({"error": "Request body must be a JSON object"}),
            mimetype="application/json",
            status_code=400,
        )

    # Pass timeout into orchestrator input so the orchestrator stays deterministic
    orchestration_input = dict(body)
    orchestration_input["approvalTimeoutMinutes"] = _client_timeout_minutes(body)

    instance_id = await client.start_new(
        "expense_approval_orchestrator",
        client_input=orchestration_input,
    )

    logging.info("Started expense orchestration %s", instance_id)

    # create_check_status_response includes statusQueryGetUri and other management URLs
    return client.create_check_status_response(req, instance_id)


# =============================================================================
# 2. CLIENT — Manager approve / reject (raises external event)
# =============================================================================
@myApp.route(route="expenses/{instanceId}/decision", methods=["POST"])
@myApp.durable_client_input(client_name="client")
async def manager_decision(req: func.HttpRequest, client) -> func.HttpResponse:
    """
    Simulate a manager approving or rejecting an expense.

    Body:
      { "approved": true|false, "comment": "optional note" }
    """
    instance_id = req.route_params.get("instanceId")
    if not instance_id:
        return func.HttpResponse(
            json.dumps({"error": "Missing instanceId"}),
            mimetype="application/json",
            status_code=400,
        )

    try:
        body = req.get_json()
    except ValueError:
        return func.HttpResponse(
            json.dumps({"error": "Invalid JSON in request body"}),
            mimetype="application/json",
            status_code=400,
        )

    if "approved" not in body:
        return func.HttpResponse(
            json.dumps({"error": "Field 'approved' (boolean) is required"}),
            mimetype="application/json",
            status_code=400,
        )

    decision = {
        "approved": bool(body["approved"]),
        "comment": body.get("comment", ""),
    }

    await client.raise_event(instance_id, "ManagerApproval", decision)
    logging.info(
        "Raised ManagerApproval on %s: approved=%s",
        instance_id,
        decision["approved"],
    )

    return func.HttpResponse(
        json.dumps(
            {
                "message": "Manager decision submitted",
                "instanceId": instance_id,
                "decision": decision,
            }
        ),
        mimetype="application/json",
        status_code=202,
    )


# =============================================================================
# 3. CLIENT — Convenience status poller
# =============================================================================
@myApp.route(route="expenses/{instanceId}/status", methods=["GET"])
@myApp.durable_client_input(client_name="client")
async def expense_status(req: func.HttpRequest, client) -> func.HttpResponse:
    instance_id = req.route_params.get("instanceId")
    status = await client.get_status(instance_id)

    if status is None:
        return func.HttpResponse(
            json.dumps({"error": "Instance not found", "instanceId": instance_id}),
            mimetype="application/json",
            status_code=404,
        )

    payload = {
        "instanceId": status.instance_id,
        "runtimeStatus": str(status.runtime_status),
        "createdTime": status.created_time.isoformat() if status.created_time else None,
        "lastUpdatedTime": (
            status.last_updated_time.isoformat() if status.last_updated_time else None
        ),
        "output": status.output,
        "customStatus": status.custom_status,
    }
    return func.HttpResponse(
        json.dumps(payload, default=str),
        mimetype="application/json",
        status_code=200,
    )


# =============================================================================
# 4. ORCHESTRATOR — Expense approval workflow
# =============================================================================
@myApp.orchestration_trigger(context_name="context")
def expense_approval_orchestrator(context: df.DurableOrchestrationContext):
    expense = context.get_input() or {}

    # --- Activity chain step 1: validate ---
    validation = yield context.call_activity("validate_expense", expense)
    if not validation.get("valid"):
        result = {
            "status": "validation_error",
            "errors": validation.get("errors", []),
            "expense": expense,
        }
        yield context.call_activity("notify_employee", result)
        return result

    amount = float(expense["amount"])

    # --- Auto-approve under $100 ---
    if amount < AUTO_APPROVE_THRESHOLD:
        result = {
            "status": "approved",
            "reason": f"Auto-approved: amount ${amount:.2f} is under ${AUTO_APPROVE_THRESHOLD:.0f}",
            "expense": expense,
            "escalated": False,
        }
        yield context.call_activity("notify_employee", result)
        return result

    # --- Human interaction: wait for manager OR timeout ---
    # Timeout must come from orchestrator input (deterministic); never read env here.
    timeout_minutes = float(
        expense.get("approvalTimeoutMinutes", DEFAULT_APPROVAL_TIMEOUT_MINUTES)
    )
    # Durable timer must use orchestrator time (replay-safe)
    deadline = context.current_utc_datetime + timedelta(minutes=timeout_minutes)

    if not context.is_replaying:
        logging.info(
            "Waiting for manager approval until %s (timeout=%s min)",
            deadline.isoformat(),
            timeout_minutes,
        )
        context.set_custom_status(
            {
                "waitingForManager": True,
                "managerEmail": expense.get("managerEmail"),
                "deadlineUtc": deadline.isoformat(),
            }
        )

    approval_task = context.wait_for_external_event("ManagerApproval")
    timeout_task = context.create_timer(deadline)

    winner = yield context.task_any([approval_task, timeout_task])

    if winner == approval_task:
        # Cancel the timer so the orchestration does not hang on a lingering timer
        timeout_task.cancel()
        decision = approval_task.result
        approved = bool(decision.get("approved"))
        result = {
            "status": "approved" if approved else "rejected",
            "reason": decision.get("comment")
            or ("Manager approved" if approved else "Manager rejected"),
            "expense": expense,
            "escalated": False,
            "managerDecision": decision,
        }
    else:
        # Timeout → auto-approve and flag as escalated
        result = {
            "status": "escalated",
            "reason": (
                f"No manager decision within {timeout_minutes} minute(s); "
                "auto-approved and flagged as escalated"
            ),
            "expense": expense,
            "escalated": True,
        }

    context.set_custom_status({"waitingForManager": False, "finalStatus": result["status"]})
    yield context.call_activity("notify_employee", result)
    return result


# =============================================================================
# 5. ACTIVITY — Validate expense request
# =============================================================================
@myApp.activity_trigger(input_name="expense")
def validate_expense(expense: dict) -> dict:
    errors = []

    if not isinstance(expense, dict):
        return {"valid": False, "errors": ["Request body must be a JSON object"]}

    for field in REQUIRED_FIELDS:
        value = expense.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            errors.append(f"Missing required field: {field}")

    amount = expense.get("amount")
    if amount is not None and "Missing required field: amount" not in errors:
        try:
            amount_val = float(amount)
            if amount_val < 0:
                errors.append("amount must be a non-negative number")
        except (TypeError, ValueError):
            errors.append("amount must be a valid number")

    category = expense.get("category")
    if category is not None and str(category).strip():
        if str(category).strip().lower() not in VALID_CATEGORIES:
            errors.append(
                f"Invalid category '{category}'. "
                f"Valid categories: {', '.join(sorted(VALID_CATEGORIES))}"
            )

    return {"valid": len(errors) == 0, "errors": errors}


# =============================================================================
# 6. ACTIVITY — Notify employee of final outcome
# =============================================================================
@myApp.activity_trigger(input_name="result")
def notify_employee(result: dict) -> dict:
    """
    Send (or simulate) an email to the employee with the final outcome.

    For local demos this logs a clear email payload. In Azure you can wire
    SendGrid / ACS Email using NOTIFICATION_MODE=sendgrid and SENDGRID_* settings.
    """
    expense = result.get("expense") or {}
    employee_email = expense.get("employeeEmail", "unknown")
    employee_name = expense.get("employeeName", "Employee")
    status = result.get("status", "unknown")
    reason = result.get("reason") or "; ".join(result.get("errors") or []) or "N/A"
    amount = expense.get("amount", "N/A")
    category = expense.get("category", "N/A")
    description = expense.get("description", "N/A")

    subject = f"[Expense {status.upper()}] {description}"
    body = (
        f"Hello {employee_name},\n\n"
        f"Your expense request has a final status of: {status.upper()}.\n\n"
        f"Amount: ${amount}\n"
        f"Category: {category}\n"
        f"Description: {description}\n"
        f"Details: {reason}\n\n"
        f"— Expense Approval Pipeline (Version A / Durable Functions)\n"
    )

    mode = os.environ.get("NOTIFICATION_MODE", "log").lower()
    delivered = False

    if mode == "sendgrid":
        delivered = _send_via_sendgrid(employee_email, subject, body)
    else:
        logging.info(
            "EMAIL NOTIFICATION (simulated)\nTo: %s\nSubject: %s\n%s",
            employee_email,
            subject,
            body,
        )
        delivered = True

    return {
        "notified": delivered,
        "to": employee_email,
        "subject": subject,
        "status": status,
        "mode": mode,
    }


def _send_via_sendgrid(to_email: str, subject: str, body: str) -> bool:
    """Optional SendGrid delivery when NOTIFICATION_MODE=sendgrid."""
    api_key = os.environ.get("SENDGRID_API_KEY")
    from_email = os.environ.get("SENDGRID_FROM_EMAIL")
    if not api_key or not from_email:
        logging.warning("SendGrid configured but SENDGRID_API_KEY/FROM_EMAIL missing; logging only")
        logging.info("EMAIL FALLBACK\nTo: %s\nSubject: %s\n%s", to_email, subject, body)
        return False

    try:
        import urllib.request

        payload = json.dumps(
            {
                "personalizations": [{"to": [{"email": to_email}]}],
                "from": {"email": from_email},
                "subject": subject,
                "content": [{"type": "text/plain", "value": body}],
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            "https://api.sendgrid.com/v3/mail/send",
            data=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            logging.info("SendGrid response status: %s", response.status)
            return response.status in (200, 202)
    except Exception as exc:  # noqa: BLE001 — surface delivery failures in logs
        logging.exception("SendGrid send failed: %s", exc)
        return False
