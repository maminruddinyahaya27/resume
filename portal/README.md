# Resume portal — contact backend with RabbitMQ

The static resume site lives at the repo root (`index.html`). This folder is the
optional backend behind its contact form: the form POSTs to the API, the API
publishes the message to RabbitMQ, and a worker consumes it, stores it and makes
it visible in a Django admin inbox.

```
browser ──POST /api/contact/──► api (Django + gunicorn :8001)
                                     │ publish (confirm, persistent)
                                     ▼
                            RabbitMQ ──► resume.contact.new
                                              │
                                        worker (manage.py consume_contact)
                                              │ store
                                              ▼
                                       SQLite (/data) ── Django admin /admin/
```

## Queue topology

| Name | Type | Purpose |
|---|---|---|
| exchange `resume.contact` | direct, durable | entry point for all portal messages |
| `resume.contact.new` (key `contact.new`) | durable queue | main work queue; dead-letters rejects to `resume.contact.dead` |
| `resume.contact.retry` (key `contact.retry`) | durable queue, `x-message-ttl = RETRY_DELAY_MS` | delayed retry: after TTL it dead-letters back to `contact.new` |
| `resume.contact.dead` (key `contact.dead`) | durable queue | messages that failed validation or exhausted `MAX_RETRIES` |

Delivery guarantees: persistent messages (`delivery_mode=2`), publisher
confirms (`mandatory=True`), manual acks with `prefetch_count=1`, worker
idempotency by `message_id` (unique), and failed messages are kept in the dead
queue plus a `ContactMessage(status="failed")` row.

## Run it

```bash
cd portal
cp .env.example .env        # then edit secrets
docker compose up --build -d
docker compose ps
```

- API: `http://localhost:8001/` (`/api/health/`, `/api/contact/`, `/api/contact/<id>/`)
- Admin inbox: `http://localhost:8001/admin/` (uses `ADMIN_USERNAME` / `ADMIN_PASSWORD` from `.env`)
- RabbitMQ management UI: `http://localhost:15672/` (uses `RABBITMQ_USER` / `RABBITMQ_PASS`)

Logs / lifecycle:

```bash
docker compose logs -f api worker rabbitmq
docker compose down          # keep volumes (queues + DB)
docker compose down -v       # wipe queues and stored messages
```

Smoke test:

```bash
curl -s http://localhost:8001/api/health/ | python3 -m json.tool

curl -s -X POST http://localhost:8001/api/contact/ \
  -H 'Content-Type: application/json' \
  -d '{"name":"Amin","email":"amin@example.com","subject":"Hello","message":"This is a test enquiry from curl."}'
# -> 202 {"id":"...","status":"queued","message":"..."}
# then poll:
curl -s http://localhost:8001/api/contact/<id>/
# -> {"status":"processed", ...}
```

## API

| Method | Path | Notes |
|---|---|---|
| `POST` | `/api/contact/` | JSON `{name, email, subject?, message, company?, website?}`. `website` is a honeypot. Returns `202` with `id`; `400` on validation errors; `429` when rate-limited per IP; `503` if RabbitMQ is unreachable. |
| `GET` | `/api/contact/<uuid>/` | `{"status": "queued"}` until the worker stores it, then `processed` or `failed`. |
| `GET` | `/api/health/` | Database + broker check with queue depths; `503` when degraded. |
| `GET` | `/admin/` | Read-only Django admin inbox of processed and dead-lettered messages. |

CORS is restricted to `CORS_ALLOWED_ORIGINS` (defaults include the GitHub Pages
site and local preview origins). Rate limiting is per IP via Django's cache
(locmem — per API worker process; swap in Redis for multi-instance deployment).

## Wiring the static site

`index.html` sends the form to `window.RESUME_PORTAL_API` if set, otherwise to
`<page-host>:8001` on localhost/127.0.0.1. When no backend is reachable it
falls back to opening the visitor's email client with the message pre-filled,
so the published GitHub Pages site keeps working without a server.

To point the live Pages site at a public deployment, host the stack behind
HTTPS and add before the main script in `index.html`:

```html
<script>window.RESUME_PORTAL_API = "https://portal.example.com";</script>
```

and add that origin to `CORS_ALLOWED_ORIGINS` in `portal/.env`.

## Tests

```bash
docker compose run --rm api python manage.py test contact
```

## Production notes

- Terminate TLS in front of the API (Caddy/Nginx) — the static site is HTTPS.
- `AMQP_URL` is the in-network address (`rabbitmq:5672`); use a dedicated
  RabbitMQ user, keep the management port 15672 firewalled.
- SQLite is fine for a personal inbox; swap `DATABASES` for Postgres if needed.
- `RETRY_DELAY_MS` is a queue argument: changing it after the retry queue exists
  needs `docker compose down -v` (or deleting `resume.contact.retry`).
