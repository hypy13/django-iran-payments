# Changelog

## 0.1.0 (2026-12-17)
- Initial release of `django-iran-payment`.
- Extensible `BasePaymentProvider` strategy + `ProviderRegistry` with Python `entry_points` and `IRAN_PAYMENT["EXTRA_PROVIDERS"]`.
- Built-in providers: `card_to_card` (active by default), `zibal` (inactive by default), `zarinpal` (inactive by default).
- Database-encrypted gateway credential storage (`EncryptedJSONField` backed by `MultiFernet`) and schema-driven Django Admin with write-only masked secret inputs.
- Immutable `PaymentTransaction` + append-only `PaymentTransactionEvent` audit log + `CardToCardReceipt` review workflow.
- Generic `GenericForeignKey` (`payable_object`), `PayableModelMixin`, and Django signals for loose coupling with any outer Django project.
