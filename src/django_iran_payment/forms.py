"""Schema-driven Django Admin forms for database-encrypted gateway configuration."""

from __future__ import annotations

from typing import Any

from django import forms
from django.core.exceptions import ValidationError

from .crypto import mask_secret
from .models import PaymentGatewayConfig
from .providers.base import ProviderField
from .providers.registry import get_provider


class MaskedSecretInput(forms.PasswordInput):
    """Password input that never re-emits stored plaintext secrets into HTML."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("render_value", False)
        super().__init__(*args, **kwargs)


class PaymentGatewayConfigAdminForm(forms.ModelForm):
    """Dynamic admin form building typed, secret-masked fields from the provider schema."""

    class Meta:
        model = PaymentGatewayConfig
        fields = (
            "provider",
            "slug",
            "title",
            "payment_type",
            "is_active",
            "is_default",
            "sort_order",
            "tax_rate_basis_points",
            "min_amount",
            "max_amount",
            "currency",
        )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._dynamic_fields: list[tuple[ProviderField, str, str | None]] = []

        provider_code = (
            self.data.get("provider")
            or self.initial.get("provider")
            or getattr(self.instance, "provider", "")
        )
        provider = get_provider(provider_code) if provider_code else None
        existing_config = self.instance.get_config() if self.instance and self.instance.pk else {}

        if provider is None:
            return

        for field_def in provider.config_schema:
            form_field_name = f"cfg_{field_def.name}"
            clear_field_name: str | None = None
            current_value = existing_config.get(field_def.name, field_def.default)

            self.fields[form_field_name] = self._build_form_field(field_def, current_value)
            if field_def.secret and current_value:
                clear_field_name = f"cfg_clear_{field_def.name}"
                self.fields[clear_field_name] = forms.BooleanField(
                    label=f"پاک کردن مقدار فعلی ({field_def.label})",
                    required=False,
                )
            self._dynamic_fields.append((field_def, form_field_name, clear_field_name))

    @staticmethod
    def _build_form_field(field_def: ProviderField, current_value: Any) -> forms.Field:
        help_text = field_def.help_text
        if field_def.secret:
            has_value = bool(current_value)
            placeholder = (
                f"{mask_secret(current_value)} (ثبت‌شده؛ برای حفظ مقدار فعلی خالی بگذارید)"
                if has_value
                else "مقدار محرمانه را وارد کنید"
            )
            if has_value:
                extra = f"مقدار فعلی: {mask_secret(current_value)} — در صورت خالی گذاشتن، مقدار فعلی حفظ می‌شود."
                help_text = f"{help_text} | {extra}".strip(" |")
            return forms.CharField(
                label=field_def.label,
                required=False,
                help_text=help_text,
                widget=MaskedSecretInput(
                    attrs={
                        "placeholder": placeholder,
                        "autocomplete": "new-password",
                        "class": "vTextField",
                    }
                ),
            )

        if field_def.field_type == "bool":
            return forms.BooleanField(
                label=field_def.label,
                required=False,
                initial=bool(current_value),
                help_text=help_text,
            )
        if field_def.field_type == "int":
            return forms.IntegerField(
                label=field_def.label,
                required=False,
                initial=current_value if current_value != "" else field_def.default,
                help_text=help_text,
            )
        if field_def.field_type == "textarea":
            return forms.CharField(
                label=field_def.label,
                required=False,
                initial=current_value or "",
                help_text=help_text,
                widget=forms.Textarea(attrs={"rows": 3, "class": "vLargeTextField"}),
            )
        if field_def.field_type == "choice":
            return forms.ChoiceField(
                label=field_def.label,
                required=False,
                choices=field_def.choices,
                initial=current_value or field_def.default,
                help_text=help_text,
            )
        return forms.CharField(
            label=field_def.label,
            required=False,
            initial=current_value or "",
            help_text=help_text,
            widget=forms.TextInput(attrs={"class": "vTextField"}),
        )

    @property
    def dynamic_field_names(self) -> list[str]:
        names: list[str] = []
        for _field_def, form_field_name, clear_field_name in self._dynamic_fields:
            names.append(form_field_name)
            if clear_field_name:
                names.append(clear_field_name)
        return names

    def clean(self) -> dict[str, Any]:
        cleaned_data = super().clean()
        provider_code = cleaned_data.get("provider")
        provider = get_provider(provider_code) if provider_code else None
        if provider is None:
            return cleaned_data

        existing_config = self.instance.get_config() if self.instance and self.instance.pk else {}
        merged: dict[str, Any] = dict(existing_config)

        for field_def, form_field_name, clear_field_name in self._dynamic_fields:
            submitted = cleaned_data.get(form_field_name)
            if field_def.secret:
                if clear_field_name and cleaned_data.get(clear_field_name):
                    merged[field_def.name] = ""
                elif submitted:
                    merged[field_def.name] = submitted
            else:
                merged[field_def.name] = submitted

        is_active = bool(cleaned_data.get("is_active"))
        self._dynamic_config_failed = False
        try:
            validated_config = provider.validate_config(merged, require_complete=is_active)
        except ValidationError as exc:
            self._dynamic_config_failed = True
            error_dict = exc.message_dict if hasattr(exc, "message_dict") else {"__all__": exc.messages}
            for key, messages in error_dict.items():
                target = f"cfg_{key}" if f"cfg_{key}" in self.fields else None
                for msg in messages:
                    self.add_error(target, msg)
            return cleaned_data

        self._validated_provider_config = validated_config
        self.instance.set_config(validated_config)
        return cleaned_data

    def _post_clean(self) -> None:
        if getattr(self, "_dynamic_config_failed", False):
            # Model.clean() would re-raise provider config errors under non-form keys;
            # skip redundant model-level clean since errors are already mapped to cfg_* fields.
            return
        super()._post_clean()

    def save(self, commit: bool = True) -> PaymentGatewayConfig:
        instance = super().save(commit=False)
        if hasattr(self, "_validated_provider_config"):
            instance.set_config(self._validated_provider_config)
        if commit:
            instance.save()
        return instance
