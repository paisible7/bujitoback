"""Optimisation des vidéos d'affiches pour une lecture rapide en streaming.

Les vidéos filmées au téléphone sont lourdes (1080p/4K, 10–20 Mbit/s) et
ont souvent l'index MP4 (« moov ») en fin de fichier : le lecteur doit alors
télécharger presque tout le fichier avant de démarrer. On ré-encode donc en
H.264 720p + AAC, débit plafonné, avec l'index en tête (`+faststart`).

Nécessite `ffmpeg` sur le serveur (apt install ffmpeg). Sans ffmpeg, la
vidéo est conservée telle quelle.
"""
import logging
import os
import shutil
import subprocess
import threading

from django.conf import settings
from django.db import close_old_connections

logger = logging.getLogger(__name__)

OPTIMIZED_SUFFIX = '_web.mp4'


def ffmpeg_path():
    return getattr(settings, 'FFMPEG_BINARY', '') or shutil.which('ffmpeg')


def _ffmpeg_command(binary, src, dst):
    return [
        binary, '-y', '-hide_banner', '-loglevel', 'error',
        '-i', src,
        # 720p max, dimensions paires, sans agrandir les petites vidéos.
        '-vf', "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2",
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '27',
        '-maxrate', '2000k', '-bufsize', '4000k',
        '-pix_fmt', 'yuv420p', '-profile:v', 'main',
        # Son conservé (AAC stéréo) ; ignoré si la vidéo n'a pas de piste audio.
        '-c:a', 'aac', '-b:a', '128k', '-ac', '2',
        '-movflags', '+faststart',
        dst,
    ]


def optimize_ad_video(ad_pk) -> bool:
    """Ré-encode la vidéo de l'affiche. Retourne True si elle a été remplacée."""
    from .models import Advertisement

    binary = ffmpeg_path()
    if not binary:
        logger.warning('ffmpeg absent : vidéo d\'affiche %s non optimisée.', ad_pk)
        return False
    ad = Advertisement.objects.filter(pk=ad_pk).first()
    if ad is None or not ad.video:
        return False
    original_name = ad.video.name
    if original_name.endswith(OPTIMIZED_SUFFIX):
        return False
    try:
        src = ad.video.path
    except NotImplementedError:
        return False

    base = os.path.splitext(src)[0]
    dst = base + OPTIMIZED_SUFFIX
    try:
        subprocess.run(
            _ffmpeg_command(binary, src, dst),
            check=True,
            timeout=getattr(settings, 'AD_VIDEO_FFMPEG_TIMEOUT', 900),
            capture_output=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        stderr = getattr(exc, 'stderr', b'') or b''
        logger.error(
            'Optimisation vidéo affiche %s échouée : %s %s',
            ad_pk, exc, stderr.decode(errors='ignore')[-500:],
        )
        if os.path.exists(dst):
            os.remove(dst)
        return False

    new_name = os.path.splitext(original_name)[0] + OPTIMIZED_SUFFIX
    # Ne remplacer que si l'admin n'a pas changé la vidéo entre-temps.
    updated = Advertisement.objects.filter(pk=ad_pk, video=original_name).update(
        video=new_name
    )
    if updated:
        if os.path.exists(src) and src != dst:
            os.remove(src)
        logger.info(
            'Vidéo affiche %s optimisée : %.1f Mo',
            ad_pk, os.path.getsize(dst) / (1024 * 1024),
        )
        return True
    os.remove(dst)
    return False


def schedule_ad_video_optimization(ad_pk) -> None:
    """Lance l'optimisation en arrière-plan (hors requête HTTP)."""
    if getattr(settings, 'TESTING', False) or not ffmpeg_path():
        return

    def _run():
        try:
            optimize_ad_video(ad_pk)
        except Exception:  # noqa: BLE001
            logger.exception('Optimisation vidéo affiche %s', ad_pk)
        finally:
            close_old_connections()

    threading.Thread(target=_run, daemon=True, name=f'ad-video-{ad_pk}').start()
