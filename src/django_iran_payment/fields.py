"""Custom Django model fields for encrypted database storage."""

from __future__ import annotations

from typing import Any

from django.db import models

from .crypto import decrypt_json, encrypt_json


class EncryptedJSONField(models.TextField):
    """Store a dictionary encrypted at rest in the database using MultiFernet."""

    description = "Encrypted JSON dictionary stored as authenticated ciphertext."

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("blank", True)
        kwargs.setdefault("default", dict)
        super().__init__(*args, **kwargs)

    def deconstruct(self) -> tuple[str, str, list[Any], dict[str, Any]]:
        name, path, args, kwargs = super().deconstruct()
        kwargs.setdefault("default", dict)
        return name, path, args, kwargs

    def from_db_value(self, value: Any, expression: Any, connection: Any) -> dict[str, Any]:
        if value is None or value == "":
            return {}
        return decrypt_json(value)

    def to_python(self, value: Any) -> dict[str, Any]:
        if value is None or value == "":
            return {}
        if isinstance(value, dict):
            return dict(value)
        return decrypt_json(value)

    def get_prep_value(self, value: Any) -> str:
        if value is None or value == "" or value == {}:
            return ""
        if isinstance(value, dict):
            return encrypt_json(value)
        return encrypt_json(self.to_python(value))

    def value_to_string(self, obj: Any) -> str:
        value = self.value_from_object(obj)
        return self.get_prep_value(value)
