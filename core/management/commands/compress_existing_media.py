from django.core.management.base import BaseCommand
from auth_app.models import FrontPageBanner
from inventory.models import ProductMedia
from core.utils.image_optimizer import optimize_image_to_webp


class Command(BaseCommand):
    help = "Convert existing PNG/JPG product and banner images to optimized WebP"

    def handle(self, *args, **options):
        for banner in FrontPageBanner.objects.filter(is_deleted=False):
            if banner.image and not banner.image.name.lower().endswith(".webp"):
                if not banner.image.storage.exists(banner.image.name):
                    self.stdout.write(
                        self.style.WARNING(
                            f"Skipped Banner #{banner.id} (file missing: {banner.image.name})"
                        )
                    )
                    continue
                try:
                    optimize_image_to_webp(banner.image, max_width=1400, quality=82)
                    banner.save(update_fields=["image"])
                    self.stdout.write(self.style.SUCCESS(f"Compressed Banner #{banner.id}"))
                except Exception as e:
                    self.stdout.write(self.style.ERROR(f"Error Banner #{banner.id}: {e}"))

        for media in ProductMedia.objects.filter(is_deleted=False):
            if media.image and not media.image.name.lower().endswith(".webp"):
                if not media.image.storage.exists(media.image.name):
                    self.stdout.write(
                        self.style.WARNING(
                            f"Skipped ProductMedia #{media.id} (file missing: {media.image.name})"
                        )
                    )
                    continue
                try:
                    optimize_image_to_webp(media.image, max_width=800, quality=82)
                    media.save(update_fields=["image"])
                    self.stdout.write(self.style.SUCCESS(f"Compressed ProductMedia #{media.id}"))
                except Exception as e:
                    self.stdout.write(self.style.ERROR(f"Error ProductMedia #{media.id}: {e}"))