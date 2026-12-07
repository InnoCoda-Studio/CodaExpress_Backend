from django.contrib import admin
from .models import RiderWallet, WalletTransaction, Order, OrderMessage


class WalletTransactionInline(admin.TabularInline):
    model = WalletTransaction
    extra = 0
    readonly_fields = (
        "tx_type",
        "status",
        "amount",
        "balance_before",
        "balance_after",
        "reference",
        "order",
        "description",
        "created_at",
    )
    can_delete = False


class OrderMessageInline(admin.TabularInline):
    model = OrderMessage
    extra = 0
    readonly_fields = ("sender", "message_text", "created_at")


@admin.register(RiderWallet)
class RiderWalletAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "rider",
        "balance",
        "minimum_float",
        "commission_rate",
        "preferred_topup_method",
        "is_frozen",
        "updated_at",
    )
    list_filter = ("is_frozen", "preferred_topup_method")
    search_fields = ("rider__username", "rider__email")
    readonly_fields = ("updated_at",)
    inlines = [WalletTransactionInline]


@admin.register(WalletTransaction)
class WalletTransactionAdmin(admin.ModelAdmin):
    list_display = (
        "reference",
        "wallet",
        "tx_type",
        "status",
        "amount",
        "balance_before",
        "balance_after",
        "order",
        "created_at",
    )
    list_filter = ("tx_type", "status", "created_at")
    search_fields = ("reference", "wallet__rider__username", "description")
    readonly_fields = (
        "balance_before",
        "balance_after",
        "created_at",
    )


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "status",
        "required_vehicle",
        "customer",
        "rider",
        "package_type",
        "distance",
        "base_earnings",
        "display_dynamic_earnings",
        "created_at",
    )
    list_filter = ("status", "required_vehicle", "created_at")
    search_fields = (
        "id",
        "pickup_address",
        "dropoff_address",
        "customer__username",
        "rider__username",
        "pickup_contact_phone",
        "dropoff_contact_phone",
    )
    readonly_fields = (
        "created_at",
        "accepted_at",
        "in_transit_at",
        "arrived_at_dropoff_at",
        "completed_at",
        "display_dynamic_earnings",
    )
    inlines = [OrderMessageInline]

    fieldsets = (
        (
            "Assignment & Status",
            {
                "fields": (
                    "customer",
                    "rider",
                    "status",
                    "required_vehicle",
                    "dropoff_pin",
                )
            },
        ),
        (
            "Pickup Details",
            {
                "fields": (
                    "pickup_address",
                    "pickup_contact_name",
                    "pickup_contact_phone",
                    "descriptions",
                )
            },
        ),
        (
            "Drop-off Details",
            {
                "fields": (
                    "dropoff_address",
                    "dropoff_contact_name",
                    "dropoff_contact_phone",
                )
            },
        ),
        (
            "Package & Earnings",
            {
                "fields": (
                    "package_type",
                    "distance",
                    "base_earnings",
                    "final_earnings",
                    "display_dynamic_earnings",
                )
            },
        ),
        (
            "Timeline",
            {
                "fields": (
                    "created_at",
                    "accepted_at",
                    "in_transit_at",
                    "arrived_at_dropoff_at",
                    "completed_at",
                )
            },
        ),
    )
    @admin.display(description="Dynamic Earnings (₦)")
    def display_dynamic_earnings(self, obj):
        if not obj or not obj.pk or not obj.created_at:
            return "—"
        return f"₦{obj.dynamic_earnings:,.2f}"



@admin.register(OrderMessage)
class OrderMessageAdmin(admin.ModelAdmin):
    list_display = ("id", "order", "sender", "message_text", "created_at")
    list_filter = ("created_at",)
    search_fields = ("order__id", "sender__username", "message_text")
    readonly_fields = ("created_at",)
