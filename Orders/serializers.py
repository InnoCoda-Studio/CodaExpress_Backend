from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from rest_framework import serializers
from .models import Order, OrderMessage


COORD_FIELDS = (
    "pickup_latitude",
    "pickup_longitude",
    "dropoff_latitude",
    "dropoff_longitude",
)


class OrderSerializer(serializers.ModelSerializer):
    dynamic_earnings = serializers.ReadOnlyField()
    customer_name = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id",
            "customer",
            "customer_name",
            "customer_phone",
            "rider",
            "pickup_address",
            "pickup_latitude",
            "pickup_longitude",
            "pickup_contact_name",
            "pickup_contact_phone",
            "descriptions",
            "dropoff_address",
            "dropoff_latitude",
            "dropoff_longitude",
            "dropoff_contact_name",
            "dropoff_contact_phone",
            "package_type",
            "required_vehicle",
            "distance",
            "base_earnings",
            "final_earnings",
            "dynamic_earnings",
            "status",
            "dropoff_pin",
            "created_at",
            "accepted_at",
            "in_transit_at",
            "arrived_at_dropoff_at",
            "completed_at",
        ]
        read_only_fields = [
            "id",
            "customer",
            "customer_name",
            "customer_phone",
            "rider",
            "status",
            "dropoff_pin",
            "created_at",
            "accepted_at",
            "in_transit_at",
            "arrived_at_dropoff_at",
            "completed_at",
        ]

    def get_customer_name(self, obj):
        if obj.pickup_contact_name:
            return obj.pickup_contact_name
        if obj.customer:
            full_name = f"{obj.customer.first_name or ''} {obj.customer.last_name or ''}".strip()
            return full_name or obj.customer.get_full_name() or obj.customer.username
        return "Customer"

    def get_customer_phone(self, obj):
        if obj.pickup_contact_phone:
            return obj.pickup_contact_phone
        if obj.customer:
            return getattr(obj.customer, "phone_number", "") or ""
        return ""

    def to_internal_value(self, data):
        mutable = data.copy() if hasattr(data, "copy") else dict(data)
        for field in COORD_FIELDS:
            if field in mutable and mutable[field] not in (None, ""):
                try:
                    raw_dec = Decimal(str(mutable[field]))
                    if raw_dec.is_finite():
                        rounded = raw_dec.quantize(
                            Decimal("0.000001"), rounding=ROUND_HALF_UP
                        )
                        mutable[field] = str(rounded)
                except (InvalidOperation, TypeError, ValueError):
                    pass
        return super().to_internal_value(mutable)


class OrderMessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.SerializerMethodField()
    sender_role = serializers.SerializerMethodField()

    class Meta:
        model = OrderMessage
        fields = [
            "id",
            "order",
            "sender",
            "sender_name",
            "sender_role",
            "message_text",
            "is_read",
            "read_at",
            "created_at",
        ]
        read_only_fields = [
            "id",
            "order",
            "sender",
            "is_read",
            "read_at",
            "created_at",
        ]

    def get_sender_name(self, obj):
        return obj.sender.get_full_name() or obj.sender.username

    def get_sender_role(self, obj):
        if hasattr(obj.sender, "role") and obj.sender.role:
            return str(obj.sender.role).upper()
        if obj.order.customer_id == obj.sender_id:
            return "CUSTOMER"
        if obj.order.rider_id == obj.sender_id:
            return "RIDER"
        return "STAFF"
