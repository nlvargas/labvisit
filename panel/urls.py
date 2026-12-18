from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.agenda, name="panel_agenda"),
    path("login/", auth_views.LoginView.as_view(template_name="panel/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("route/<str:day>/", views.route, name="panel_route"),
    path("metrics/", views.metrics, name="panel_metrics"),
    path("blocks/", views.blocks, name="panel_blocks"),
    path("blocks/<int:block_id>/delete/", views.delete_block, name="panel_delete_block"),
    path("prices/", views.prices, name="panel_prices"),
    path("prices/excel/", views.prices_export, name="panel_prices_export"),
    path("prices/upload/", views.prices_import, name="panel_prices_import"),
    path("nurse/<str:token>/", views.nurse_route, name="nurse_route"),
    path("nurse/<str:token>/<uuid:public_id>/<slug:action>/", views.nurse_action, name="nurse_action"),
    path("order/<uuid:public_id>/", views.order_detail, name="panel_order"),
    path("order/<uuid:public_id>/file/", views.order_file, name="panel_order_file"),
    path("order/<uuid:public_id>/<slug:action>/", views.order_action, name="panel_order_action"),
]
