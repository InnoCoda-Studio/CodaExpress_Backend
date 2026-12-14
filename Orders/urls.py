from django.urls import path
from .views import (
    CreateOrderView,
    CustomerOrderListView,
    AvailableOrdersListView,
    AcceptOrderView,
    UpdateOrderStatusView,
    OrderMessageListCreateView,
    UpdateOrderFareView,
    nearby_riders,
    update_rider_location,
    MarkOrderMessagesReadView,
     RiderActiveOrdersView,
    RiderOrdersHistoryView,
    CancelOrderView,
)
from .wallet_views import (
    RiderWalletDetailView,
    InitializeWalletTopupView,
    VerifyWalletTopupView,
    SetPreferredTopupMethodView,
)

urlpatterns = [
    path("", CustomerOrderListView.as_view(), name="customer-orders-root"),
    path("book/", CreateOrderView.as_view(), name="book-order"),
    path("customer/", CustomerOrderListView.as_view(), name="customer-orders"),
    path("available/", AvailableOrdersListView.as_view(), name="available-orders"),
    path("<int:pk>/accept/", AcceptOrderView.as_view(), name="accept-order"),
    path("<int:pk>/status/", UpdateOrderStatusView.as_view(), name="update-order-status"),
    path("<int:order_id>/messages/", OrderMessageListCreateView.as_view(), name="order-messages"),
    path("<int:order_id>/messages/mark-read/",MarkOrderMessagesReadView.as_view(),name="mark-order-messages-read",),
    path("<int:pk>/update-fare/", UpdateOrderFareView.as_view(), name="update-fare"),

    path("active/", RiderActiveOrdersView.as_view(), name="rider-active-orders"),
    path("rider/history/", RiderOrdersHistoryView.as_view(), name="rider-order-history"),
    path("rider/orders/", RiderOrdersHistoryView.as_view(), name="rider-order-list"),


    # Rider wallet & Paystack top-up endpoints
    path("wallet/", RiderWalletDetailView.as_view(), name="rider-wallet"),
    path("wallet/topup/method/", SetPreferredTopupMethodView.as_view(), name="wallet-topup-method"),
    path("wallet/topup/init/", InitializeWalletTopupView.as_view(), name="wallet-topup-init"),
    path("wallet/topup/verify/", VerifyWalletTopupView.as_view(), name="wallet-topup-verify"),
    path("nearby/", nearby_riders, name="nearby-riders"),
    path("location/", update_rider_location, name="update-rider-location"),

    path("<int:pk>/cancel/", CancelOrderView.as_view(), name="cancel-order"),

     
]



