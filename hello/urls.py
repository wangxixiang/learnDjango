from django.urls import path

from . import account_views, management_views, product_views, views


urlpatterns = [
    path("", views.home, name="home"),
    path("profile/", management_views.profile, name="profile"),
    path("profile/password/", management_views.superadmin_password_change, name="superadmin_password_change"),
    path("warehouse/select/", management_views.warehouse_select, name="warehouse_select"),
    path("warehouse/create/", management_views.warehouse_edit, name="warehouse_create"),
    path("warehouse/bootstrap/", management_views.warehouse_bootstrap, name="warehouse_bootstrap"),
    path("users/", management_views.user_list, name="user_list"),
    path("users/create/", management_views.user_create, name="user_create"),
    path("users/<int:user_id>/", management_views.user_edit, name="user_edit"),
    path("users/<int:user_id>/toggle/", management_views.user_toggle, name="user_toggle"),
    path("users/<int:user_id>/reset-password/", management_views.user_reset_password, name="user_reset_password"),
    path("users/<int:user_id>/lock/", management_views.user_lock, name="user_lock"),
    path("users/<int:user_id>/unlock/", management_views.user_unlock, name="user_unlock"),
    path("roles/", management_views.role_list, name="role_list"),
    path("roles/create/", management_views.role_edit, name="role_create"),
    path("roles/<int:role_id>/", management_views.role_edit, name="role_edit"),
    path("roles/<int:role_id>/toggle/", management_views.role_toggle, name="role_toggle"),
    path("warehouses/", management_views.warehouse_list, name="warehouse_list"),

    path("warehouses/<int:warehouse_id>/", management_views.warehouse_edit, name="warehouse_edit"),
    path("warehouses/<int:warehouse_id>/toggle/", management_views.warehouse_toggle, name="warehouse_toggle"),
    path("operation-logs/", management_views.operation_log_list, name="operation_log_list"),
    path("account/pending/", account_views.account_pending, name="account_pending"),
    path("account/password-expired/", account_views.password_expired, name="password_expired"),
    path("hello/<name>", views.hello_there, name="hello_there"),
    path("inbound/", views.inbound_list, name="inbound_list"),
    path("history/inbound/", management_views.historical_inbound, name="historical_inbound"),
    path("history/inbound/<int:order_id>/", management_views.historical_inbound_detail, name="historical_inbound_detail"),
    path("history/inventory/", management_views.historical_inventory, name="historical_inventory"),
    path("inbound/create/", views.inbound_create, name="inbound_create"),
    path(
        "inbound/<int:order_id>/items/create/",
        views.inbound_item_create,
        name="inbound_item_create",
    ),
    path("inbound/<int:order_id>/", views.inbound_detail, name="inbound_detail"),
    path(
        "inbound/<int:order_id>/receive/",
        views.inbound_receive,
        name="inbound_receive",
    ),
    path("inventory/", views.inventory_list, name="inventory_list"),
    path("inventory/snapshots/", views.inventory_snapshot_list, name="inventory_snapshot_list"),
    path("inventory/snapshots/import/", views.inventory_snapshot_import, name="inventory_snapshot_import"),
    path("inventory/snapshots/<int:snapshot_id>/", views.inventory_snapshot_detail, name="inventory_snapshot_detail"),
    path("products/", product_views.product_list, name="customer_product_list"),
    path("products/import/", product_views.product_import, name="customer_product_import"),
]
