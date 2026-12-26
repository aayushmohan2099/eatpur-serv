import hashlib
import hmac

from django.conf import settings
from django.core.exceptions import MultipleObjectsReturned
from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from core.mixins import get_client_ip
from user.models import CustomUser

from .models import (
    CVOtpTemplate,
    CVSms,
    CVWhatsappCampaign,
    CVWhatsappTemplate,
    FarmerContact,
    GoogleFormResponse,
)
from .otp_serializers import (
    BulkSmsSerializer,
    CVWhatsappCampaignSerializer,
    CVWhatsappTemplateSerializer,
    OtpRequestSerializer,
    OtpVerifySerializer,
)
from .otp_service import (
    OtpConfigurationError,
    OtpProviderError,
    OtpRateLimitError,
    OtpServiceError,
    send_bulk_sms,
    send_otp,
    send_whatsapp_campaign,
    verify_otp,
)
from .serializers import FarmerContactSerializer


def _mobile_variants(mobile_number):
    digits = mobile_number.lstrip("+")
    mobile_numbers = {mobile_number, digits, f"+{digits}"}
    if digits.startswith("91") and len(digits) == 12:
        local = digits[2:]
        mobile_numbers.update({local, f"+{local}"})
    elif len(digits) == 10:
        mobile_numbers.update({f"91{digits}", f"+91{digits}"})
    return mobile_numbers


def _get_user_by_mobile(mobile_number):
    return CustomUser.all_objects.filter(
        mobile__in=_mobile_variants(mobile_number)
    ).first()


def _is_registered_mobile(mobile_number):
    return _get_user_by_mobile(mobile_number) is not None


class CombirdsSmsWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def post(self, request):
        webhook_secret = getattr(settings, "COMBIRDS_WEBHOOK_SECRET", "")
        signature = request.headers.get("X-Combirds-Signature", "")
        if not webhook_secret:
            return Response(
                {"detail": "Webhook is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if not signature:
            return Response(
                {"detail": "Missing webhook signature."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        clean_sig = signature.strip().lower()
        if clean_sig.startswith("sha256="):
            clean_sig = clean_sig[7:]

        expected_signature = hmac.new(
            webhook_secret.encode("utf-8"),
            request.body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected_signature, clean_sig):
            return Response(
                {"detail": "Invalid webhook signature."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        payload = request.data
        if not isinstance(payload, dict):
            return Response(
                {"detail": "Expected a JSON object."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        raw_message_id = data.get("message_id")
        raw_transaction_id = data.get("transaction_id")
        mobile_number = data.get("number")
        delivery_status = data.get("status")

        if isinstance(raw_message_id, str) and ":" in raw_message_id:
            transaction_id, message_mobile = raw_message_id.strip().split(":", 1)
            mobile_number = message_mobile
        elif isinstance(raw_transaction_id, str) and raw_transaction_id.strip():
            transaction_id = raw_transaction_id.strip()
        elif isinstance(raw_message_id, str) and raw_message_id.strip():
            transaction_id = raw_message_id.strip()
        else:
            transaction_id = ""

        if not transaction_id:
            return Response(
                {"detail": "A transaction_id is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not isinstance(delivery_status, str):
            return Response(
                {"detail": "A valid status is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        delivery_status = delivery_status.strip().upper()
        valid_statuses = {choice[0] for choice in CVSms.STATUS_CHOICES}
        if (
            len(transaction_id) > 100
            or delivery_status not in valid_statuses
            or (
                mobile_number is not None
                and (
                    not isinstance(mobile_number, str)
                    or not mobile_number.strip()
                    or len(mobile_number) > 16
                )
            )
        ):
            return Response(
                {"detail": "Invalid transaction_id or status."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            sms_query = (
                CVSms.objects.select_for_update()
                .select_related("audit")
                .filter(transaction_id=transaction_id)
            )
            if mobile_number:
                sms_query = sms_query.filter(
                    mobile_number__in=_mobile_variants(mobile_number.strip())
                )
            try:
                sms = sms_query.get()
            except CVSms.DoesNotExist:
                return Response(
                    {"detail": "Unknown transaction_id."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            except MultipleObjectsReturned:
                return Response(
                    {"detail": "transaction_id is not unique."},
                    status=status.HTTP_409_CONFLICT,
                )

            if sms.status != delivery_status:
                sms.status = delivery_status
                sms.save(update_fields=["status", "updated_at"])

            if sms.audit_id and sms.audit.delivery_status != delivery_status:
                recipient_statuses = set(
                    sms.audit.sms_records.values_list("status", flat=True)
                )
                sms.audit.delivery_status = (
                    recipient_statuses.pop()
                    if len(recipient_statuses) == 1
                    else "PARTIAL"
                )
                sms.audit.save(update_fields=["delivery_status", "updated_at"])

        return Response(
            {
                "status": "updated",
                "transaction_id": transaction_id,
                "delivery_status": delivery_status,
            },
            status=status.HTTP_200_OK,
        )


class OtpThrottle(SimpleRateThrottle):
    scope = "otp"

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class OtpRequestView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [OtpThrottle]

    def post(self, request):
        serializer = OtpRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        template = serializer.validated_data["purpose"]
        mobile_number = serializer.validated_data["mobile_number"]
        template_name = template.name.upper()

        if template_name == "EPN_OTP_SIGNUP" and _is_registered_mobile(mobile_number):
            return Response(
                {"detail": "You are already registered. Please sign in."},
                status=status.HTTP_409_CONFLICT,
            )

        if template_name == "EPN_OTP_PWD_RESET" and not _is_registered_mobile(
            mobile_number
        ):
            return Response(
                {"detail": "No account found with this mobile number."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            active_otp = send_otp(
                template=template,
                mobile_number=mobile_number,
                client_ip=get_client_ip(request),
            )
        except OtpConfigurationError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except OtpRateLimitError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        except OtpProviderError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except OtpServiceError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "detail": "OTP sent.",
                "expires_at": active_otp.expires_at,
            },
            status=status.HTTP_200_OK,
        )


class BulkSmsSendView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request):
        serializer = BulkSmsSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            result = send_bulk_sms(
                template=serializer.validated_data["purpose"],
                mobile_numbers=serializer.validated_data["mobile_numbers"],
                variables=serializer.validated_data["variables"],
                client_ip=get_client_ip(request),
            )
        except OtpConfigurationError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except OtpProviderError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except OtpServiceError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        detail = (
            "Bulk SMS submitted."
            if result["sent_count"]
            else "All recipients have already received a bulk SMS today."
        )
        return Response(
            {"detail": detail, **result},
            status=status.HTTP_200_OK,
        )


# GET API: Fetch only active PROMO SMS templates
@api_view(["GET"])
@permission_classes([IsAdminUser])  
def get_promo_sms_templates(request):
    templates = (
        CVOtpTemplate.objects.filter(sms_type="PROMO", is_active=True)
        .order_by("-id")
        .values(
            "id",
            "name",
            "sender_id",
            "template_id",
            "message_body",
            "sms_type",
        )
    )

    return Response(
        {
            "status": "success",
            "total_templates": templates.count(),
            "data": list(templates),
        },
        status=status.HTTP_200_OK,
    )


class OtpVerifyView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [OtpThrottle]

    def post(self, request):
        serializer = OtpVerifySerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {"errors": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        is_valid, result = verify_otp(
            template=serializer.validated_data["purpose"],
            mobile_number=serializer.validated_data["mobile_number"],
            otp_code=serializer.validated_data["otp_code"],
            client_ip=get_client_ip(request),
        )
        if not is_valid:
            message = (
                "OTP has expired. Request a new OTP."
                if result == "expired"
                else "Invalid OTP."
            )
            return Response(
                {"detail": message},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response({"detail": "OTP verified."}, status=status.HTTP_200_OK)


class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [OtpThrottle]

    def post(self, request):
        if not isinstance(request.data, dict):
            return Response(
                {"detail": "Expected a JSON object."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = request.data.copy()
        data.setdefault("purpose", "EPN_OTP_PWD_RESET")

        otp_serializer = OtpVerifySerializer(data=data)
        if not otp_serializer.is_valid():
            return Response(
                {"errors": otp_serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )

        new_password = data.get("new_password")
        if not isinstance(new_password, str) or len(new_password) < 4:
            return Response(
                {
                    "errors": {
                        "new_password": ["Password must be at least 4 characters."]
                    }
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        template = otp_serializer.validated_data["purpose"]
        mobile_number = otp_serializer.validated_data["mobile_number"]
        otp_code = otp_serializer.validated_data["otp_code"]

        user = _get_user_by_mobile(mobile_number)
        if not user:
            return Response(
                {"detail": "No account found with this mobile number."},
                status=status.HTTP_404_NOT_FOUND,
            )

        is_valid, result = verify_otp(
            template=template,
            mobile_number=mobile_number,
            otp_code=otp_code,
            client_ip=get_client_ip(request),
        )
        if not is_valid:
            message = (
                "OTP has expired. Request a new OTP."
                if result == "expired"
                else "Invalid OTP."
            )
            return Response(
                {"detail": message},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save(update_fields=["password"])

        return Response(
            {"detail": "Password reset successfully. Please sign in."},
            status=status.HTTP_200_OK,
        )


@api_view(["POST"])
@permission_classes([AllowAny])
def google_form_webhook(request):
    GoogleFormResponse.objects.create(
        stars=request.data.get("stars"),
        name=request.data.get("name"),
        mobile=request.data.get("mobile"),
        email=request.data.get("email"),
        response_description=request.data.get("response_description"),
        response_url=request.data.get("response_url"),
    )
    return Response({"status": "ok"})


# GET API: Custom Admin Dashboard reviews show
@api_view(["GET"])
@permission_classes([AllowAny])
def get_all_reviews(request):
    reviews = GoogleFormResponse.objects.all().order_by("-id").values(
        "id",
        "name",
        "mobile",
        "email",
        "stars",
        "response_description",
        "address",
        "response_url",
    )

    return Response(
        {
            "status": "success",
            "total_reviews": reviews.count(),
            "data": list(reviews),
        }
    )


# ===========================================================================
# New Farmer Contact CRUD API
# ===========================================================================


class FarmerContactViewSet(viewsets.ModelViewSet):
    """
    A viewset for viewing and editing farmer contact instances.
    - GET /api/contacts/ (List all - Everyone)
    - POST /api/contacts/ (Create new - Everyone)
    - GET /api/contacts/{id}/ (Retrieve one - Everyone)
    - PUT/PATCH /api/contacts/{id}/ (Update - Admin only)
    - DELETE /api/contacts/{id}/ (Delete - Admin only)
    """

    queryset = FarmerContact.objects.all().order_by("-id")
    serializer_class = FarmerContactSerializer

    def get_permissions(self):
        if self.action in ["update", "partial_update", "destroy"]:
            return [IsAdminUser()]
        return [AllowAny()]


# ===========================================================================
# Combirds WhatsApp Campaign API
# ===========================================================================


class CVWhatsappCampaignViewSet(viewsets.ModelViewSet):
    queryset = CVWhatsappCampaign.objects.all().order_by("-created_at")
    serializer_class = CVWhatsappCampaignSerializer
    permission_classes = [IsAuthenticated]

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        campaign = serializer.save()

        buttons = request.data.get("buttons")
        success, api_response = send_whatsapp_campaign(campaign, buttons=buttons)

        response_serializer = self.get_serializer(campaign)
        return Response(
            {
                "success": success,
                "campaign": response_serializer.data,
                "combirds_response": api_response,
            },
            status=status.HTTP_201_CREATED if success else status.HTTP_502_BAD_GATEWAY,
        )

    @action(detail=True, methods=["post"])
    def resend(self, request, pk=None):
        campaign = self.get_object()
        buttons = request.data.get("buttons")
        success, api_response = send_whatsapp_campaign(campaign, buttons=buttons)
        return Response(
            {
                "success": success,
                "campaign_id": campaign.id,
                "combirds_response": api_response,
            },
            status=status.HTTP_200_OK if success else status.HTTP_502_BAD_GATEWAY,
        )


class CVWhatsappTemplateViewSet(viewsets.ModelViewSet):
    queryset = CVWhatsappTemplate.objects.filter(is_active=True).order_by("-created_at")
    serializer_class = CVWhatsappTemplateSerializer
    parser_classes = (MultiPartParser, FormParser, JSONParser)
    permission_classes = [IsAuthenticated]