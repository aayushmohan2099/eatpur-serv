import re

from rest_framework import serializers

from .models import CVOtpTemplate


MOBILE_NUMBER_PATTERN = re.compile(r"^\+?[1-9]\d{7,14}$")


def normalize_mobile_number(value):
    normalized = value.strip().replace(" ", "").replace("-", "")
    if re.fullmatch(r"[6-9]\d{9}", normalized):
        normalized = f"91{normalized}"
    if not MOBILE_NUMBER_PATTERN.fullmatch(normalized):
        raise serializers.ValidationError(
            "Enter a valid phone number in international format."
        )
    return normalized.removeprefix("+")


class OtpRequestSerializer(serializers.Serializer):
    mobile_number = serializers.CharField(max_length=16)
    purpose = serializers.CharField(max_length=100)

    def validate_mobile_number(self, value):
        return normalize_mobile_number(value)

    def validate_purpose(self, value):
        try:
            return CVOtpTemplate.objects.get(name=value, is_active=True)
        except CVOtpTemplate.DoesNotExist as exc:
            raise serializers.ValidationError(
                "No active OTP template is configured for this purpose."
            ) from exc


class OtpVerifySerializer(serializers.Serializer):
    mobile_number = serializers.CharField(max_length=16)
    purpose = serializers.CharField(max_length=100)
    otp_code = serializers.RegexField(regex=r"^\d{4}$")

    def validate_mobile_number(self, value):
        return normalize_mobile_number(value)

    def validate_purpose(self, value):
        try:
            return CVOtpTemplate.objects.get(name=value, is_active=True)
        except CVOtpTemplate.DoesNotExist as exc:
            raise serializers.ValidationError(
                "No active OTP template is configured for this purpose."
            ) from exc


# ---------------------------------------------------------------------------
# Combirds WhatsApp Campaign Serializers
# ---------------------------------------------------------------------------
from .models import (
    CVWhatsappAPILog,
    CVWhatsappCampaign,
    CVWhatsappCampaignStatus,
)


class CVWhatsappCampaignStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = CVWhatsappCampaignStatus
        fields = [
            "id",
            "campaign",
            "status",
            "message_id",
            "error_message",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


class CVWhatsappAPILogSerializer(serializers.ModelSerializer):
    class Meta:
        model = CVWhatsappAPILog
        fields = [
            "id",
            "campaign",
            "url",
            "request_payload",
            "response_payload",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


class CVWhatsappCampaignSerializer(serializers.ModelSerializer):
    statuses = CVWhatsappCampaignStatusSerializer(many=True, read_only=True)
    api_logs = CVWhatsappAPILogSerializer(many=True, read_only=True)

    class Meta:
        model = CVWhatsappCampaign
        fields = [
            "id",
            "campaign_name",
            "destination",
            "user_name",
            "source",
            "media_url",
            "media_filename",
            "template_params",
            "tags",
            "attributes",
            "created_at",
            "updated_at",
            "statuses",
            "api_logs",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]