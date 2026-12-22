import json
import os
import re

from PIL import Image
from rest_framework import serializers

from .models import (
    CVOtpTemplate,
    CVWhatsappAPILog,
    CVWhatsappCampaign,
    CVWhatsappCampaignStatus,
    CVWhatsappTemplate,
)


MOBILE_NUMBER_PATTERN = re.compile(r"^\+?[1-9]\d{7,14}$")
MAX_BULK_SMS_RECIPIENTS = 500
MAX_DLT_TEMPLATE_VARIABLES = 10


def normalize_mobile_number(value):
    normalized = value.strip().replace(" ", "").replace("-", "")
    if re.fullmatch(r"[6-9]\d{9}", normalized):
        normalized = f"91{normalized}"
    if not MOBILE_NUMBER_PATTERN.fullmatch(normalized):
        raise serializers.ValidationError(
            "Enter a valid phone number in international format."
        )
    return normalized.removeprefix("+")


def _get_active_bulk_sms_template(value):
    templates = list(
        CVOtpTemplate.objects.filter(
            name__iexact=value.strip(),
            is_active=True,
        )[:2]
    )
    if not templates:
        raise serializers.ValidationError(
            f"No active SMS template is configured for purpose '{value}'."
        )
    if len(templates) > 1:
        raise serializers.ValidationError(
            "Multiple active SMS templates match this purpose."
        )

    template = templates[0]
    if template.sms_type == "OTP":
        raise serializers.ValidationError(
            "OTP templates cannot be used for bulk SMS."
        )
    return template


class BulkSmsSerializer(serializers.Serializer):
    purpose = serializers.CharField(max_length=100)
    mobile_numbers = serializers.ListField(
        child=serializers.CharField(max_length=16),
        min_length=1,
        max_length=MAX_BULK_SMS_RECIPIENTS,
    )
    variables = serializers.ListField(
        child=serializers.CharField(max_length=100, allow_blank=False),
        max_length=MAX_DLT_TEMPLATE_VARIABLES,
        required=False,
        default=list,
    )

    def validate_purpose(self, value):
        return _get_active_bulk_sms_template(value)

    def validate_mobile_numbers(self, values):
        normalized = [normalize_mobile_number(number) for number in values]
        return list(dict.fromkeys(normalized))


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


class CVWhatsappTemplateSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = CVWhatsappTemplate
        fields = [
            "id",
            "template_category",
            "template_language",
            "template_name",
            "template_type",
            "template_format",
            "template_footer",
            "image",
            "image_url",
            "status",
            "campaign_name",
            "default_template_params",
            "default_buttons",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "status", "image_url", "created_at", "updated_at"]

    def get_image_url(self, obj):
        if not obj.image:
            return None
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(obj.image.url)
        return obj.image.url

    def validate_image(self, value):
        if not value:
            return value

        ext = os.path.splitext(value.name)[1].lower()
        if ext not in (".jpg", ".jpeg"):
            raise serializers.ValidationError("Only allowed file types: JPG/JPEG.")

        content_type = getattr(value, "content_type", "")
        if content_type and content_type not in ("image/jpeg", "image/jpg"):
            raise serializers.ValidationError("Only allowed file types: JPG/JPEG.")

        pil_image = getattr(value, "image", None)
        if pil_image is not None:
            if pil_image.format != "JPEG":
                raise serializers.ValidationError(
                    "Uploaded file is not a valid JPG/JPEG image."
                )
        else:
            try:
                value.seek(0)
                img = Image.open(value)
                img_format = img.format
                value.seek(0)
            except Exception:
                raise serializers.ValidationError(
                    "Uploaded file is not a valid JPG/JPEG image."
                )
            if img_format != "JPEG":
                raise serializers.ValidationError(
                    "Uploaded file is not a valid JPG/JPEG image."
                )

        return value

    def validate_default_template_params(self, value):
        if value in (None, ""):
            return []
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                raise serializers.ValidationError(
                    "default_template_params must be valid JSON."
                )
        if not isinstance(value, list):
            raise serializers.ValidationError(
                "default_template_params must be a list of strings."
            )
        return [str(item) for item in value]

    def validate_default_buttons(self, value):
        if value in (None, ""):
            return []
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                raise serializers.ValidationError(
                    "default_buttons must be valid JSON."
                )
        if not isinstance(value, list):
            raise serializers.ValidationError("default_buttons must be a list.")
        return value

    def validate(self, attrs):
        template_type = attrs.get(
            "template_type", getattr(self.instance, "template_type", "TEXT")
        )
        image = attrs.get("image", getattr(self.instance, "image", None))

        if template_type == "IMAGE" and not image:
            raise serializers.ValidationError(
                {"image": "Template Type is IMAGE, so an image file must be provided."}
            )
        return attrs

    def create(self, validated_data):
        validated_data["status"] = "PENDING"
        return super().create(validated_data)