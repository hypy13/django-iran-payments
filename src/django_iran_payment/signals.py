"""Django signals emitted during the payment transaction lifecycle."""

from django.dispatch import Signal

# Sent after a payment transaction is initiated with its provider.
# Provides: transaction, initiation_result
payment_initiated = Signal()

# Sent when a buyer submits a Card-to-Card transfer receipt for review.
# Provides: transaction, receipt
payment_receipt_submitted = Signal()

# Sent when a payment is verified by a gateway or approved by staff.
# Provides: transaction
payment_succeeded = Signal()

# Sent when a payment fails verification, initiation, or is permanently rejected.
# Provides: transaction, reason
payment_failed = Signal()

# Sent when the user cancels payment at the gateway.
# Provides: transaction
payment_cancelled = Signal()

# Sent when a payment is refunded.
# Provides: transaction, refund_result
payment_refunded = Signal()
