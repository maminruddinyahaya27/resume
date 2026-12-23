import json
import time
import uuid

import pika
from django.conf import settings

EXCHANGE = settings.AMQP_EXCHANGE
EXCHANGE_TYPE = "direct"
MAIN_QUEUE = settings.AMQP_MAIN_QUEUE
MAIN_KEY = "contact.new"
RETRY_QUEUE = settings.AMQP_RETRY_QUEUE
RETRY_KEY = "contact.retry"
DEAD_QUEUE = settings.AMQP_DEAD_QUEUE
DEAD_KEY = "contact.dead"


class BrokerUnavailable(Exception):
    """Raised when the API cannot hand a message to RabbitMQ."""


def connect():
    params = pika.URLParameters(settings.AMQP_URL)
    params.connection_attempts = 1
    params.socket_timeout = 5
    params.blocked_connection_timeout = 5
    return pika.BlockingConnection(params)


def ensure_topology(channel):
    """Declare the exchange, queues and bindings (idempotent)."""
    channel.exchange_declare(exchange=EXCHANGE, exchange_type=EXCHANGE_TYPE, durable=True)

    # Main queue: rejected/unacked messages are dead-lettered to the dead queue.
    channel.queue_declare(
        queue=MAIN_QUEUE,
        durable=True,
        arguments={
            "x-dead-letter-exchange": EXCHANGE,
            "x-dead-letter-routing-key": DEAD_KEY,
        },
    )
    channel.queue_bind(queue=MAIN_QUEUE, exchange=EXCHANGE, routing_key=MAIN_KEY)

    # Retry queue: holds failed messages for RETRY_DELAY_MS, then dead-letters
    # them back to the main queue (delayed retry with backoff).
    channel.queue_declare(
        queue=RETRY_QUEUE,
        durable=True,
        arguments={
            "x-message-ttl": int(settings.RETRY_DELAY_MS),
            "x-dead-letter-exchange": EXCHANGE,
            "x-dead-letter-routing-key": MAIN_KEY,
        },
    )
    channel.queue_bind(queue=RETRY_QUEUE, exchange=EXCHANGE, routing_key=RETRY_KEY)

    # Dead queue: messages that exhausted retries or were rejected outright.
    channel.queue_declare(queue=DEAD_QUEUE, durable=True)
    channel.queue_bind(queue=DEAD_QUEUE, exchange=EXCHANGE, routing_key=DEAD_KEY)


def publish_contact(payload, message_id=None, headers=None):
    """Publish a contact message and wait for a publisher confirm.

    Returns the message_id. Raises BrokerUnavailable if RabbitMQ rejects the
    publish or cannot be reached.
    """
    message_id = message_id or str(uuid.uuid4())
    envelope = dict(payload)
    envelope["message_id"] = message_id
    envelope.setdefault("submitted_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))

    properties = pika.BasicProperties(
        content_type="application/json",
        content_encoding="utf-8",
        delivery_mode=2,  # persistent
        message_id=message_id,
        timestamp=int(time.time()),
        app_id="resume-portal-api",
        type="contact.new",
        headers=headers or {},
    )
    body = json.dumps(envelope, separators=(",", ":")).encode("utf-8")

    connection = None
    try:
        connection = connect()
        channel = connection.channel()
        ensure_topology(channel)
        channel.confirm_delivery()
        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=MAIN_KEY,
            body=body,
            properties=properties,
            mandatory=True,
        )
    except Exception as exc:  # pika errors, socket errors, unroutable, nack
        raise BrokerUnavailable(str(exc)) from exc
    finally:
        if connection is not None and connection.is_open:
            try:
                connection.close()
            except Exception:
                pass
    return message_id


def probe_broker():
    """Return queue depths, raising if RabbitMQ is unreachable."""
    connection = None
    try:
        connection = connect()
        channel = connection.channel()
        ensure_topology(channel)
        depths = {}
        for name in (MAIN_QUEUE, RETRY_QUEUE, DEAD_QUEUE):
            declared = channel.queue_declare(queue=name, passive=True)
            depths[name] = declared.method.message_count
        return depths
    finally:
        if connection is not None and connection.is_open:
            try:
                connection.close()
            except Exception:
                pass
