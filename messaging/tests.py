import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory

from .models import CVApiAudit, CVOtpTemplate, CVSms
from .otp_service import OtpProviderError, OtpServiceError, send_bulk_sms
from .views import CombirdsSmsWebhookView


APPROVED_PROMO_BODY = (
    "Exclusive for you {#alp#} ! Get {#num#}% extra OFF with code "
    "{#alp#}. Order: {#urg#}. T&C apply. - EatpurNaturlsLLP"
)


class BulkSmsApiTests(TestCase):
    def setUp(self):
        self.template = CVOtpTemplate.objects.create(
            name="EPN-PROMO-04",
            sender_id="EATPUR",
            template_id="1777179792564074121",
            message_body=APPROVED_PROMO_BODY,
            sms_type="PROMO",
        )

    @override_settings(COMBIRDS_API_KEY="test-api-key")
    @patch("messaging.otp_service.requests.post")
    def test_bulk_send_renders_approved_template_and_logs_sms(self, mock_post):
        provider_response = mock_post.return_value
        provider_response.json.return_value = {
            "success": True,
            "data": {"transactionId": "txn-123"},
        }
        provider_response.status_code = 200

        result = send_bulk_sms(
            template=self.template,
            mobile_numbers=["919876543210", "919876543211"],
            variables=["Aayush", "10", "SAVE10", "https://eatpur.com/order"],
        )

        expected_message = (
            "Exclusive for you Aayush ! Get 10% extra OFF with code "
            "SAVE10. Order: https://eatpur.com/order. T&C apply. "
            "- EatpurNaturlsLLP"
        )
        self.assertEqual(
            mock_post.call_args.kwargs["json"],
            {
                "number": ["919876543210", "919876543211"],
                "message": expected_message,
                "senderId": "EATPUR",
                "templateId": "1777179792564074121",
                "smsType": "PROMO",
            },
        )
        self.assertEqual(result["sent_count"], 2)
        self.assertEqual(result["skipped_count"], 0)
        self.assertEqual(result["transaction_id"], "txn-123")
        self.assertEqual(CVApiAudit.objects.count(), 1)
        self.assertEqual(
            list(
                CVSms.objects.order_by("mobile_number").values_list(
                    "status",
                    "transaction_id",
                    "message_sent",
                    "bulk_sms_date",
                )
            ),
            [
                ("SENT", "txn-123", expected_message, timezone.localdate()),
                ("SENT", "txn-123", expected_message, timezone.localdate()),
            ],
        )

    @override_settings(COMBIRDS_API_KEY="test-api-key")
    @patch("messaging.otp_service.requests.post")
    def test_bulk_send_rejects_missing_template_variables(self, mock_post):
        with self.assertRaises(OtpServiceError):
            send_bulk_sms(
                template=self.template,
                mobile_numbers=["919876543210"],
                variables=["Aayush", "10", "SAVE10"],
            )

        mock_post.assert_not_called()
        self.assertEqual(CVSms.objects.count(), 0)
        self.assertEqual(CVApiAudit.objects.count(), 0)

    @override_settings(COMBIRDS_API_KEY="test-api-key")
    @patch("messaging.otp_service.requests.post")
    def test_bulk_send_skips_numbers_already_sent_today(self, mock_post):
        other_template = CVOtpTemplate.objects.create(
            name="OTHER-PROMO",
            sender_id="EATPUR",
            template_id="1777179792564074122",
            message_body=APPROVED_PROMO_BODY,
            sms_type="PROMO",
        )
        CVSms.objects.create(
            template=other_template,
            sms_type="PROMO",
            mobile_number="919876543210",
            message_sent="Previous message",
            status="SENT",
            bulk_sms_date=timezone.localdate(),
        )
        provider_response = mock_post.return_value
        provider_response.json.return_value = {"success": True}
        provider_response.status_code = 200

        result = send_bulk_sms(
            template=self.template,
            mobile_numbers=["919876543210", "919876543211"],
            variables=["Aayush", "10", "SAVE10", "https://eatpur.com/order"],
        )

        self.assertEqual(
            mock_post.call_args.kwargs["json"]["number"],
            ["919876543211"],
        )
        self.assertEqual(result["total_recipients"], 2)
        self.assertEqual(result["sent_count"], 1)
        self.assertEqual(result["skipped_count"], 1)

    @override_settings(COMBIRDS_API_KEY="test-api-key")
    @patch("messaging.otp_service.requests.post")
    def test_clear_provider_rejection_allows_retry_same_day(self, mock_post):
        provider_response = mock_post.return_value
        provider_response.json.return_value = {"success": False}
        provider_response.status_code = 400

        with self.assertRaises(OtpProviderError):
            send_bulk_sms(
                template=self.template,
                mobile_numbers=["919876543210"],
                variables=["Aayush", "10", "SAVE10", "https://eatpur.com/order"],
            )

        sms = CVSms.objects.get(mobile_number="919876543210")
        self.assertEqual(sms.status, "FAILED")
        self.assertIsNone(sms.bulk_sms_date)

    @patch("messaging.views.send_bulk_sms")
    def test_api_sends_bulk_sms_for_active_template(self, mock_send):
        mock_send.return_value = {
            "audit_id": 1,
            "transaction_id": "txn-123",
            "total_recipients": 1,
            "sent_count": 1,
            "skipped_count": 0,
            "status": "SENT",
        }
        client = APIClient()
        client.force_authenticate(
            user=SimpleNamespace(pk=1, is_staff=True, is_authenticated=True)
        )

        response = client.post(
            "/api/sms/bulk/send/",
            {
                "purpose": "epn-promo-04",
                "mobile_numbers": ["9876543210"],
                "variables": ["Aayush", "10", "SAVE10", "https://eatpur.com/order"],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["sent_count"], 1)
        self.assertEqual(
            mock_send.call_args.kwargs["mobile_numbers"],
            ["919876543210"],
        )

    @override_settings(COMBIRDS_WEBHOOK_SECRET="webhook-secret")
    def test_bulk_webhook_updates_only_the_matching_recipient(self):
        audit = CVApiAudit.objects.create(
            template=self.template,
            endpoint="https://api.combirds.com/api/v1/sms/send",
            request_payload={},
            delivery_status="SENT",
            is_success=True,
        )
        CVSms.objects.bulk_create(
            [
                CVSms(
                    template=self.template,
                    audit=audit,
                    sms_type="PROMO",
                    mobile_number="919876543210",
                    message_sent="Message",
                    transaction_id="txn-123",
                    status="SENT",
                ),
                CVSms(
                    template=self.template,
                    audit=audit,
                    sms_type="PROMO",
                    mobile_number="919876543211",
                    message_sent="Message",
                    transaction_id="txn-123",
                    status="SENT",
                ),
            ]
        )
        payload = {
            "data": {
                "transaction_id": "txn-123",
                "message_id": "txn-123:919876543210",
                "number": "919876543210",
                "status": "DELIVERED",
            }
        }
        body = json.dumps(payload).encode("utf-8")
        signature = hmac.new(
            b"webhook-secret",
            body,
            hashlib.sha256,
        ).hexdigest()
        request = APIRequestFactory().post(
            "/api/combirds/webhook/",
            body,
            content_type="application/json",
            HTTP_X_COMBIRDS_SIGNATURE=signature,
        )

        response = CombirdsSmsWebhookView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        statuses = dict(CVSms.objects.values_list("mobile_number", "status"))
        self.assertEqual(statuses["919876543210"], "DELIVERED")
        self.assertEqual(statuses["919876543211"], "SENT")
        audit.refresh_from_db()
        self.assertEqual(audit.delivery_status, "PARTIAL")
