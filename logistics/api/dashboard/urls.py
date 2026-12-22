from django.urls import path
from .views import AdminMainDashboardView

urlpatterns = [
    path("admin/dashboard/", AdminMainDashboardView.as_view(), name="admin-main-dashboard"),
]