"""Normalisation des images envoyées (photos de téléphone : HEIC, EXIF…).

- Les iPhone et certains Android envoient du HEIC/HEIF : Pillow ne le lit
  qu'avec `pillow-heif`, et les navigateurs ne l'affichent pas. On convertit
  donc tout format non web en JPEG.
- L'orientation EXIF est appliquée pour éviter les photos couchées.
"""
import logging
import os
from io import BytesIO

from django.core.files.base import ContentFile

logger = logging.getLogger(__name__)

WEB_FORMATS = {'JPEG', 'PNG', 'WEBP', 'GIF'}
_heif_registered = None


def register_heif_opener() -> bool:
    """Active la lecture HEIC/HEIF dans Pillow si `pillow-heif` est installé."""
    global _heif_registered
    if _heif_registered is None:
        try:
            from pillow_heif import register_heif_opener as _register

            _register()
            _heif_registered = True
        except ImportError:
            logger.warning(
                'pillow-heif absent : les photos HEIC (iPhone) seront refusées.'
            )
            _heif_registered = False
    return _heif_registered


def normalize_uploaded_image(upload, max_side: int = 2560):
    """Retourne un fichier affichable sur le web (JPEG si besoin).

    Laisse le fichier tel quel s'il est déjà JPEG/PNG/WebP/GIF et pas trop
    grand ; sinon le convertit / redimensionne en JPEG. En cas d'échec de
    lecture, renvoie l'original (la validation du champ tranchera).
    """
    from PIL import Image, ImageOps

    register_heif_opener()
    try:
        upload.seek(0)
        with Image.open(upload) as img:
            fmt = (img.format or '').upper()
            too_big = max(img.size) > max_side
            if fmt in WEB_FORMATS and not too_big:
                upload.seek(0)
                return upload
            img = ImageOps.exif_transpose(img)
            if img.mode not in ('RGB', 'L'):
                img = img.convert('RGB')
            if too_big:
                img.thumbnail((max_side, max_side))
            out = BytesIO()
            img.save(out, format='JPEG', quality=88, optimize=True)
    except Exception as exc:  # noqa: BLE001
        logger.info('normalize_uploaded_image: lecture impossible (%s)', exc)
        try:
            upload.seek(0)
        except Exception:  # noqa: BLE001
            pass
        return upload

    base = os.path.splitext(os.path.basename(getattr(upload, 'name', '') or 'photo'))[0]
    return ContentFile(out.getvalue(), name=f'{base or "photo"}.jpg')
