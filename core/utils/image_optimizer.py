from io import BytesIO
from pathlib import Path
from PIL import Image
from django.core.files.base import ContentFile


def optimize_image_to_webp(image_field, max_width=900, quality=82):
    """
    Resizes an uploaded ImageField and converts it to WebP (preserving transparency).
    """
    if not image_field:
        return
    img = Image.open(image_field)
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if "transparency" in img.info else "RGB")

    # Downscale only if larger than max_width
    if img.width > max_width:
        ratio = max_width / float(img.width)
        new_height = int(float(img.height) * ratio)
        img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

    buffer = BytesIO()
    img.save(buffer, format="WEBP", quality=quality, method=6)
    buffer.seek(0)
    stem = Path(image_field.name).stem
    image_field.save(f"{stem}.webp", ContentFile(buffer.read()), save=False)