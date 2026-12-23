import re

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email

MAX_LENGTHS = {"name": 120, "email": 254, "subject": 160, "message": 4000, "company": 120}


class ContactValidationError(Exception):
    def __init__(self, fields):
        super().__init__("Invalid contact payload")
        self.fields = fields


def _text(payload, key, required=False, default=""):
    value = payload.get(key, default)
    if value is None:
        value = default
    if not isinstance(value, str):
        raise KeyError(f"{key} must be a string")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{key} is required")
    if len(value) > MAX_LENGTHS[key]:
        raise ValueError(f"{key} is too long (max {MAX_LENGTHS[key]} characters)")
    if "\x00" in value:
        raise ValueError(f"{key} contains a null byte")
    return value


def validate_contact_payload(payload):
    """Validate and normalise a contact message dict.

    Raises ContactValidationError(fields) with a list of human-readable errors.
    """
    errors = []
    if not isinstance(payload, dict):
        raise ContactValidationError(["payload must be a JSON object"])

    cleaned = {}
    for key, required in (("name", True), ("email", True), ("subject", False), ("message", True), ("company", False)):
        try:
            cleaned[key] = _text(payload, key, required=required)
        except (KeyError, ValueError) as exc:
            cleaned[key] = ""
            errors.append(str(exc))

    if cleaned["name"] and len(cleaned["name"]) < 2:
        errors.append("name is too short (min 2 characters)")

    if cleaned["email"]:
        try:
            validate_email(cleaned["email"])
        except DjangoValidationError:
            errors.append("email is not a valid address")

    if cleaned["message"] and len(cleaned["message"]) < 10:
        errors.append("message is too short (min 10 characters)")

    # Basic spam pattern guard: reject strings that are only URLs/links.
    if cleaned["message"] and re.fullmatch(r"(?:https?://\S+\s*)+", cleaned["message"], flags=re.I):
        errors.append("message looks like spam")

    if errors:
        raise ContactValidationError(errors)
    return cleaned
