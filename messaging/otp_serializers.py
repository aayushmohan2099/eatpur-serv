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
