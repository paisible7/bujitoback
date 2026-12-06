import json
from datetime import datetime

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers

from core.serializers import PublicUUIDSerializerMixin
from parcels.media_urls import absolute_media_url
from .models import AD_SCREEN_KEYS, Advertisement


def parse_screens(value):
    if value is None or value == '':
        return ['home']
    if isinstance(value, list):
        # QueryDict peut envelopper la liste : [['home']]
        if len(value) == 1 and isinstance(value[0], list):
            raw = value[0]
        else:
            raw = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return ['home']
        try:
            decoded = json.loads(text)
            raw = decoded if isinstance(decoded, list) else [text]
        except json.JSONDecodeError:
            raw = [s.strip() for s in text.split(',') if s.strip()]
    else:
        raw = [value]
    cleaned = []
    for item in raw:
        key = str(item).strip().lower()
        if key in AD_SCREEN_KEYS and key not in cleaned:
            cleaned.append(key)
    return cleaned or ['home']


def parse_optional_datetime(value):
    if value in (None, '', 'null'):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if not text:
            return None
        dt = parse_datetime(text)
        if dt is None:
            for fmt in (
                '%Y-%m-%dT%H:%M:%S',
                '%Y-%m-%dT%H:%M',
                '%Y-%m-%d %H:%M',
                '%Y-%m-%d',
            ):
                try:
                    dt = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
        if dt is None:
            raise serializers.ValidationError('Date/heure invalide.')
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


class ScreensField(serializers.Field):
    """Accepte liste JSON, string JSON ou CSV (multipart-friendly)."""

    def to_representation(self, value):
        return parse_screens(value)

    def to_internal_value(self, data):
        return parse_screens(data)


def _as_plain_dict(data):
    """Évite les pièges QueryDict (listes imbriquées) pour le multipart."""
    if data is None:
        return {}
    if hasattr(data, 'lists'):
        plain = {}
        for key, values in data.lists():
            plain[key] = values[-1] if values else ''
        return plain
    if hasattr(data, 'copy'):
        try:
            return dict(data.copy())
        except Exception:
            pass
    return dict(data)


class AdvertisementSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()
    video_url = serializers.SerializerMethodField()
    media_type = serializers.SerializerMethodField()
    screens = ScreensField(required=False)
    starts_at = serializers.DateTimeField(
        required=False,
        allow_null=True,
        input_formats=[
            'iso-8601',
            '%Y-%m-%dT%H:%M:%S',
            '%Y-%m-%dT%H:%M',
            '%Y-%m-%d %H:%M',
            '%Y-%m-%d',
        ],
    )
    ends_at = serializers.DateTimeField(
        required=False,
        allow_null=True,
        input_formats=[
            'iso-8601',
            '%Y-%m-%dT%H:%M:%S',
            '%Y-%m-%dT%H:%M',
            '%Y-%m-%d %H:%M',
            '%Y-%m-%d',
        ],
    )

    class Meta:
        model = Advertisement
        fields = (
            'id',
            'title',
            'image',
            'image_url',
            'video',
            'video_url',
            'media_type',
            'sort_order',
            'is_active',
            'screens',
            'starts_at',
            'ends_at',
            'created_at',
            'updated_at',
        )
        read_only_fields = (
            'created_at',
            'updated_at',
            'image_url',
            'video_url',
            'media_type',
        )
        extra_kwargs = {
            'image': {'write_only': True, 'required': False},
            'video': {'write_only': True, 'required': False},
        }

    def get_image_url(self, obj):
        if not obj.image:
            return ''
        return absolute_media_url(
            obj.image,
            self.context.get('request'),
            label=f'Ad #{obj.pk}',
        )

    def get_video_url(self, obj):
        if not obj.video:
            return ''
        return absolute_media_url(
            obj.video,
            self.context.get('request'),
            label=f'Ad video #{obj.pk}',
        )

    def get_media_type(self, obj):
        if obj.video:
            return 'video'
        if obj.image:
            return 'image'
        return 'none'

    VIDEO_EXTENSIONS = {'.mp4', '.m4v', '.mov', '.webm', '.mkv', '.3gp'}

    def validate_image(self, value):
        if not value:
            return value
        from core.images import normalize_uploaded_image

        return normalize_uploaded_image(value)

    def validate_video(self, value):
        if not value:
            return value
        import os

        from django.conf import settings

        ext = os.path.splitext(getattr(value, 'name', '') or '')[1].lower()
        ctype = (getattr(value, 'content_type', '') or '').lower()
        if ext not in self.VIDEO_EXTENSIONS and not ctype.startswith('video/'):
            raise serializers.ValidationError(
                'Format vidéo non pris en charge (MP4, MOV ou WebM).'
            )
        max_mb = int(getattr(settings, 'AD_VIDEO_MAX_MB', 100))
        if value.size > max_mb * 1024 * 1024:
            raise serializers.ValidationError(
                f'Vidéo trop lourde ({value.size // (1024 * 1024)} Mo, maximum {max_mb} Mo).'
            )
        return value

    def validate(self, attrs):
        starts = attrs.get(
            'starts_at',
            getattr(self.instance, 'starts_at', None) if self.instance else None,
        )
        ends = attrs.get(
            'ends_at',
            getattr(self.instance, 'ends_at', None) if self.instance else None,
        )
        if starts and ends and ends < starts:
            raise serializers.ValidationError(
                {'ends_at': 'La fin doit être après le début.'}
            )

        image = attrs.get('image', serializers.empty)
        video = attrs.get('video', serializers.empty)
        has_new_image = image is not serializers.empty and image
        has_new_video = video is not serializers.empty and video
        if self.instance is None:
            if not has_new_image and not has_new_video:
                raise serializers.ValidationError(
                    {'media': 'Image ou vidéo obligatoire.'}
                )
        else:
            final_image = (
                image
                if image is not serializers.empty
                else self.instance.image
            )
            final_video = (
                video
                if video is not serializers.empty
                else self.instance.video
            )
            # Si on envoie une vidéo, on peut retirer l'image (et inversement).
            if has_new_video and image is serializers.empty:
                attrs['image'] = None
                final_image = None
            if has_new_image and video is serializers.empty:
                attrs['video'] = None
                final_video = None
            if not final_image and not final_video:
                raise serializers.ValidationError(
                    {'media': 'Image ou vidéo obligatoire.'}
                )
        return attrs

    def to_internal_value(self, data):
        mutable = _as_plain_dict(data)
        if 'starts_at' in mutable:
            mutable['starts_at'] = parse_optional_datetime(mutable.get('starts_at'))
        if 'ends_at' in mutable:
            mutable['ends_at'] = parse_optional_datetime(mutable.get('ends_at'))
        if hasattr(data, 'get') and data.get('image') is not None:
            mutable['image'] = data.get('image')
        if hasattr(data, 'get') and data.get('video') is not None:
            mutable['video'] = data.get('video')
        return super().to_internal_value(mutable)

    def create(self, validated_data):
        validated_data['screens'] = parse_screens(validated_data.get('screens'))
        return super().create(validated_data)

    def update(self, instance, validated_data):
        if 'screens' in validated_data:
            validated_data['screens'] = parse_screens(validated_data.get('screens'))
        return super().update(instance, validated_data)
