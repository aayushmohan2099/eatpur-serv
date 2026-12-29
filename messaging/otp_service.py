import logging
import re
import secrets
from datetime import timedelta

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import CVApiAudit, CVOtpActive, CVOtpBlacklisted, CVOtpTemplate, CVSms


logger = logging.getLogger(__name__)

COMBIRDS_SEND_URL = "https://api.combirds.com/api/v1/sms/send"
OTP_TTL = timedelta(minutes=2)
OTP_BLACKLIST_TTL = timedelta(days=7)
MAX_VERIFY_ATTEMPTS = 5
MAX_DAILY_OTP_REQUESTS = 3
REQUEST_TIMEOUT = (5, 15)
MAX_DAILY_BULK_SMS_MESSAGES = 1


class OtpServiceError(Exception):
    """An expected OTP workflow failure safe to return to the API client."""


class OtpRateLimitError(OtpServiceError):
    pass


class OtpConfigurationError(OtpServiceError):
    pass


class OtpProviderError(OtpServiceError):
    pass


def _blacklist_code(mobile_number, otp_code, now=None):
    now = now or timezone.now()
    existing = CVOtpBlacklisted.objects.filter(
        mobile_number=mobile_number,
        otp_code=otp_code,
        release_at__gt=now,
    ).order_by("-release_at").first()
    if existing:
        return existing

    return CVOtpBlacklisted.objects.create(
        mobile_number=mobile_number,
        otp_code=otp_code,
        blacklisted_at=now,
        release_at=now + OTP_BLACKLIST_TTL,
    )


def _generate_otp(mobile_number, now):
    blocked_codes = set(
        CVOtpBlacklisted.objects.filter(
            mobile_number=mobile_number,
            release_at__gt=now,
        ).values_list("otp_code", flat=True)
    )
    blocked_codes.update(
        CVOtpActive.objects.filter(mobile_number=mobile_number).values_list(
            "otp_code", flat=True
        )
    )
    available_codes = [
        f"{number:04d}"
        for number in range(1, 10000)
        if f"{number:04d}" not in blocked_codes
    ]
    if not available_codes:
        raise OtpRateLimitError("No unused OTP codes are currently available.")
    return secrets.choice(available_codes)


def _mask_number(mobile_number):
    return f"{'*' * max(0, len(mobile_number) - 4)}{mobile_number[-4:]}"


def _provider_response_summary(response_data):
    if not isinstance(response_data, dict):
        return {}

    data = response_data.get("data")
    if not isinstance(data, dict):
        data = {}

    transaction_id = (
        data.get("transactionId")
        or data.get("transaction_id")
        or response_data.get("transactionId")
        or response_data.get("transaction_id")
    )
    summary = {}
    if "success" in response_data:
        summary["success"] = bool(response_data["success"])
    if isinstance(response_data.get("status"), str):
        summary["status"] = response_data["status"][:50]
    if transaction_id:
        summary["transaction_id"] = str(transaction_id)[:100]
    return summary


def _render_dlt_message(message_body, variables):
    placeholder_pattern = re.compile(r"\{#[a-zA-Z]+#\}")
    placeholders = list(placeholder_pattern.finditer(message_body))
    if len(placeholders) != len(variables):
        raise OtpServiceError(
            f"This template requires {len(placeholders)} variable values."
        )

    rendered = []
    start = 0
    for placeholder, value in zip(placeholders, variables):
        rendered.append(message_body[start:placeholder.start()])
        rendered.append(value)
        start = placeholder.end()
    rendered.append(message_body[start:])
    return "".join(rendered)


def send_bulk_sms(template, mobile_numbers, variables=None, client_ip=None):
    """Send one rendered DLT template to multiple recipients through Combirds."""
    api_key = getattr(settings, "COMBIRDS_API_KEY", "")
    if not api_key:
        raise OtpConfigurationError("Combirds SMS is not configured.")

    try:
        active_template = CVOtpTemplate.objects.get(
            pk=template.pk,
            is_active=True,
        )
    except CVOtpTemplate.DoesNotExist as exc:
        raise OtpServiceError("The selected SMS template is no longer active.") from exc

    if active_template.sms_type == "OTP":
        raise OtpServiceError("OTP templates cannot be used for bulk SMS.")

    message = _render_dlt_message(
        active_template.message_body,
        variables or [],
    )
    is_promo = active_template.sms_type == "PROMO"
    if (
        isinstance(MAX_DAILY_BULK_SMS_MESSAGES, bool)
        or not isinstance(MAX_DAILY_BULK_SMS_MESSAGES, int)
        or MAX_DAILY_BULK_SMS_MESSAGES < 1
    ):
        raise OtpConfigurationError(
            "MAX_DAILY_BULK_SMS_MESSAGES must be a positive integer."
        )

    today = timezone.localdate()
    unique_numbers = list(dict.fromkeys(mobile_numbers))
    skipped_count = 0
    with transaction.atomic():
        if is_promo:
            CVOtpTemplate.all_objects.select_for_update().filter(
                sms_type__in=("TRANS", "PROMO")
            ).order_by("pk").values_list("pk", flat=True).first()

            daily_records = CVSms._base_manager.filter(
                mobile_number__in=unique_numbers,
                bulk_sms_date=today,
            ).values_list("mobile_number", "template_id", "bulk_sms_slot", "is_deleted")

            occupied_slots = {number: set() for number in unique_numbers}
            sent_template_counts = {number: 0 for number in unique_numbers}
            for number, template_id, slot, is_deleted in daily_records:
                occupied_slots[number].add(slot or 1)
                if not is_deleted and template_id == active_template.pk:
                    sent_template_counts[number] += 1

            available_slots = {}
            for number in unique_numbers:
                if sent_template_counts[number] >= MAX_DAILY_BULK_SMS_MESSAGES:
                    continue
                slot = 1
                while slot in occupied_slots[number]:
                    slot += 1
                available_slots[number] = slot
        else:
            available_slots = {number: None for number in unique_numbers}

        skipped_count = len(mobile_numbers) - len(available_slots)
        if not available_slots:
            return {
                "audit_id": None,
                "transaction_id": None,
                "total_recipients": len(mobile_numbers),
                "sent_count": 0,
                "skipped_count": skipped_count,
                "status": "SKIPPED",
            }

        audit = CVApiAudit.objects.create(
            template=active_template,
            endpoint=COMBIRDS_SEND_URL,
            request_payload={
                "recipient_count": len(available_slots),
                "number_sample": [
                    _mask_number(number) for number in list(available_slots)[:5]
                ],
                "message": message,
                "senderId": active_template.sender_id,
                "templateId": active_template.template_id,
                "smsType": active_template.sms_type,
            },
            created_by_ip=client_ip,
        )
        CVSms.objects.bulk_create(
            [
                CVSms(
                    template=active_template,
                    audit=audit,
                    sms_type=active_template.sms_type,
                    mobile_number=number,
                    bulk_sms_date=today if is_promo else None,
                    bulk_sms_slot=slot if is_promo else None,
                    message_sent=message,
                    status="PENDING",
                    created_by_ip=client_ip,
                )
                for number, slot in available_slots.items()
            ],
            ignore_conflicts=True,
        )
        reserved_numbers = list(
            CVSms.objects.filter(audit=audit).values_list("mobile_number", flat=True)
        )
        skipped_count = len(mobile_numbers) - len(reserved_numbers)
        if not reserved_numbers:
            audit.response_body = {"skipped_count": skipped_count}
            audit.is_success = True
            audit.delivery_status = "SKIPPED"
            audit.save(
                update_fields=[
                    "response_body",
                    "is_success",
                    "delivery_status",
                    "updated_at",
                ]
            )
            return {
                "audit_id": audit.pk,
                "transaction_id": None,
                "total_recipients": len(mobile_numbers),
                "sent_count": 0,
                "skipped_count": skipped_count,
                "status": "SKIPPED",
            }

    payload = {
        "number": reserved_numbers,
        "message": message,
        "senderId": active_template.sender_id,
        "templateId": active_template.template_id,
        "smsType": active_template.sms_type,
    }

    response = None
    try:
        response = requests.post(
            COMBIRDS_SEND_URL,
            json=payload,
            headers={"x-api-key": api_key, "Content-Type": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        response_data = response.json()
        response.raise_for_status()
        if (
            isinstance(response_data, dict)
            and (
                response_data.get("success") is False
                or str(response_data.get("status", "")).lower()
                in {"error", "failed", "failure"}
            )
        ):
            raise OtpProviderError("Combirds rejected the bulk SMS request.")
    except (requests.RequestException, ValueError, OtpProviderError) as exc:
        audit.response_status_code = getattr(response, "status_code", None)
        audit.error_message = (
            "Combirds rejected the bulk SMS request."
            if isinstance(exc, OtpProviderError)
            else "Unable to submit the bulk SMS request to Combirds."
        )
        audit.save(
            update_fields=[
                "response_status_code",
                "error_message",
                "updated_at",
            ]
        )
        failed_response = response or getattr(exc, "response", None)
        response_status = getattr(failed_response, "status_code", None)
        is_definite_failure = (
            isinstance(exc, (OtpProviderError, requests.HTTPError))
            and response_status is not None
            and response_status < 500
        )
        update_fields = {"status": "FAILED", "updated_at": timezone.now()}
        if is_definite_failure:
            update_fields["bulk_sms_date"] = None
            update_fields["bulk_sms_slot"] = None
        CVSms.objects.filter(audit=audit).update(**update_fields)
        logger.warning("Combirds bulk SMS failed for audit_id=%s", audit.pk)
        raise OtpProviderError("Could not send the bulk SMS. Please try again.") from exc

    summary = _provider_response_summary(response_data)
    transaction_id = summary.get("transaction_id")
    audit.response_status_code = response.status_code
    audit.response_body = summary
    audit.is_success = True
    audit.delivery_status = "SENT"
    audit.save(
        update_fields=[
            "response_status_code",
            "response_body",
            "is_success",
            "delivery_status",
            "updated_at",
        ]
    )
    CVSms.objects.filter(audit=audit).update(
        status="SENT",
        transaction_id=transaction_id,
        updated_at=timezone.now(),
    )
    return {
        "audit_id": audit.pk,
        "transaction_id": transaction_id,
        "total_recipients": len(mobile_numbers),
        "sent_count": len(reserved_numbers),
        "skipped_count": skipped_count,
        "status": "SENT",
    }


def send_otp(template, mobile_number, client_ip=None):
    api_key = getattr(settings, "COMBIRDS_API_KEY", "")
    if not api_key:
        raise OtpConfigurationError("Combirds SMS is not configured.")
    if "{otp}" not in template.message_body:
        raise OtpServiceError("The selected SMS template must contain an {otp} placeholder.")

    now = timezone.now()
    with transaction.atomic():
        locked_template = CVOtpTemplate.objects.select_for_update().get(pk=template.pk)
        daily_count = CVSms.objects.filter(
            template=locked_template,
            mobile_number=mobile_number,
            sent_at__date=timezone.localdate(),
        ).count()
        daily_limit = min(locked_template.daily_limit, MAX_DAILY_OTP_REQUESTS)
        if daily_count >= daily_limit:
            raise OtpRateLimitError("The daily OTP request limit has been reached.")

        old_otps = list(
            CVOtpActive.objects.select_for_update().filter(
                mobile_number=mobile_number,
                template=locked_template,
            )
        )
        for old_otp in old_otps:
            _blacklist_code(mobile_number, old_otp.otp_code, now)
            old_otp.soft_delete(ip=client_ip)

        otp_code = _generate_otp(mobile_number, now)
        audit = CVApiAudit.objects.create(
            template=locked_template,
            endpoint=COMBIRDS_SEND_URL,
            request_payload={
                "number": [_mask_number(mobile_number)],
                "message": "[OTP REDACTED]",
                "senderId": locked_template.sender_id,
                "templateId": locked_template.template_id,
                "smsType": locked_template.sms_type,
            },
            created_by_ip=client_ip,
        )
        sms = CVSms.objects.create(
            template=locked_template,
            audit=audit,
            sms_type=locked_template.sms_type,
            mobile_number=mobile_number,
            message_sent=locked_template.message_body,
            status="PENDING",
            created_by_ip=client_ip,
        )
        active_otp = CVOtpActive.objects.create(
            mobile_number=mobile_number,
            template=locked_template,
            otp_code=otp_code,
            sms=sms,
            expires_at=now + OTP_TTL,
            created_by_ip=client_ip,
        )

    payload = {
        "number": [mobile_number],
        "message": locked_template.message_body.replace("{otp}", otp_code),
        "senderId": locked_template.sender_id,
        "templateId": locked_template.template_id,
        "smsType": locked_template.sms_type,
    }

    response = None
    try:
        response = requests.post(
            COMBIRDS_SEND_URL,
            json=payload,
            headers={"x-api-key": api_key, "Content-Type": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        response_data = response.json()
        response.raise_for_status()
        if (
            isinstance(response_data, dict)
            and response_data.get("success") is False
        ):
            raise OtpProviderError("Combirds rejected the SMS request.")
        if (
            isinstance(response_data, dict)
            and str(response_data.get("status", "")).lower()
            in {"error", "failed", "failure"}
        ):
            raise OtpProviderError("Combirds rejected the SMS request.")
    except (requests.RequestException, ValueError, OtpProviderError) as exc:
        status_code = getattr(response, "status_code", None)
        if status_code is None:
            status_code = getattr(
                getattr(exc, "response", None), "status_code", None
            )
        audit.response_status_code = status_code
        audit.response_body = None
        audit.error_message = (
            "Combirds rejected the SMS request."
            if isinstance(exc, OtpProviderError)
            else "Unable to submit the SMS request to Combirds."
        )
        audit.save(
            update_fields=[
                "response_status_code",
                "response_body",
                "error_message",
                "updated_at",
            ]
        )
        sms.status = "FAILED"
        sms.save(update_fields=["status", "updated_at"])
        _blacklist_code(mobile_number, otp_code)
        active_otp.soft_delete(ip=client_ip)
        logger.warning("Combirds OTP send failed for sms_id=%s", sms.pk)
        raise OtpProviderError("Could not send the OTP. Please try again.") from exc

    summary = _provider_response_summary(response_data)
    transaction_id = summary.get("transaction_id")
    audit.response_status_code = response.status_code
    audit.response_body = summary
    audit.is_success = True
    audit.save(
        update_fields=[
            "response_status_code",
            "response_body",
            "is_success",
            "updated_at",
        ]
    )
    sms.status = "SENT"
    sms.transaction_id = transaction_id
    sms.save(update_fields=["status", "transaction_id", "updated_at"])
    return active_otp


def verify_otp(template, mobile_number, otp_code, client_ip=None):
    now = timezone.now()
    with transaction.atomic():
        active_otp = (
            CVOtpActive.objects.select_for_update()
            .filter(mobile_number=mobile_number, template=template)
            .order_by("-created_at")
            .first()
        )
        if active_otp is None:
            return False, "invalid"

        if active_otp.expires_at <= now:
            _blacklist_code(mobile_number, active_otp.otp_code, now)
            active_otp.soft_delete(ip=client_ip)
            return False, "expired"

        if not secrets.compare_digest(active_otp.otp_code, otp_code):
            active_otp.attempts += 1
            active_otp.save(update_fields=["attempts", "updated_at"])
            if active_otp.attempts >= MAX_VERIFY_ATTEMPTS:
                _blacklist_code(mobile_number, active_otp.otp_code, now)
                active_otp.soft_delete(ip=client_ip)
            return False, "invalid"

        _blacklist_code(mobile_number, active_otp.otp_code, now)
        active_otp.soft_delete(ip=client_ip)
        return True, "verified"


# ---------------------------------------------------------------------------
# Combirds WhatsApp Campaign Service
# ---------------------------------------------------------------------------
from .models import CVWhatsappAPILog, CVWhatsappCampaignStatus

COMBIRDS_WHATSAPP_ENDPOINT = "https://backend.api-wa.co/campaign/combirds/api/v2"


def send_whatsapp_campaign(campaign, api_key=None, buttons=None):
    """
    Sends the campaign payload to Combirds WhatsApp API, logs the API call,
    and creates a status entry.
    """
    whatsapp_api_key = api_key or getattr(settings, "COMBIRDS_WHATSAPP_API_KEY", "")
    payload = campaign.to_api_payload(api_key=whatsapp_api_key)

    if buttons:
        payload["buttons"] = buttons

    status_obj = CVWhatsappCampaignStatus.objects.create(
        campaign=campaign,
        status="pending",
    )

    try:
        response = requests.post(
            COMBIRDS_WHATSAPP_ENDPOINT,
            json=payload,
            timeout=REQUEST_TIMEOUT,
        )

        try:
            response_data = response.json()
        except ValueError:
            response_data = {
                "status_code": response.status_code,
                "raw_response": response.text,
            }

        CVWhatsappAPILog.objects.create(
            campaign=campaign,
            url=COMBIRDS_WHATSAPP_ENDPOINT,
            request_payload=payload,
            response_payload=response_data,
        )

        if response.status_code == 200:
            status_obj.status = "delivered"
            status_obj.message_id = (
                response_data.get("submitted_message_id")
                or response_data.get("message_id")
                or response_data.get("id")
                if isinstance(response_data, dict)
                else None
            )
            status_obj.save()
            return True, response_data

        status_obj.status = "failed"
        status_obj.error_message = str(response_data)
        status_obj.save()
        logger.warning("Combirds WhatsApp campaign failed for campaign_id=%s", campaign.pk)
        return False, response_data

    except requests.RequestException as exc:
        error_data = {"error": str(exc)}

        CVWhatsappAPILog.objects.create(
            campaign=campaign,
            url=COMBIRDS_WHATSAPP_ENDPOINT,
            request_payload=payload,
            response_payload=error_data,
        )

        status_obj.status = "failed"
        status_obj.error_message = str(exc)
        status_obj.save()
        logger.warning("Combirds WhatsApp request error for campaign_id=%s", campaign.pk)
        return False, error_data