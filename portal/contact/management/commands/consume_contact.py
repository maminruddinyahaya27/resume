import json
import logging
import signal
import time
import uuid
from datetime import datetime, timezone as dt_timezone

import pika
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from contact.broker import DEAD_KEY, EXCHANGE, MAIN_QUEUE, RETRY_KEY, connect, ensure_topology
from contact.models import ContactMessage
from contact.validation import ContactValidationError, validate_contact_payload

logger = logging.getLogger("contact.worker")


def _iso_to_datetime(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_timezone.utc)
    return parsed


def _received_at(properties, payload):
    if properties.timestamp:
        return datetime.fromtimestamp(properties.timestamp, tz=dt_timezone.utc)
    parsed = _iso_to_datetime(payload.get("submitted_at"))
    return parsed or timezone.now()


def _copy_properties(properties, headers):
    return pika.BasicProperties(
        content_type=properties.content_type or "application/json",
        content_encoding=properties.content_encoding,
        delivery_mode=2,
        message_id=properties.message_id,
        timestamp=properties.timestamp or int(time.time()),
        app_id=properties.app_id or "resume-portal-worker",
        type=properties.type,
        headers=headers,
        correlation_id=properties.correlation_id,
        reply_to=properties.reply_to,
    )


class Command(BaseCommand):
    help = "Consume contact messages from RabbitMQ and persist them."

    def handle(self, *args, **options):
        self.stopping = False
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
        logger.info(
            "worker starting: queue=%s max_retries=%s retry_delay_ms=%s",
            MAIN_QUEUE,
            settings.MAX_RETRIES,
            settings.RETRY_DELAY_MS,
        )
        while not self.stopping:
            try:
                self._consume()
            except KeyboardInterrupt:
                break
            except pika.exceptions.AMQPConnectionError as exc:
                logger.warning("RabbitMQ connection lost (%s); retrying in 3s", exc)
            except Exception:
                logger.exception("consumer crashed; reconnecting in 3s")
            if not self.stopping:
                time.sleep(3)
        logger.info("worker stopped")

    def _handle_signal(self, signum, frame):
        self.stopping = True
        raise KeyboardInterrupt

    def _consume(self):
        connection = connect()
        try:
            channel = connection.channel()
            ensure_topology(channel)
            channel.basic_qos(prefetch_count=1)
            channel.basic_consume(queue=MAIN_QUEUE, on_message_callback=self.on_message, auto_ack=False)
            logger.info("consuming from %s", MAIN_QUEUE)
            channel.start_consuming()
        finally:
            if connection.is_open:
                try:
                    connection.close()
                except Exception:
                    pass

    # -- message handling -------------------------------------------------

    def on_message(self, channel, method, properties, body):
        try:
            try:
                payload = json.loads(body.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("payload must be a JSON object")
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                self._dead_letter(channel, properties, body, f"invalid payload: {exc}")
                channel.basic_ack(method.delivery_tag)
                return

            try:
                cleaned = validate_contact_payload(payload)
            except ContactValidationError as exc:
                self._dead_letter(channel, properties, body, "validation failed: " + "; ".join(exc.fields))
                channel.basic_ack(method.delivery_tag)
                return

            raw_id = payload.get("message_id") or properties.message_id
            try:
                message_id = uuid.UUID(str(raw_id))
            except (ValueError, TypeError, AttributeError):
                self._dead_letter(channel, properties, body, "missing or invalid message_id")
                channel.basic_ack(method.delivery_tag)
                return

            received_at = _received_at(properties, payload)
            try:
                self._store(cleaned, payload, properties, message_id, received_at)
            except Exception as exc:
                logger.exception("failed to store message %s", message_id)
                self._retry(channel, properties, body, f"{type(exc).__name__}: {exc}")
                channel.basic_ack(method.delivery_tag)
                return

            channel.basic_ack(method.delivery_tag)
            logger.info("processed contact message %s from %s", message_id, cleaned["email"])
        except Exception:
            # Anything unexpected: do not lose the message; the broker will
            # redeliver if the channel closes.
            logger.exception("unhandled error in message callback")
            raise

    def _store(self, cleaned, payload, properties, message_id, received_at):
        fields = {
            "status": ContactMessage.STATUS_PROCESSED,
            "name": cleaned["name"],
            "email": cleaned["email"],
            "subject": cleaned["subject"],
            "message": cleaned["message"],
            "company": cleaned["company"],
            "source_ip": properties.headers.get("x-client-ip") if properties.headers else None,
            "user_agent": properties.headers.get("x-user-agent", "") if properties.headers else "",
            "payload": payload,
            "attempt_count": int((properties.headers or {}).get("x-retry", 0)) + 1,
            "error": "",
            "received_at": received_at,
            "processed_at": timezone.now(),
        }
        with transaction.atomic():
            existing = ContactMessage.objects.filter(message_id=message_id).first()
            if existing:
                # Idempotent: a duplicate delivery of an already-processed message is a no-op.
                if existing.status == ContactMessage.STATUS_PROCESSED:
                    return existing
                fields["received_at"] = existing.received_at
                for key, value in fields.items():
                    setattr(existing, key, value)
                existing.save()
                return existing
            return ContactMessage.objects.create(message_id=message_id, **fields)

    def _retry(self, channel, properties, body, error):
        headers = dict(properties.headers or {})
        attempt = int(headers.get("x-retry", 0)) + 1
        if attempt > settings.MAX_RETRIES:
            self._dead_letter(channel, properties, body, error, headers=headers, attempt=attempt)
            return
        headers["x-retry"] = attempt
        headers["x-last-error"] = error[:500]
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=RETRY_KEY,
            body=body,
            properties=_copy_properties(properties, headers),
        )
        logger.warning(
            "scheduled retry %s/%s for message %s in %sms: %s",
            attempt,
            settings.MAX_RETRIES,
            properties.message_id,
            settings.RETRY_DELAY_MS,
            error,
        )

    def _dead_letter(self, channel, properties, body, error, headers=None, attempt=None):
        headers = dict(headers if headers is not None else (properties.headers or {}))
        headers["x-error"] = error[:500]
        if attempt is not None:
            headers["x-retry"] = attempt
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=DEAD_KEY,
            body=body,
            properties=_copy_properties(properties, headers),
        )
        self._record_failure(properties, body, error, headers)
        logger.error("dead-lettered message %s: %s", properties.message_id, error)

    def _record_failure(self, properties, body, error, headers):
        try:
            try:
                payload = json.loads(body.decode("utf-8"))
            except Exception:
                payload = {"raw": body.decode("utf-8", errors="replace")[:4000]}
            if not isinstance(payload, dict):
                payload = {"raw": payload}
            raw_id = payload.get("message_id") or properties.message_id
            try:
                message_id = uuid.UUID(str(raw_id))
            except (ValueError, TypeError, AttributeError):
                return
            def _str(key):
                value = payload.get(key, "")
                return value[:4000] if isinstance(value, str) else ""
            received_at = _received_at(properties, payload)
            ContactMessage.objects.update_or_create(
                message_id=message_id,
                defaults={
                    "status": ContactMessage.STATUS_FAILED,
                    "name": _str("name")[:160],
                    "email": _str("email")[:254],
                    "subject": _str("subject")[:200],
                    "message": _str("message"),
                    "company": _str("company")[:160],
                    "payload": payload,
                    "attempt_count": int(headers.get("x-retry", 0) or 0) + 1,
                    "error": error,
                    "received_at": received_at,
                    "processed_at": timezone.now(),
                },
            )
        except Exception:
            logger.exception("could not persist failed message record")
