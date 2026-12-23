import json
import logging
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import connection as db_connection
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .broker import BrokerUnavailable, probe_broker, publish_contact
from .models import ContactMessage
from .validation import ContactValidationError, validate_contact_payload

logger = logging.getLogger(__name__)


def _cors(request, response):
    origin = request.headers.get("Origin")
    if origin and origin in settings.CORS_ALLOWED_ORIGINS:
        response["Access-Control-Allow-Origin"] = origin
        response["Vary"] = "Origin"
        response["Access-Control-Allow-Methods"] = "POST, GET, OPTIONS"
        response["Access-Control-Allow-Headers"] = "Content-Type, Accept"
        response["Access-Control-Max-Age"] = "600"
    return response


def _json(request, data, status=200):
    return _cors(request, JsonResponse(data, status=status))


def _client_ip(request):
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR") or ""


def _parse_body(request):
    content_type = (request.content_type or "").lower()
    if "application/json" in content_type:
        try:
            data = json.loads((request.body or b"{}").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("Body is not valid JSON")
        if not isinstance(data, dict):
            raise ValueError("Payload must be a JSON object")
        return data
    if "form" in content_type:
        return request.POST.dict()
    if not request.body:
        return {}
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("Body is not valid JSON")
    if not isinstance(data, dict):
        raise ValueError("Payload must be a JSON object")
    return data


def _rate_limited(ip):
    key = f"contact-rl:{ip or 'unknown'}"
    window = settings.RATE_LIMIT_WINDOW_SECONDS
    if cache.add(key, 1, timeout=window):
        return False
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window)
        count = 1
    return count > settings.RATE_LIMIT_MAX


@csrf_exempt
@require_http_methods(["POST", "OPTIONS"])
def contact_create(request):
    if request.method == "OPTIONS":
        return _cors(request, JsonResponse({}, status=204))

    ip = _client_ip(request)
    if _rate_limited(ip):
        response = _json(
            request,
            {"error": "rate_limited", "message": "Too many messages. Please try again later."},
            status=429,
        )
        response["Retry-After"] = str(settings.RATE_LIMIT_WINDOW_SECONDS)
        return response

    try:
        data = _parse_body(request)
    except ValueError as exc:
        return _json(request, {"error": "invalid_payload", "message": str(exc)}, status=400)

    # Honeypot: real visitors never fill the hidden "website" field.
    honeypot = data.get("website")
    if isinstance(honeypot, str) and honeypot.strip():
        return _json(
            request,
            {"id": str(uuid.uuid4()), "status": "queued", "message": "Thanks — your message is queued."},
            status=202,
        )

    try:
        cleaned = validate_contact_payload(data)
    except ContactValidationError as exc:
        return _json(
            request,
            {"error": "validation_error", "message": "Please check the highlighted fields.", "fields": exc.fields},
            status=400,
        )

    user_agent = request.headers.get("User-Agent", "")[:400]
    try:
        message_id = publish_contact(
            cleaned,
            headers={
                "x-source": "resume-site",
                "x-client-ip": ip,
                "x-user-agent": user_agent,
            },
        )
    except BrokerUnavailable:
        logger.exception("could not publish contact message to RabbitMQ")
        return _json(
            request,
            {
                "error": "queue_unavailable",
                "message": "The message service is temporarily unavailable. Please email me directly.",
            },
            status=503,
        )

    logger.info("queued contact message %s from %s", message_id, cleaned["email"])
    return _json(
        request,
        {"id": message_id, "status": "queued", "message": "Thanks — your message is queued."},
        status=202,
    )


@require_http_methods(["GET", "OPTIONS"])
def contact_status(request, message_id):
    if request.method == "OPTIONS":
        return _cors(request, JsonResponse({}, status=204))
    try:
        parsed = uuid.UUID(str(message_id))
    except (ValueError, TypeError, AttributeError):
        return _json(request, {"error": "not_found", "message": "Unknown message id."}, status=404)

    record = ContactMessage.objects.filter(message_id=parsed).first()
    if record is None:
        # Accepted by the API but not yet consumed by the worker (or still retrying).
        return _json(request, {"id": str(parsed), "status": "queued"})

    payload = {
        "id": str(parsed),
        "status": record.status,
        "received_at": record.received_at.isoformat(),
        "processed_at": record.processed_at.isoformat() if record.processed_at else None,
    }
    return _json(request, payload)


@require_http_methods(["GET", "OPTIONS"])
def health(request):
    if request.method == "OPTIONS":
        return _cors(request, JsonResponse({}, status=204))

    database_ok = True
    try:
        with db_connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        logger.exception("database health check failed")
        database_ok = False

    broker_ok = True
    depths = None
    try:
        depths = probe_broker()
    except Exception:
        logger.exception("broker health check failed")
        broker_ok = False

    healthy = database_ok and broker_ok
    return _json(
        request,
        {
            "status": "ok" if healthy else "degraded",
            "database": "ok" if database_ok else "error",
            "broker": "ok" if broker_ok else "error",
            "queues": depths,
        },
        status=200 if healthy else 503,
    )


def index(request):
    return _json(
        request,
        {
            "service": "resume-portal",
            "version": "1.0.0",
            "endpoints": {
                "health": "/api/health/",
                "contact": "/api/contact/",
                "status": "/api/contact/<message_id>/",
                "admin": "/admin/",
            },
        },
    )
