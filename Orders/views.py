from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
import math
import random

from django.db import transaction
from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from authentication.models import RiderProfile
from .models import (
    Order,
    OrderMessage,
    RiderWallet,
    settle_completed_order_commission,
)
from .serializers import OrderMessageSerializer, OrderSerializer

ACTIVE_RIDER_STATUSES = [
    "ACCEPTED",
    "ASSIGNED",
    "ARRIVED",
    "ARRIVED_PICKUP",
    "PICKED_UP",
    "IN_TRANSIT",
    "ARRIVED_DROPOFF",
]

VEHICLE_PRICING = {
    Order.VehicleRequirement.BICYCLE: {
        "base": Decimal("500"),
        "per_km": Decimal("180"),
    },
    Order.VehicleRequirement.MOTORCYCLE: {
        "base": Decimal("800"),
        "per_km": Decimal("260"),
    },
    Order.VehicleRequirement.CAR: {
        "base": Decimal("1500"),
        "per_km": Decimal("420"),
    },
}


def _round_coord(val):
    if val is None or val == "":
        return None
    try:
        return Decimal(str(round(float(val), 6)))
    except (TypeError, ValueError):
        return None


def _haversine_km(lat1, lon1, lat2, lon2):
    if None in (lat1, lon1, lat2, lon2):
        return None
    try:
        f_lat1, f_lon1, f_lat2, f_lon2 = (
            float(lat1),
            float(lon1),
            float(lat2),
            float(lon2),
        )
    except (TypeError, ValueError):
        return None
    if 0.0 in (f_lat1, f_lon1, f_lat2, f_lon2):
        return None

    earth_radius_km = 6371.0
    d_lat = math.radians(f_lat2 - f_lat1)
    d_lon = math.radians(f_lon2 - f_lon1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(f_lat1))
        * math.cos(math.radians(f_lat2))
        * math.sin(d_lon / 2) ** 2
    )
    return round(2 * earth_radius_km * math.asin(math.sqrt(a)), 2)


def calculate_fair_fare(distance_km, vehicle_type):
    km = max(Decimal("1.0"), Decimal(str(distance_km or "1.0")))
    tier = VEHICLE_PRICING.get(
        str(vehicle_type or "").upper(),
        VEHICLE_PRICING[Order.VehicleRequirement.MOTORCYCLE],
    )
    raw_fare = tier["base"] + (km * tier["per_km"])
    return (
        (raw_fare / Decimal("50")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        * Decimal("50")
    )

class CreateOrderView(generics.CreateAPIView):
    """Customer endpoint to book a new delivery run with vehicle tier"""

    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        pin = f"{random.randint(1000, 9999)}"
        data = serializer.validated_data

        pickup_lat = _round_coord(data.get("pickup_latitude"))
        pickup_lng = _round_coord(data.get("pickup_longitude"))
        dropoff_lat = _round_coord(data.get("dropoff_latitude"))
        dropoff_lng = _round_coord(data.get("dropoff_longitude"))

        vehicle_val = (
            data.get("required_vehicle") or Order.VehicleRequirement.MOTORCYCLE
        )
        computed_km = _haversine_km(
            pickup_lat, pickup_lng, dropoff_lat, dropoff_lng
        )

        raw_dist = data.get("distance")
        numeric_dist = None
        if raw_dist is not None:
            cleaned = "".join(
                ch for ch in str(raw_dist) if ch.isdigit() or ch == "."
            )
            if cleaned:
                try:
                    numeric_dist = Decimal(cleaned)
                except Exception:
                    numeric_dist = None

        if not numeric_dist or numeric_dist <= Decimal("0"):
            numeric_dist = Decimal(
                str(computed_km if computed_km and computed_km > 0 else 2.5)
            )

        distance_str = f"{numeric_dist:.1f} km"
        computed_fare = calculate_fair_fare(numeric_dist, vehicle_val)
        provided_fare = data.get("base_earnings")
        fair_fare = (
            Decimal(str(provided_fare))
            if provided_fare and Decimal(str(provided_fare)) >= computed_fare
            else computed_fare
        )

        serializer.save(
            customer=self.request.user,
            status=Order.Status.PENDING,
            dropoff_pin=pin,
            distance=distance_str,
            base_earnings=fair_fare,
            pickup_latitude=pickup_lat,
            pickup_longitude=pickup_lng,
            dropoff_latitude=dropoff_lat,
            dropoff_longitude=dropoff_lng,
        )

class CustomerOrderListView(generics.ListAPIView):
    """Customer endpoint to view all their booked deliveries"""

    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Order.objects.filter(customer=self.request.user).order_by(
            "-created_at"
        )


class AvailableOrdersListView(generics.ListAPIView):
    """Rider endpoint: filters pending orders based on rider vehicle type"""

    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user

        rider_vehicle = Order.VehicleRequirement.MOTORCYCLE
        if hasattr(user, "rider_profile") and user.rider_profile:
            rider_vehicle = user.rider_profile.vehicle_type

        queryset = Order.objects.filter(status=Order.Status.PENDING)

        if rider_vehicle == Order.VehicleRequirement.BICYCLE:
            queryset = queryset.filter(
                required_vehicle=Order.VehicleRequirement.BICYCLE
            )
        elif rider_vehicle == Order.VehicleRequirement.MOTORCYCLE:
            queryset = queryset.filter(
                required_vehicle__in=[
                    Order.VehicleRequirement.BICYCLE,
                    Order.VehicleRequirement.MOTORCYCLE,
                ]
            )

        return queryset.order_by("-created_at")


class AcceptOrderView(APIView):
    """Rider endpoint to claim an order with minimum wallet float guardrail"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        with transaction.atomic():
            try:
                order = Order.objects.select_for_update().get(pk=pk)
            except Order.DoesNotExist:
                return Response(
                    {"error": "Order not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            wallet, _ = RiderWallet.objects.select_for_update().get_or_create(
                rider=request.user
            )

            if wallet.is_frozen:
                return Response(
                    {
                        "error": "Your rider wallet is frozen. Please contact support."
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            if wallet.balance < wallet.minimum_float:
                return Response(
                    {
                        "error": (
                            f"Insufficient wallet float. Maintain at least "
                            f"₦{wallet.minimum_float:,.2f} to accept orders."
                        ),
                        "code": "INSUFFICIENT_WALLET_FLOAT",
                        "balance": str(wallet.balance),
                        "minimum_float": str(wallet.minimum_float),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if order.status != Order.Status.PENDING or order.rider_id is not None:
                return Response(
                    {"error": "Order has already been taken or cancelled."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            order.rider = request.user
            order.status = Order.Status.ACCEPTED
            order.accepted_at = timezone.now()
            order.save(update_fields=["rider", "status", "accepted_at"])

        return Response(
            {
                "message": "Order accepted successfully!",
                "order": OrderSerializer(order).data,
            }
        )

class UpdateOrderStatusView(APIView):
    """Endpoint for polling order status (GET), cancelling, and rider progress updates (PATCH)"""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        try:
            order = Order.objects.select_related("rider", "customer").get(pk=pk)
            if (
                order.customer != request.user
                and order.rider != request.user
                and not request.user.is_staff
            ):
                return Response(
                    {"error": "Unauthorized."}, status=status.HTTP_403_FORBIDDEN
                )

            customer_data = None
            if order.customer:
                customer_full = (
                    f"{order.customer.first_name or ''} {order.customer.last_name or ''}".strip()
                    or order.customer.get_full_name()
                    or order.customer.username
                )
                customer_data = {
                    "id": order.customer.id,
                    "full_name": customer_full,
                    "phone_number": getattr(order.customer, "phone_number", "") or "",
                }

            customer_data = None
            if order.customer:
                cust = order.customer
                cust_profile = getattr(cust, "customer_profile", None) or getattr(cust, "profile", None)
                customer_full = (
                    f"{getattr(cust, 'first_name', '') or ''} {getattr(cust, 'last_name', '') or ''}".strip()
                    or (cust.get_full_name() if hasattr(cust, "get_full_name") else "")
                    or getattr(cust, "username", "")
                    or getattr(cust, "email", "")
                    or order.pickup_contact_name
                    or "Customer"
                )
                customer_phone = (
                    getattr(cust, "phone_number", "")
                    or getattr(cust, "phone", "")
                    or (getattr(cust_profile, "phone_number", "") if cust_profile else "")
                    or (getattr(cust_profile, "phone", "") if cust_profile else "")
                    or order.pickup_contact_phone
                    or ""
                )
                customer_data = {
                    "id": cust.id,
                    "full_name": customer_full,
                    "phone_number": customer_phone,
                    "email": getattr(cust, "email", "") or "",
                }


            rider_data = None
            if order.rider:
                rp = getattr(order.rider, "rider_profile", None)
                avatar_url = None
                vehicle_photo_url = None
                if rp:
                    raw_avatar = getattr(
                        rp, "profile_picture", None
                    ) or getattr(rp, "avatar", None)
                    if raw_avatar and hasattr(raw_avatar, "url"):
                        avatar_url = request.build_absolute_uri(raw_avatar.url)
                    raw_veh = getattr(rp, "vehicle_photo", None) or getattr(
                        rp, "vehicle_image", None
                    )
                    if raw_veh and hasattr(raw_veh, "url"):
                        vehicle_photo_url = request.build_absolute_uri(raw_veh.url)

                rider_phone = (
                    getattr(order.rider, "phone_number", "")
                    or (getattr(rp, "phone_number", "") if rp else "")
                    or ""
                )

                rider_data = {
                    "full_name": order.rider.get_full_name()
                    or order.rider.username,
                    "phone_number": rider_phone,
                    "avatar": avatar_url,
                    "rating": str(getattr(rp, "rating", "5.0")) if rp else "5.0",
                    "total_trips": getattr(rp, "completed_trips", 0)
                    if rp
                    else 0,
                    "vehicle_type": (
                        getattr(rp, "vehicle_type", "") or "MOTORCYCLE"
                    ).upper()
                    if rp
                    else "MOTORCYCLE",
                    "vehicle_model": (
                        " ".join(
                            filter(
                                None,
                                [
                                    getattr(rp, "vehicle_make", ""),
                                    getattr(rp, "vehicle_model", ""),
                                ],
                            )
                        )
                        if rp
                        else ""
                    ),
                    "vehicle_photo": vehicle_photo_url,
                    "plate_number": getattr(rp, "plate_number", "")
                    if rp
                    else "",
                    "latitude": (
                        float(rp.current_latitude)
                        if rp and rp.current_latitude is not None
                        else None
                    ),
                    "longitude": (
                        float(rp.current_longitude)
                        if rp and rp.current_longitude is not None
                        else None
                    ),
                    "bank_name": getattr(rp, "bank_name", "") if rp else "",
                    "account_number": getattr(rp, "account_number", "")
                    if rp
                    else "",
                    "account_name": getattr(rp, "account_name", "")
                    if rp
                    else "",
                }

            return Response(
                {
                    "status": order.status,
                    "order": OrderSerializer(order).data,
                    "customer": customer_data,
                    "rider": rider_data,
                }
            )
        except Order.DoesNotExist:
            return Response(
                {"error": "Order not found."}, status=status.HTTP_404_NOT_FOUND
            )

    def patch(self, request, pk):
        new_status = request.data.get("status")
        entered_pin = request.data.get("dropoff_pin")
        action = str(request.data.get("action") or "").upper()
        reason = str(
            request.data.get("cancel_reason") or request.data.get("reason") or ""
        ).strip()

        with transaction.atomic():
            if action == "REQUEST_CANCELLATION" or bool(
                request.data.get("cancellation_requested")
            ):
                order = (
                    Order.objects.select_for_update()
                    .filter(pk=pk, rider=request.user)
                    .first()
                )
                if not order:
                    return Response(
                        {"error": "Order not found or unauthorized."},
                        status=status.HTTP_404_NOT_FOUND,
                    )
                if order.status in [
                    Order.Status.COMPLETED,
                    Order.Status.CANCELLED,
                ]:
                    return Response(
                        {"error": "Order is already closed."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                update_fields = []
                if hasattr(order, "cancellation_requested"):
                    order.cancellation_requested = True
                    update_fields.append("cancellation_requested")
                if reason and hasattr(order, "cancel_reason"):
                    order.cancel_reason = reason
                    update_fields.append("cancel_reason")
                if update_fields:
                    order.save(update_fields=update_fields)

                OrderMessage.objects.create(
                    order=order,
                    sender=request.user,
                    message_text=(
                        f"Rider requested cancellation"
                        f"{f' ({reason})' if reason else ''}. Please confirm if you approve."
                    ),
                )

                return Response(
                    {
                        "message": "Cancellation request sent to customer for approval.",
                        "cancellation_requested": True,
                        "order": OrderSerializer(order).data,
                    }
                )

            if new_status == Order.Status.CANCELLED:
                order = Order.objects.select_for_update().filter(pk=pk).first()
                if not order:
                    return Response(
                        {"error": "Order not found."},
                        status=status.HTTP_404_NOT_FOUND,
                    )
                if order.customer != request.user and order.rider != request.user:
                    return Response(
                        {"error": "Unauthorized."},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                if order.status not in [
                    Order.Status.PENDING,
                    Order.Status.ACCEPTED,
                ]:
                    return Response(
                        {
                            "error": "Order cannot be cancelled directly after pickup without customer approval."
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                order.status = Order.Status.CANCELLED
                if reason and hasattr(order, "cancel_reason"):
                    order.cancel_reason = reason
                    order.save(update_fields=["status", "cancel_reason"])
                else:
                    order.save(update_fields=["status"])
                return Response(
                    {
                        "message": "Order cancelled.",
                        "status": order.status,
                        "order": OrderSerializer(order).data,
                    }
                )

            try:
                order = Order.objects.select_for_update().get(
                    pk=pk, rider=request.user
                )
            except Order.DoesNotExist:
                return Response(
                    {"error": "Order not found or unauthorized."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            if new_status == Order.Status.IN_TRANSIT:
                order.status = Order.Status.IN_TRANSIT
                order.in_transit_at = timezone.now()
                order.save(update_fields=["status", "in_transit_at"])
                return Response(
                    {
                        "message": "Order is now in transit.",
                        "order": OrderSerializer(order).data,
                    }
                )

            if new_status == Order.Status.ARRIVED_DROPOFF:
                order.status = Order.Status.ARRIVED_DROPOFF
                order.arrived_at_dropoff_at = timezone.now()
                order.save(update_fields=["status", "arrived_at_dropoff_at"])
                return Response(
                    {
                        "message": "Arrival logged at drop-off. 5-minute grace period active.",
                        "order": OrderSerializer(order).data,
                    }
                )

            if new_status == Order.Status.COMPLETED:
                valid_pin = bool(
                    order.dropoff_pin
                    and entered_pin
                    and str(entered_pin).strip()
                    == str(order.dropoff_pin).strip()
                )
                if not valid_pin:
                    return Response(
                        {"error": "Invalid 4-digit drop-off PIN."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if order.status != Order.Status.COMPLETED:
                    order.completed_at = timezone.now()
                    if order.final_earnings is None:
                        order.final_earnings = Decimal(
                            str(order.dynamic_earnings)
                        )
                    order.status = Order.Status.COMPLETED
                    order.save(
                        update_fields=[
                            "status",
                            "completed_at",
                            "final_earnings",
                        ]
                    )

                commission_txn = settle_completed_order_commission(order)
                wallet = RiderWallet.objects.filter(rider=request.user).first()
                commission = (
                    commission_txn.amount if commission_txn else Decimal("0.00")
                )

                return Response(
                    {
                        "message": "Delivery completed successfully!",
                        "final_payout": f"₦{order.final_earnings:,.0f}",
                        "commission_deducted": f"₦{commission}",
                        "new_wallet_balance": (
                            f"₦{wallet.balance:,.2f}" if wallet else "₦0.00"
                        ),
                        "order": OrderSerializer(order).data,
                    }
                )

            return Response(
                {"error": "Invalid status transition."},
                status=status.HTTP_400_BAD_REQUEST,
            )


class UpdateOrderFareView(APIView):
    """Customer endpoint to dynamically adjust offered fare while searching"""

    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, pk):
        try:
            order = Order.objects.get(pk=pk, customer=request.user)
            if order.status != Order.Status.PENDING:
                return Response(
                    {"error": "Cannot change fare after a rider has accepted."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            new_fare = request.data.get("base_earnings") or request.data.get(
                "fare"
            )
            if new_fare is None or Decimal(str(new_fare)) < Decimal("500"):
                return Response(
                    {"error": "Invalid fare amount."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            order.base_earnings = Decimal(str(new_fare))
            order.save(update_fields=["base_earnings"])
            return Response(
                {
                    "message": "Fare updated successfully.",
                    "order": OrderSerializer(order).data,
                }
            )
        except Order.DoesNotExist:
            return Response(
                {"error": "Order not found."}, status=status.HTTP_404_NOT_FOUND
            )


class OrderMessageListCreateView(generics.ListCreateAPIView):
    """Fetch messages or send a new message for a specific order"""

    serializer_class = OrderMessageSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _get_authorized_order(self):
        order = generics.get_object_or_404(Order, pk=self.kwargs["order_id"])
        user = self.request.user
        if (
            order.customer_id != user.id
            and order.rider_id != user.id
            and not user.is_staff
        ):
            raise permissions.PermissionDenied(
                "You are not part of this order."
            )
        return order

    def get_queryset(self):
        order = self._get_authorized_order()
        if self.request.query_params.get("mark_read") == "1":
            OrderMessage.objects.filter(order=order, is_read=False).exclude(
                sender=self.request.user
            ).update(is_read=True, read_at=timezone.now())
        return OrderMessage.objects.filter(order=order).order_by("created_at")

    def perform_create(self, serializer):
        order = self._get_authorized_order()
        serializer.save(sender=self.request.user, order=order)


@api_view(["PATCH", "POST"])
@permission_classes([IsAuthenticated])
def update_rider_location(request):
    lat = request.data.get("latitude", request.data.get("lat"))
    lng = request.data.get("longitude", request.data.get("lng"))

    if lat is None or lng is None:
        return Response(
            {"error": "latitude and longitude are required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        lat_val = float(lat)
        lng_val = float(lng)
    except (TypeError, ValueError):
        return Response(
            {"error": "Invalid latitude or longitude."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    rider_profile = getattr(request.user, "rider_profile", None)
    if not rider_profile:
        return Response(
            {"error": "Rider profile not found."},
            status=status.HTTP_404_NOT_FOUND,
        )

    now = timezone.now()
    rider_profile.current_latitude = Decimal(str(round(lat_val, 6)))
    rider_profile.current_longitude = Decimal(str(round(lng_val, 6)))
    rider_profile.location_updated_at = now

    update_fields = [
        "current_latitude",
        "current_longitude",
        "location_updated_at",
    ]
    if "is_available" in request.data:
        rider_profile.is_available = bool(request.data.get("is_available"))
        update_fields.append("is_available")

    rider_profile.save(update_fields=update_fields)

    return Response(
        {
            "message": "Rider location updated.",
            "latitude": float(rider_profile.current_latitude),
            "longitude": float(rider_profile.current_longitude),
            "location_updated_at": now.isoformat(),
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def nearby_riders(request):
    try:
        lat = float(request.query_params.get("lat", ""))
        lng = float(request.query_params.get("lng", ""))
    except (TypeError, ValueError):
        return Response({"riders": []})

    try:
        radius_km = float(request.query_params.get("radius_km", 15))
    except (TypeError, ValueError):
        radius_km = 15.0

    vehicle_filter = (
        (request.query_params.get("vehicle_type") or "").strip().upper()
    )
    freshness_cutoff = timezone.now() - timedelta(minutes=5)

    qs = RiderProfile.objects.filter(
        is_available=True,
        current_latitude__isnull=False,
        current_longitude__isnull=False,
    ).select_related("user")

    riders_payload = []
    for rider in qs:
        if (
            rider.location_updated_at
            and rider.location_updated_at < freshness_cutoff
        ):
            continue

        v_type = (
            rider.vehicle_type or Order.VehicleRequirement.MOTORCYCLE
        ).upper()
        if vehicle_filter and v_type != vehicle_filter:
            continue

        r_lat_f = float(rider.current_latitude)
        r_lng_f = float(rider.current_longitude)
        distance_km = _haversine_km(lat, lng, r_lat_f, r_lng_f)
        if distance_km > radius_km:
            continue

        full_name = (
            f"{rider.user.first_name} {rider.user.last_name}".strip()
            or rider.user.username
            or rider.user.phone_number
            or f"Rider #{rider.id}"
        )

        riders_payload.append(
            {
                "id": rider.id,
                "name": full_name,
                "vehicle_type": v_type,
                "latitude": r_lat_f,
                "longitude": r_lng_f,
                "heading": 0,
                "distance_km": round(distance_km, 2),
            }
        )

    riders_payload.sort(key=lambda r: r["distance_km"])
    return Response({"riders": riders_payload})


class MarkOrderMessagesReadView(APIView):
    """Mark messages sent by the other party on an order as read"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        order = generics.get_object_or_404(Order, pk=order_id)
        user = request.user
        if (
            order.customer_id != user.id
            and order.rider_id != user.id
            and not user.is_staff
        ):
            return Response(
                {"error": "Unauthorized."}, status=status.HTTP_403_FORBIDDEN
            )

        now = timezone.now()
        updated_count = (
            OrderMessage.objects.filter(order=order, is_read=False)
            .exclude(sender=user)
            .update(is_read=True, read_at=now)
        )
        return Response(
            {
                "marked_read": updated_count,
                "read_at": now.isoformat(),
            }
        )


class RiderActiveOrdersView(generics.ListAPIView):
    """Return orders currently assigned to the authenticated rider that are still active."""

    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        return Order.objects.filter(
            rider=user, status__in=ACTIVE_RIDER_STATUSES
        ).order_by("-accepted_at", "-created_at")


class RiderOrdersHistoryView(generics.ListAPIView):
    """Return all orders assigned to the authenticated rider (active, completed, cancelled)."""

    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        return Order.objects.filter(rider=user).order_by("-created_at")


class CancelOrderView(APIView):
    """Customer or rider endpoint to cancel an order before pickup/transit"""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        reason = str(
            request.data.get("cancel_reason") or request.data.get("reason") or ""
        ).strip()
        with transaction.atomic():
            order = Order.objects.select_for_update().filter(pk=pk).first()
            if not order:
                return Response(
                    {"error": "Order not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if order.customer != request.user and order.rider != request.user:
                return Response(
                    {"error": "Unauthorized."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if order.status == Order.Status.CANCELLED:
                return Response(
                    {
                        "message": "Order is already cancelled.",
                        "status": order.status,
                        "order": OrderSerializer(order).data,
                    }
                )
            if order.status not in [
                Order.Status.PENDING,
                Order.Status.ACCEPTED,
            ]:
                return Response(
                    {
                        "error": f"Cannot cancel order in status '{order.status}'."
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            order.status = Order.Status.CANCELLED
            if reason and hasattr(order, "cancel_reason"):
                order.cancel_reason = reason
                order.save(update_fields=["status", "cancel_reason"])
            else:
                order.save(update_fields=["status"])

            return Response(
                {
                    "message": "Order cancelled.",
                    "status": order.status,
                    "order": OrderSerializer(order).data,
                }
            )
