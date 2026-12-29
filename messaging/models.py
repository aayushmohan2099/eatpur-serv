"""
messages/models.py
==================
Modular messaging system with strict separation of concerns.

Architecture
------------
MessageAuth   → metadata only (sender, receiver, status, timing)
MessageBody   → heavy content (text, image, file) — 1-to-1 with MessageAuth
Inbox         → per-user routing (maps a message to a user + inbox type)
InboxType     → SENT / RECEIVED / DRAFT
MessageStatus → DRAFT / PENDING / SENT / FAILED / READ

This design lets us:
* Query inbox without loading message content (MessageBody is a JOIN away).
* Support multi-recipient messaging without duplicating content.
* Efficiently filter by sender/receiver independently.
"""

from django.db import models

from core.mixins import SoftDeleteMixin
from user.models import CustomUser
from datetime import timedelta
from django.utils import timezone
from django.conf import settings


# ===========================================================================
# LOOKUP: InboxType
# ===========================================================================

class InboxType(SoftDeleteMixin):
    """
    Defines how a message appears in a user's inbox.
    Examples: SENT, RECEIVED, DRAFT
    """

    TYPE_CHOICES = [
        ("SENT", "Sent"),
        ("RECEIVED", "Received"),
        ("DRAFT", "Draft"),
    ]

    type_name = models.CharField(
        max_length=20,
        unique=True,
        choices=TYPE_CHOICES,
        verbose_name="Inbox Type",
    )

    class Meta:
        db_table = "inbox_types"
        verbose_name = "Inbox Type"
        verbose_name_plural = "Inbox Types"

    def __str__(self):
        return self.type_name


# ===========================================================================
# LOOKUP: MessageStatus
# ===========================================================================

class MessageStatus(SoftDeleteMixin):
    """
    Lifecycle status of a message.
    Examples: DRAFT, PENDING, SENT, FAILED, READ
    """

    STATUS_CHOICES = [
        ("DRAFT", "Draft"),
        ("PENDING", "Pending"),
        ("SENT", "Sent"),
        ("FAILED", "Failed"),
        ("READ", "Read"),
    ]

    status_name = models.CharField(
        max_length=20,
        unique=True,
        choices=STATUS_CHOICES,
        verbose_name="Status Name",
    )

    class Meta:
        db_table = "message_status"
        verbose_name = "Message Status"
        verbose_name_plural = "Message Statuses"

    def __str__(self):
        return self.status_name


# ===========================================================================
# MessageAuth — Core message metadata
# ===========================================================================

class MessageAuth(SoftDeleteMixin):
    """
    Stores immutable message metadata: who sent it, to whom, and when.

    Intentionally separated from MessageBody to allow lightweight queries
    on the message graph (e.g., "how many unread messages does user X have?")
    without loading TEXT/file content.
    """

    sender = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name="sent_messages",
        db_index=True,
        verbose_name="Sender",
    )
    receiver = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name="received_messages",
        db_index=True,
        verbose_name="Receiver",
    )
    message_status = models.ForeignKey(
        MessageStatus,
        on_delete=models.SET_NULL,
        null=True,
        related_name="messages",
        db_index=True,
        verbose_name="Message Status",
    )
    sent_at = models.DateTimeField(
        null=True, blank=True, db_index=True, verbose_name="Sent At"
    )

    class Meta:
        db_table = "message_auth"
        verbose_name = "Message Auth"
        verbose_name_plural = "Message Auths"
        indexes = [
            models.Index(fields=["sender"]),
            models.Index(fields=["receiver"]),
            models.Index(fields=["sent_at"]),
            models.Index(fields=["message_status"]),
            # Composite: quickly fetch conversation between two users
            models.Index(fields=["sender", "receiver"]),
        ]

    def __str__(self):
        return f"Msg#{self.pk}: {self.sender} → {self.receiver} [{self.message_status}]"


# ===========================================================================
# MessageBody — Heavy content (1-to-1 with MessageAuth)
# ===========================================================================

class MessageBody(SoftDeleteMixin):
    """
    Stores the actual content of a message.

    1-to-1 with MessageAuth so content can be lazy-loaded.
    Supports text-only, image-only, file-only, or mixed messages.
    """

    message_auth = models.OneToOneField(
        MessageAuth,
        on_delete=models.CASCADE,
        related_name="body",
        db_index=True,
        verbose_name="Message Auth",
    )
    text_content = models.TextField(blank=True, verbose_name="Text Content")
    image = models.ImageField(
        upload_to="messages/images/%Y/%m/",
        null=True, blank=True,
        verbose_name="Attached Image",
    )
    file = models.FileField(
        upload_to="messages/files/%Y/%m/",
        null=True, blank=True,
        verbose_name="Attached File",
    )

    class Meta:
        db_table = "message_body"
        verbose_name = "Message Body"
        verbose_name_plural = "Message Bodies"

    def __str__(self):
        preview = self.text_content[:40] + "…" if self.text_content else "[media only]"
        return f"Body[{self.message_auth_id}]: {preview}"


# ===========================================================================
# Inbox — Per-user message routing
# ===========================================================================

class Inbox(SoftDeleteMixin):
    """
    Maps a MessageAuth record to a specific user with an inbox classification.

    For each message sent from A → B:
      - One Inbox row for A  (inbox_type = SENT)
      - One Inbox row for B  (inbox_type = RECEIVED)

    This allows each user to independently delete, archive, or label messages
    without affecting the other party's view.
    """

    user = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name="inbox_entries",
        db_index=True,
        verbose_name="User",
    )
    message_auth = models.ForeignKey(
        MessageAuth,
        on_delete=models.CASCADE,
        related_name="inbox_entries",
        db_index=True,
        verbose_name="Message",
    )
    inbox_type = models.ForeignKey(
        InboxType,
        on_delete=models.SET_NULL,
        null=True,
        related_name="inbox_entries",
        db_index=True,
        verbose_name="Inbox Type",
    )

    class Meta:
        db_table = "inbox"
        verbose_name = "Inbox Entry"
        verbose_name_plural = "Inbox Entries"
        # A user should not see the same message twice in the same inbox type
        unique_together = [("user", "message_auth", "inbox_type")]
        indexes = [
            models.Index(fields=["user", "inbox_type"]),
            models.Index(fields=["message_auth"]),
        ]

    def __str__(self):
        return f"Inbox[{self.user}] — {self.inbox_type} — Msg#{self.message_auth_id}"


class GoogleFormResponse (SoftDeleteMixin):
    """
    Specialized model for Google Form responses.
    """

    stars = models.IntegerField(null=True, blank=True)
    response_url = models.URLField(verbose_name="Google Form URL")
    name = models.CharField(max_length=255, verbose_name="Responder's Name", default="Anonymous")
    mobile = models.CharField(max_length=20, verbose_name="Responder's Mobile Number", default="N/A")
    email = models.EmailField(verbose_name="Responder's Email", null=True, blank=True, default="N/A")
    response_description = models.TextField(verbose_name="Response Description")
    address = models.TextField(null=True, blank=True, verbose_name="Responder address")

    class Meta:
        db_table = "google_form_responses"
        verbose_name = "Google Form Response"
        verbose_name_plural = "Google Form Responses"

    def __str__(self):
        return f"GoogleFormResponse for Msg#{self.email} — {self.response_description}"
    
# ===========================================================================
 #Farmer Contact Model
# ===========================================================================
class FarmerContact(SoftDeleteMixin):
    name = models.CharField(max_length=255, verbose_name="Name")
    mobile = models.CharField(max_length=20, verbose_name="Mobile Number")
    address = models.TextField(verbose_name="Address")
    
    member_count = models.PositiveIntegerField(
        null=True, blank=True, verbose_name="Family/Team Member Count"
    )
    cultivated_area = models.CharField(
        max_length=100, null=True, blank=True, 
        verbose_name="Cultivated Area (e.g., 5 Acres)"
    )
    major_crop = models.CharField(
        max_length=255, null=True, blank=True, verbose_name="Major Crop"
    )
    crop_of_interest = models.CharField(
        max_length=255, null=True, blank=True, verbose_name="Crop of Interest"
    )
    status = models.CharField(
        max_length=50,
        default="Application Received",
        verbose_name="Status",
    )

    class Meta:
        db_table = "farmer_contacts"
        verbose_name = "Farmer Contact"
        verbose_name_plural = "Farmer Contacts"

    def __str__(self):
        return f"{self.name} ({self.mobile}) - {self.status}"
# ===========================================================================
# OTP & COMBIRDS SMS INTEGRATION MODELS (4-DIGIT OTP)
# ===========================================================================

class CVOtpTemplate(SoftDeleteMixin):
    """DLT-approved OTP templates for Combirds SMS API integration"""

    SMS_TYPE_CHOICES = [
        ("OTP", "OTP"),
        ("TRANS", "Transactional"),
        ("PROMO", "Promotional"),
    ]

    name = models.CharField(
        max_length=100,
        unique=True,
        verbose_name="Template Name / Purpose",  # e.g. PASSWORD_RESET, SIGN_UP,
    )
    sender_id = models.CharField(max_length=6, verbose_name="DLT Sender ID")
    template_id = models.CharField(max_length=50, verbose_name="DLT Template ID")
    message_body = models.TextField(
        help_text=(
            "Use {otp} for OTP templates or DLT placeholders such as "
            "{#alp#}, {#num#}, and {#urg#} for bulk SMS."
        ),
        verbose_name="Message Body",
    )
    sms_type = models.CharField(
        max_length=10,
        choices=SMS_TYPE_CHOICES,
        default="OTP",
        verbose_name="SMS Type",
    )
    daily_limit = models.PositiveSmallIntegerField(
        default=3,
        help_text="Maximum 3 OTP requests each day and each user.",
        verbose_name="Daily OTP Limit",
    )
    is_active = models.BooleanField(default=True, verbose_name="Is Active")

    class Meta:
        db_table = "cv_otp_templates"
        verbose_name = "CV OTP Template"
        verbose_name_plural = "CV OTP Templates"

    def __str__(self):
        return f"{self.name} ({self.sms_type} - {self.template_id})"


class CVApiAudit(SoftDeleteMixin):
    """Audit trail for Combirds API requests and responses"""

    template = models.ForeignKey(
        CVOtpTemplate,
        on_delete=models.PROTECT,
        related_name="api_audits",
        db_index=True,
        verbose_name="OTP Template",
    )
    endpoint = models.URLField(verbose_name="API Endpoint")
    request_payload = models.JSONField(verbose_name="Request Payload")
    response_status_code = models.IntegerField(
        null=True, blank=True, verbose_name="HTTP Status Code"
    )
    response_body = models.JSONField(
        null=True, blank=True, verbose_name="Response Body"
    )
    delivery_status = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Delivery Status",
    )
    is_success = models.BooleanField(
        default=False, db_index=True, verbose_name="Is Success"
    )
    error_message = models.TextField(
        null=True, blank=True, verbose_name="Error Message"
    )

    class Meta:
        db_table = "cv_api_audits"
        verbose_name = "CV API Audit"
        verbose_name_plural = "CV API Audits"
        indexes = [
            models.Index(fields=["template", "is_success"]),
        ]

    def __str__(self):
        status_label = "OK" if self.is_success else "FAILED"
        return f"Audit#{self.pk} [{self.template.name}] — {status_label}"


class CVSms(SoftDeleteMixin):
    """Combirds SMS delivery records for OTPs and bulk messages"""

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        
        ("SENT", "Sent"),
        ("DELIVERED", "Delivered"),
        ("FAILED", "Failed"),
        ("EXPIRED", "Expired"),
        ("REJECTED", "Rejected"),
    ]

    template = models.ForeignKey(
        CVOtpTemplate,
        on_delete=models.PROTECT,
        related_name="sms_logs",
        db_index=True,
        verbose_name="OTP Template",
    )
    audit = models.ForeignKey(
        CVApiAudit,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sms_records",
        verbose_name="API Audit",
    )
    sms_type = models.CharField(
        max_length=10,
        choices=CVOtpTemplate.SMS_TYPE_CHOICES,
        default="OTP",
        db_index=True,
        verbose_name="SMS Type",
    )
    mobile_number = models.CharField(
        max_length=15, db_index=True, verbose_name="Mobile Number"
    )
    message_sent = models.TextField(verbose_name="Message Sent")
    transaction_id = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Combirds Transaction ID",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PENDING",
        db_index=True,
        verbose_name="Delivery Status",
    )
    sent_at = models.DateTimeField(
        default=timezone.now, db_index=True, verbose_name="Sent At"
    )
    bulk_sms_date = models.DateField(null=True, blank=True)
    bulk_sms_slot = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = "cv_sms"
        verbose_name = "CV SMS"
        verbose_name_plural = "CV SMS Logs"
        constraints = [
            models.UniqueConstraint(
                fields=["mobile_number", "bulk_sms_date", "bulk_sms_slot"],
                name="uniq_cvsms_bulk_number_day_slot",
            ),
            models.CheckConstraint(
                check=models.Q(bulk_sms_slot__gt=0)
                | models.Q(bulk_sms_slot__isnull=True),
                name="cv_sms_bulk_slot_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["mobile_number", "template", "sent_at"]),
            models.Index(fields=["transaction_id"]),
        ]

    def __str__(self):
        return f"SMS#{self.pk} → {self.mobile_number} [{self.status}]"


class CVOtpActive(SoftDeleteMixin):
    """Currently active 4-digit OTPs (0001–9999), scoped to a purpose."""

    mobile_number = models.CharField(
        max_length=15, db_index=True, verbose_name="Mobile Number"
    )
    template = models.ForeignKey(
        CVOtpTemplate,
        on_delete=models.PROTECT,
        related_name="active_otps",
        db_index=True,
        verbose_name="OTP Purpose",
    )
    otp_code = models.CharField(
        max_length=4, db_index=True, verbose_name="4-Digit OTP Code"
    )
    sms = models.ForeignKey(
        CVSms,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="active_otps",
        verbose_name="SMS Record",
    )
    expires_at = models.DateTimeField(db_index=True, verbose_name="Expires At")
    attempts = models.PositiveSmallIntegerField(
        default=0, verbose_name="Verification Attempts"
    )

    class Meta:
        db_table = "cv_otp_active"
        verbose_name = "CV Active OTP"
        verbose_name_plural = "CV Active OTPs"
        indexes = [
            models.Index(fields=["mobile_number", "otp_code"]),
            models.Index(fields=["mobile_number", "template"]),
        ]

    def is_expired(self):
        return timezone.now() > self.expires_at

    def __str__(self):
        return f"ActiveOTP[{self.mobile_number}] — {self.otp_code}"


class CVOtpBlacklisted(SoftDeleteMixin):
    """Used/expired 4-digit OTPs that used 7-day cooldown to prevent brute-force attacks."""

    otp_code = models.CharField(
        max_length=4, db_index=True, verbose_name="4-Digit OTP Code"
    )
    mobile_number = models.CharField(max_length=15, verbose_name="Mobile Number")
    blacklisted_at = models.DateTimeField(
        default=timezone.now, verbose_name="Blacklisted At"
    )
    release_at = models.DateTimeField(
        db_index=True, verbose_name="Release At (7-Day Cycle)"
    )

    class Meta:
        db_table = "cv_otp_blacklisted"
        verbose_name = "CV Blacklisted OTP"
        verbose_name_plural = "CV Blacklisted OTPs"
        indexes = [
            models.Index(fields=["otp_code", "release_at"]),
        ]

    def save(self, *args, **kwargs):
        if not self.release_at:
            self.release_at = timezone.now() + timedelta(days=7)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"BlacklistedOTP[{self.otp_code}] until {self.release_at:%Y-%m-%d}"
    
 # ===========================================================================
     # WhatsApp Campaign Models for Combirds API Integration
 # ===========================================================================
 
class CVWhatsappCampaign(models.Model):
    # Required fields
    campaign_name = models.CharField(
        max_length=255,
        help_text="Name of the 'Live' campaign to send."
    )
    destination = models.CharField(
        max_length=20,
        help_text="Mobile number with country code (e.g., +91742XXXX805)."
    )
    user_name = models.CharField(
        max_length=255,
        help_text="Name of the recipient."
    )
 
    # Optional fields
    source = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Lead source (e.g., 'Facebook forms', 'Website lead')."
    )
    media_url = models.URLField(
        blank=True,
        null=True,
        help_text="Publicly accessible URL for media attachment."
    )
    media_filename = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Filename for the media attachment."
    )
    template_params = models.JSONField(
        default=list,
        blank=True,
        help_text="List of strings matching the template's required parameters."
    )
    tags = models.JSONField(
        default=list,
        blank=True,
        help_text="List of existing tag names to assign to the user."
    )
    attributes = models.JSONField(
        default=dict,
        blank=True,
        help_text="Key-value pairs (string values only) for existing project attributes."
    )
 
    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(auto_now=True)
 
    def __str__(self):
        return f"{self.campaign_name} -> {self.user_name} ({self.destination})"
 
    def to_api_payload(self, api_key=None):
        """Builds the JSON payload required by the Combirds API."""
        payload = {
            "apiKey": api_key or getattr(settings, "COMBIRDS_API_KEY", ""),
            "campaignName": self.campaign_name,
            "destination": self.destination,
            "userName": self.user_name,
        }
 
        if self.source:
            payload["source"] = self.source
 
        if self.media_url and self.media_filename:
            payload["media"] = {
                "url": self.media_url,
                "filename": self.media_filename,
            }
 
        if self.template_params:
            payload["templateParams"] = self.template_params
 
        if self.tags:
            payload["tags"] = self.tags
 
        if self.attributes:
            payload["attributes"] = {
                str(k): str(v) for k, v in self.attributes.items()
            }
 
        return payload

class CVWhatsappCampaignStatus(models.Model):
    campaign = models.ForeignKey(
        CVWhatsappCampaign,
        on_delete=models.CASCADE,
        related_name="statuses",
        help_text="The associated WhatsApp campaign."
    )
    status = models.CharField(
        max_length=50,
        choices=[
            ("pending", "Pending"),
            ("delivered", "Delivered"),
            ("failed", "Failed"),
        ],
        help_text="Status of the campaign."
    )
    message_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Unique identifier for the message sent."
    )
    aisTraceId = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Trace identifier for the API request."
    )
    error_message = models.TextField(
        blank=True,
        null=True,
        help_text="Error message if the campaign failed."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(auto_now=True)
 
    def __str__(self):
        return f"{self.campaign.campaign_name} -> {self.status}"        

class CVWhatsappAPILog(models.Model):
    campaign = models.ForeignKey(
        CVWhatsappCampaign,
        on_delete=models.CASCADE,
        related_name="api_logs",
        help_text="The associated WhatsApp campaign."
    )
    url = models.URLField(
        help_text="The URL of the Combirds API endpoint."
    )
    request_payload = models.JSONField(
        help_text="The JSON payload sent to the Combirds API."
    )
    response_payload = models.JSONField(
        help_text="The JSON response received from the Combirds API."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(auto_now=True)
 
    def __str__(self):
        return f"API Log for {self.campaign.campaign_name} at {self.created_at}" 
    
from django.core.validators import (
    FileExtensionValidator,
    MaxLengthValidator,
    RegexValidator,
)



class CVWhatsappTemplate(models.Model):
    CATEGORY_CHOICES = [
        ("MARKETING", "Marketing"),
        ("UTILITY", "Utility"),
        ("AUTHENTICATION", "Authentication"),
    ]

    LANGUAGE_CHOICES = [
        ("en", "English (en)"),
        ("en_US", "English US (en_US)"),
        ("en_GB", "English UK (en_GB)"),
        ("hi", "Hindi (hi)"),
    ]

    TYPE_CHOICES = [
        ("TEXT", "Text"),
        ("IMAGE", "Image"),
        ("VIDEO", "Video"),
        ("DOCUMENT", "Document"),
        ("LOCATION", "Location"),
    ]

    

    template_category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        default="MARKETING",
    )
    template_language = models.CharField(
        max_length=20,
        choices=LANGUAGE_CHOICES,
        default="en",
    )
    template_name = models.CharField(
        max_length=150,
        validators=[
            RegexValidator(
                regex=r"^[a-z0-9_]+$",
                message="Only lowercase alphanumeric characters and underscore (_) allowed. Spaces/special characters not allowed.",
            )
        ],
        help_text="e.g. app_verification_code",
    )
    template_type = models.CharField(
        max_length=20,
        choices=TYPE_CHOICES,
        default="TEXT",
    )
    template_format = models.TextField(
        max_length=1024,
        validators=[MaxLengthValidator(1024)],
        help_text="Max 1024 chars. e.g. Hello {{1}}, your code will expire in {{2}} mins.",
    )
    template_footer = models.CharField(
        max_length=60,
        blank=True,
        default="",
        validators=[MaxLengthValidator(60)],
        help_text="Optional footer text (max 60 chars).",
    )
    image = models.ImageField(
        upload_to="whatsapp_templates/",
        blank=True,
        null=True,
        validators=[FileExtensionValidator(allowed_extensions=["jpg", "jpeg"])],
        help_text="Only JPG/JPEG image upload  (URL field are not allowed).",
    )
    status = models.CharField(
        max_length=20,
        
        default="PENDING",
    )
    campaign_name = models.CharField(
        max_length=150,
        blank=True,
        default="",
        help_text="Optional campaign name for tracking purposes.",
    )
    default_template_params = models.JSONField(
        default=list,
        blank=True,
        help_text='Default variables list, e.g. ["{name}", "20"]',
    )
    default_buttons = models.JSONField(
        default=list,
        blank=True,
        help_text="Optional Meta/Combirds buttons array, e.g. copy_code, dynamic url, or quick_reply.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.template_name} [{self.status}]"       