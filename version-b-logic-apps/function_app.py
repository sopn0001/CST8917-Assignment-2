# =============================================================================
# Expense Approval Pipeline — Version B (Logic Apps + Service Bus)
# CST8917 Assignment 2 — Validation Azure Function (called by Logic App)
# =============================================================================
# This Function App provides:
#   1. validate-expense  — HTTP API used by the Logic App for shared validation
#   2. submit-expense    — Optional helper that enqueues a message to Service Bus
#                          so the same scenarios can be driven from test-expense.http
# =============================================================================

import azure.functions as func
import json
import logging
import os
import uuid
from datetime import datetime, timezone

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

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


def validate_payload(expense: dict) -> dict:
    """Shared validation rules (must match Version A)."""
    errors = []

    if not isinstance(expense, dict):
        return {
            "valid": False,
            "errors": ["Request body must be a JSON object"],
            "autoApprove": False,
            "requiresManagerApproval": False,
        }

    for field in REQUIRED_FIELDS:
        value = expense.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            errors.append(f"Missing required field: {field}")

    amount_val = None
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

    valid = len(errors) == 0
    auto_approve = bool(valid and amount_val is not None and amount_val < AUTO_APPROVE_THRESHOLD)
    requires_manager = bool(
        valid and amount_val is not None and amount_val >= AUTO_APPROVE_THRESHOLD
    )

    return {
        "valid": valid,
        "errors": errors,
        "autoApprove": auto_approve,
        "requiresManagerApproval": requires_manager,
        "threshold": AUTO_APPROVE_THRESHOLD,
        "normalized": {
            "employeeName": expense.get("employeeName"),
            "employeeEmail": expense.get("employeeEmail"),
            "amount": amount_val,
            "category": str(category).strip().lower() if category else None,
            "description": expense.get("description"),
            "managerEmail": expense.get("managerEmail"),
            "expenseId": expense.get("expenseId") or f"EXP-{uuid.uuid4().hex[:8]}",
        }
        if valid
        else None,
    }


# =============================================================================
# validate-expense — Called by the Logic App
# =============================================================================
@app.function_name(name="validate-expense")
@app.route(route="validate-expense", methods=["POST"])
def validate_expense(req: func.HttpRequest) -> func.HttpResponse:
    """
    Validate an expense request for the Logic App orchestrator.

    Expected JSON body (same contract as Version A):
    {
      "employeeName": "...",
      "employeeEmail": "...",
      "amount": 123.45,
      "category": "travel",
      "description": "...",
      "managerEmail": "..."
    }
    """
    logging.info("validate-expense triggered")

    try:
        expense = req.get_json()
    except ValueError:
        return func.HttpResponse(
            json.dumps({"valid": False, "errors": ["Invalid JSON in request body"]}),
            mimetype="application/json",
            status_code=400,
        )

    result = validate_payload(expense)
    # Always HTTP 200 so Logic Apps can branch on body.valid without treating
    # validation failures as connector/action failures.
    logging.info(
        "Validation result: valid=%s autoApprove=%s requiresManager=%s errors=%s",
        result["valid"],
        result.get("autoApprove"),
        result.get("requiresManagerApproval"),
        result.get("errors"),
    )
    return func.HttpResponse(
        json.dumps(result),
        mimetype="application/json",
        status_code=200,
    )


# =============================================================================
# submit-expense — Enqueue to Service Bus (optional test helper)
# =============================================================================
@app.function_name(name="submit-expense")
@app.route(route="submit-expense", methods=["POST"])
def submit_expense(req: func.HttpRequest) -> func.HttpResponse:
    """
    Publish an expense request to the Service Bus queue that triggers the Logic App.
    Requires SERVICE_BUS_CONNECTION_STRING and EXPENSE_QUEUE_NAME app settings.
    """
    logging.info("submit-expense triggered")

    try:
        expense = req.get_json()
    except ValueError:
        return func.HttpResponse(
            json.dumps({"error": "Invalid JSON in request body"}),
            mimetype="application/json",
            status_code=400,
        )

    if not isinstance(expense, dict):
        return func.HttpResponse(
            json.dumps({"error": "Request body must be a JSON object"}),
            mimetype="application/json",
            status_code=400,
        )

    connection = os.environ.get("SERVICE_BUS_CONNECTION_STRING")
    queue_name = os.environ.get("EXPENSE_QUEUE_NAME", "expense-requests")
    if not connection:
        return func.HttpResponse(
            json.dumps(
                {
                    "error": "SERVICE_BUS_CONNECTION_STRING is not configured",
                    "hint": "Copy local.settings.example.json → local.settings.json and add your connection string",
                }
            ),
            mimetype="application/json",
            status_code=500,
        )

    expense_id = expense.get("expenseId") or f"EXP-{uuid.uuid4().hex[:8]}"
    message_body = dict(expense)
    message_body["expenseId"] = expense_id
    message_body["submittedAt"] = datetime.now(timezone.utc).isoformat()

    try:
        from azure.servicebus import ServiceBusClient, ServiceBusMessage

        with ServiceBusClient.from_connection_string(connection) as client:
            sender = client.get_queue_sender(queue_name=queue_name)
            with sender:
                sender.send_messages(
                    ServiceBusMessage(
                        json.dumps(message_body),
                        content_type="application/json",
                        message_id=expense_id,
                        subject="expense-request",
                    )
                )
    except Exception as exc:  # noqa: BLE001
        logging.exception("Failed to enqueue expense")
        return func.HttpResponse(
            json.dumps({"error": f"Failed to enqueue message: {exc}"}),
            mimetype="application/json",
            status_code=500,
        )

    logging.info("Enqueued expense %s to queue %s", expense_id, queue_name)
    return func.HttpResponse(
        json.dumps(
            {
                "message": "Expense enqueued for Logic App processing",
                "expenseId": expense_id,
                "queue": queue_name,
            }
        ),
        mimetype="application/json",
        status_code=202,
    )


# =============================================================================
# notify-employee — Called by Logic App (email simulation / optional SendGrid)
# =============================================================================
@app.function_name(name="notify-employee")
@app.route(route="notify-employee", methods=["POST"])
def notify_employee(req: func.HttpRequest) -> func.HttpResponse:
    """
    Send (or simulate) the employee notification email.
    Body: { employeeName, employeeEmail, status, reason, amount, category, description }
    """
    logging.info("notify-employee triggered")
    try:
        payload = req.get_json()
    except ValueError:
        return func.HttpResponse(
            json.dumps({"error": "Invalid JSON in request body"}),
            mimetype="application/json",
            status_code=400,
        )

    employee_email = payload.get("employeeEmail", "unknown")
    employee_name = payload.get("employeeName", "Employee")
    status = payload.get("status", "unknown")
    reason = payload.get("reason", "N/A")
    amount = payload.get("amount", "N/A")
    category = payload.get("category", "N/A")
    description = payload.get("description", "N/A")

    subject = f"[Expense {str(status).upper()}] {description}"
    body = (
        f"Hello {employee_name},\n\n"
        f"Your expense request has a final status of: {str(status).upper()}.\n\n"
        f"Amount: ${amount}\n"
        f"Category: {category}\n"
        f"Description: {description}\n"
        f"Details: {reason}\n\n"
        f"— Expense Approval Pipeline (Version B / Logic Apps)\n"
    )
    logging.info(
        "EMAIL NOTIFICATION (simulated)\nTo: %s\nSubject: %s\n%s",
        employee_email,
        subject,
        body,
    )
    return func.HttpResponse(
        json.dumps(
            {
                "notified": True,
                "to": employee_email,
                "subject": subject,
                "status": status,
                "mode": "log",
            }
        ),
        mimetype="application/json",
        status_code=200,
    )


# =============================================================================
# publish-outcome — Publish final status to Service Bus topic
# =============================================================================
@app.function_name(name="publish-outcome")
@app.route(route="publish-outcome", methods=["POST"])
def publish_outcome(req: func.HttpRequest) -> func.HttpResponse:
    """
    Publish an outcome message to the expense-outcomes topic with a 'status' property
    used by filtered subscriptions (approved / rejected / escalated).
    """
    logging.info("publish-outcome triggered")
    try:
        payload = req.get_json()
    except ValueError:
        return func.HttpResponse(
            json.dumps({"error": "Invalid JSON in request body"}),
            mimetype="application/json",
            status_code=400,
        )

    status = str(payload.get("status", "")).lower()
    if status not in {"approved", "rejected", "escalated"}:
        return func.HttpResponse(
            json.dumps({"error": "status must be approved, rejected, or escalated"}),
            mimetype="application/json",
            status_code=400,
        )

    connection = os.environ.get("SERVICE_BUS_CONNECTION_STRING")
    topic_name = os.environ.get("EXPENSE_TOPIC_NAME", "expense-outcomes")
    if not connection:
        return func.HttpResponse(
            json.dumps({"error": "SERVICE_BUS_CONNECTION_STRING is not configured"}),
            mimetype="application/json",
            status_code=500,
        )

    try:
        from azure.servicebus import ServiceBusClient, ServiceBusMessage

        with ServiceBusClient.from_connection_string(connection) as client:
            sender = client.get_topic_sender(topic_name=topic_name)
            with sender:
                msg = ServiceBusMessage(
                    json.dumps(payload),
                    content_type="application/json",
                    subject=status,
                )
                msg.application_properties = {"status": status}
                sender.send_messages(msg)
    except Exception as exc:  # noqa: BLE001
        logging.exception("Failed to publish outcome")
        return func.HttpResponse(
            json.dumps({"error": f"Failed to publish: {exc}"}),
            mimetype="application/json",
            status_code=500,
        )

    return func.HttpResponse(
        json.dumps({"published": True, "topic": topic_name, "status": status}),
        mimetype="application/json",
        status_code=202,
    )


# =============================================================================
# health
# =============================================================================
@app.function_name(name="health")
@app.route(route="health", methods=["GET"])
def health(req: func.HttpRequest) -> func.HttpResponse:
    return func.HttpResponse(
        json.dumps(
            {
                "status": "healthy",
                "service": "Expense Approval Validation (Version B)",
                "validCategories": sorted(VALID_CATEGORIES),
                "autoApproveThreshold": AUTO_APPROVE_THRESHOLD,
            }
        ),
        mimetype="application/json",
        status_code=200,
    )
