"""
messaging/urls.py
"""

from django.urls import include, path
from rest_framework.routers import DefaultRouter
from .views import (
    CVWhatsappTemplateViewSet,
    FarmerContactViewSet,
    CombirdsSmsWebhookView,
    BulkSmsSendView,
    OtpRequestView,
    OtpVerifyView,
    ForgotPasswordView,
    get_promo_sms_templates,
    google_form_webhook,
    get_all_reviews,
    CVWhatsappCampaignViewSet,
)

router = DefaultRouter()
router.register(r'farmer-contacts', FarmerContactViewSet, basename='farmer-contact')
router.register(r'whatsapp-send-message', CVWhatsappCampaignViewSet, basename='whatsapp-send-message')
router.register(r'whatsapp-templates', CVWhatsappTemplateViewSet, basename='whatsapp-templates')


urlpatterns = [
    path(
        "combirds/webhook/",
        CombirdsSmsWebhookView.as_view(),
        name="combirds-sms-webhook",
    ),
    path("sms/bulk/send/", BulkSmsSendView.as_view(), name="bulk-sms-send"),
    path("otp/request/", OtpRequestView.as_view(), name="otp-request"),
    path("otp/verify/", OtpVerifyView.as_view(), name="otp-verify"),
    path("auth/forgot-password/", ForgotPasswordView.as_view(), name="forgot-password"),
    path("sms-templates/promo/", get_promo_sms_templates, name="promo-sms-templates"),
    path("google-form-response/", google_form_webhook),

    path("all-reviews/", get_all_reviews),
    path("", include(router.urls)),
]