from django.core.management.base import BaseCommand

from ads.models import Advertisement
from ads.video_processing import OPTIMIZED_SUFFIX, ffmpeg_path, optimize_ad_video


class Command(BaseCommand):
    help = "Ré-encode les vidéos d'affiches existantes (720p, faststart, son AAC)."

    def handle(self, *args, **options):
        if not ffmpeg_path():
            self.stderr.write('ffmpeg introuvable : installez-le (apt install ffmpeg).')
            return
        qs = Advertisement.objects.exclude(video='').exclude(video__isnull=True)
        done = 0
        for ad in qs:
            if ad.video.name.endswith(OPTIMIZED_SUFFIX):
                continue
            self.stdout.write(f'Affiche {ad.pk} : {ad.video.name}…')
            if optimize_ad_video(ad.pk):
                done += 1
        self.stdout.write(self.style.SUCCESS(f'{done} vidéo(s) optimisée(s).'))
