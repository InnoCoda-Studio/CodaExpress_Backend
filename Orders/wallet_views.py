from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import uuid
import requests
from django.conf import settings
from django.db import transaction
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import RiderWallet, WalletTransaction

PAYSTACK_INIT_URL = "https://api.paystack.co/transaction/initialize"
PAYSTACK_VERIFY_URL = "https://api.paystack.co/transaction/verify"
MIN_TOPUP_NGN = Decimal("100.00")


def _paystack_headers():
    return {
        "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
        "Content-Type": "application/json",
    }


def _serialize_transaction(txn: WalletTransaction) -> dict:
    return {
        "id": txn.id,
        "tx_type": txn.tx_type,
        "status": txn.status,
        "amount": str(txn.amount),
        "balance_before": str(txn.balance_before),
        "balance_after": str(txn.balance_after),
        "reference": txn.reference,
        "order_id": txn.order_id,
        "description": txn.description,
        "created_at": txn.created_at.isoformat(),
    }


class RiderWalletDetailView(APIView):
    """GET wallet balance, float rules, commission rate, and recent transactions."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        wallet, _ = RiderWallet.objects.get_or_create(rider=request.user)
        txns = wallet.transactions.all()[:25]

        return Response(
            {
                "balance": str(wallet.balance),
                "minimum_float": str(wallet.minimum_float),
                "commission_rate": str(wallet.commission_rate),
                "commission_percent": int(
                    (wallet.commission_rate * Decimal("100")).quantize(Decimal("1"))
                ),
                "is_frozen": wallet.is_frozen,
                "can_accept_orders": (not wallet.is_frozen)
                and (wallet.balance >= wallet.minimum_float),
                "updated_at": wallet.updated_at.isoformat(),
                "transactions": [_serialize_transaction(t) for t in txns],
            },
            status=status.HTTP_200_OK,
        )


class InitializeWalletTopupView(APIView):
    """POST initialize a Paystack top-up for the authenticated rider's wallet."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        if not settings.PAYSTACK_SECRET_KEY:
            return Response(
                {"error": "Payment gateway is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        raw_amount = request.data.get("amount")
        try:
            amount_ngn = Decimal(str(raw_amount)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        except (InvalidOperation, TypeError, ValueError):
            return Response(
                {"error": "Enter a valid top-up amount in NGN."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if amount_ngn < MIN_TOPUP_NGN:
            return Response(
                {"error": f"Minimum top-up amount is ₦{MIN_TOPUP_NGN:,.2f}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        amount_kobo = int((amount_ngn * Decimal("100")).to_integral_value())
        reference = f"CXW-{request.user.id}-{uuid.uuid4().hex[:12].upper()}"
        payer_email = (
            getattr(request.user, "email", None)
            or f"rider-{request.user.id}@codaexpress.app"
        )

        wallet, _ = RiderWallet.objects.get_or_create(rider=request.user)

        txn = WalletTransaction.objects.create(
            wallet=wallet,
            tx_type=WalletTransaction.TxType.TOPUP,
            status=WalletTransaction.Status.PENDING,
            amount=amount_ngn,
            balance_before=wallet.balance,
            balance_after=wallet.balance,
            reference=reference,
            description=f"Paystack wallet top-up of ₦{amount_ngn:,.2f}",
        )

        payload = {
            "email": payer_email,
            "amount": amount_kobo,
            "reference": reference,
            "currency": "NGN",
            "metadata": {
                "rider_id": request.user.id,
                "wallet_id": wallet.id,
                "transaction_id": txn.id,
                "purpose": "rider_wallet_topup",
            },
        }

        try:
            resp = requests.post(
                PAYSTACK_INIT_URL,
                json=payload,
                headers=_paystack_headers(),
                timeout=20,
            )
            body = resp.json()
        except requests.RequestException:
            txn.status = WalletTransaction.Status.FAILED
            txn.save(update_fields=["status"])
            return Response(
                {"error": "Unable to reach Paystack right now. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if resp.status_code not in (200, 201) or not body.get("status"):
            txn.status = WalletTransaction.Status.FAILED
            txn.save(update_fields=["status"])
            return Response(
                {
                    "error": body.get("message")
                    or "Could not initialize payment with Paystack."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = body.get("data") or {}
        return Response(
            {
                "reference": reference,
                "amount": str(amount_ngn),
                "amount_kobo": amount_kobo,
                "authorization_url": data.get("authorization_url"),
                "access_code": data.get("access_code"),
                "transaction": _serialize_transaction(txn),
            },
            status=status.HTTP_200_OK,
        )


class VerifyWalletTopupView(APIView):
    """POST verify a Paystack reference and atomically credit RiderWallet once."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        reference = (request.data.get("reference") or "").strip()
        if not reference:
            return Response(
                {"error": "Payment reference is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not settings.PAYSTACK_SECRET_KEY:
            return Response(
                {"error": "Payment gateway is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            resp = requests.get(
                f"{PAYSTACK_VERIFY_URL}/{reference}",
                headers=_paystack_headers(),
                timeout=20,
            )
            body = resp.json()
        except requests.RequestException:
            return Response(
                {"error": "Unable to verify payment with Paystack right now."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        data = body.get("data") or {}
        gateway_status = data.get("status")

        if resp.status_code != 200 or not body.get("status") or gateway_status != "success":
            with transaction.atomic():
                txn = (
                    WalletTransaction.objects.select_for_update()
                    .filter(reference=reference, wallet__rider=request.user)
                    .first()
                )
                if txn and txn.status == WalletTransaction.Status.PENDING:
                    txn.status = WalletTransaction.Status.FAILED
                    txn.save(update_fields=["status"])

            return Response(
                {
                    "verified": False,
                    "status": gateway_status or "failed",
                    "error": data.get("gateway_response")
                    or body.get("message")
                    or "Payment was not successful.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        paid_kobo = Decimal(str(data.get("amount", 0)))
        paid_ngn = (paid_kobo / Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        with transaction.atomic():
            wallet, _ = RiderWallet.objects.select_for_update().get_or_create(
                rider=request.user
            )

            txn = (
                WalletTransaction.objects.select_for_update()
                .filter(reference=reference)
                .first()
            )

            # Ensure ownership if a pending transaction already exists for this reference
            if txn and txn.wallet.rider_id != request.user.id:
                return Response(
                    {"error": "This payment reference belongs to another account."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            # Idempotency guard: never double-credit an already succeeded reference
            if txn and txn.status == WalletTransaction.Status.SUCCESS:
                return Response(
                    {
                        "verified": True,
                        "already_credited": True,
                        "credited_amount": str(txn.amount),
                        "balance": str(wallet.balance),
                        "transaction": _serialize_transaction(txn),
                    },
                    status=status.HTTP_200_OK,
                )

            expected_amount = txn.amount if txn else paid_ngn
            if paid_ngn < expected_amount:
                if txn:
                    txn.status = WalletTransaction.Status.FAILED
                    txn.save(update_fields=["status"])
                return Response(
                    {"error": "Paid amount is less than expected top-up amount."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            before = wallet.balance
            after = (before + expected_amount).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            wallet.balance = after
            wallet.save(update_fields=["balance", "updated_at"])

            if txn:
                txn.status = WalletTransaction.Status.SUCCESS
                txn.amount = expected_amount
                txn.balance_before = before
                txn.balance_after = after
                txn.save(
                    update_fields=[
                        "status",
                        "amount",
                        "balance_before",
                        "balance_after",
                    ]
                )
            else:
                txn = WalletTransaction.objects.create(
                    wallet=wallet,
                    tx_type=WalletTransaction.TxType.TOPUP,
                    status=WalletTransaction.Status.SUCCESS,
                    amount=expected_amount,
                    balance_before=before,
                    balance_after=after,
                    reference=reference,
                    description=f"Paystack wallet top-up of ₦{expected_amount:,.2f}",
                )

        return Response(
            {
                "verified": True,
                "already_credited": False,
                "credited_amount": str(txn.amount),
                "balance": str(wallet.balance),
                "transaction": _serialize_transaction(txn),
            },
            status=status.HTTP_200_OK,
        )

class SetPreferredTopupMethodView(APIView):
    """POST save or update the rider's preferred top-up method."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        method = (request.data.get("method") or "").strip().upper()
        valid_methods = {choice[0] for choice in RiderWallet.TopupMethod.choices}

        if method not in valid_methods:
            return Response(
                {"error": "Invalid top-up method. Choose OPAY, TRANSFER, or BANK_CONNECT."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        wallet, _ = RiderWallet.objects.get_or_create(rider=request.user)
        wallet.preferred_topup_method = method
        wallet.save(update_fields=["preferred_topup_method", "updated_at"])

        return Response(
            {
                "preferred_topup_method": wallet.preferred_topup_method,
            },
            status=status.HTTP_200_OK,
        )