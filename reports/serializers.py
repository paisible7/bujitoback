from django.contrib.auth import get_user_model
from rest_framework import serializers

from core.serializers import PublicUUIDSerializerMixin
from parcels.media_urls import absolute_media_url
from users.roles import CLIENT_ROLES
from .models import Expense, SupportAutoMessage, SupportMessage, SupportQuickReply

User = get_user_model()


def _parse_client_ids(raw):
    """Accepte liste JSON, liste multipart, ou '1,2,3'."""
    if raw is None or raw == '':
        return []
    if isinstance(raw, list):
        values = raw
    else:
        text = str(raw).strip()
        if not text:
            return []
        if text.startswith('['):
            import json
            try:
                decoded = json.loads(text)
                values = decoded if isinstance(decoded, list) else [decoded]
            except (TypeError, ValueError):
                values = [p.strip() for p in text.split(',') if p.strip()]
        else:
            values = [p.strip() for p in text.split(',') if p.strip()]
    ids = []
    for item in values:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return list(dict.fromkeys(ids))


class ExpenseSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    clients = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=User.objects.filter(role__in=CLIENT_ROLES, is_active=True),
        required=False,
    )
    client_ids = serializers.SerializerMethodField()
    client_names = serializers.SerializerMethodField()
    clients_detail = serializers.SerializerMethodField()
    client_name = serializers.SerializerMethodField()
    client_email = serializers.SerializerMethodField()
    recorded_by = serializers.PrimaryKeyRelatedField(read_only=True)
    proof_image = serializers.ImageField(required=False, allow_null=True, write_only=True)
    proof_image_url = serializers.SerializerMethodField()

    class Meta:
        model = Expense
        fields = (
            'id', 'name', 'category', 'entry_type', 'description', 'amount',
            'currency', 'expense_date', 'clients', 'client_ids', 'client_names',
            'clients_detail', 'client_name', 'client_email',
            'recorded_by', 'proof_image', 'proof_image_url',
            'created_at', 'updated_at',
        )
        read_only_fields = (
            'id', 'client_ids', 'client_names', 'clients_detail',
            'client_name', 'client_email',
            'recorded_by', 'proof_image_url', 'created_at', 'updated_at',
        )

    def get_proof_image_url(self, obj):
        return absolute_media_url(
            obj.proof_image,
            self.context.get('request'),
            label=f'Expense #{obj.pk} proof',
        )

    def get_client_ids(self, obj):
        return list(obj.clients.values_list('pk', flat=True))

    def get_client_names(self, obj):
        return [
            (row.get('full_name') or row.get('email') or '').strip()
            for row in self.get_clients_detail(obj)
            if (row.get('full_name') or row.get('email'))
        ]

    def get_clients_detail(self, obj):
        rows = []
        for user in obj.clients.all():
            full_name = (getattr(user, 'full_name', '') or '').strip()
            rows.append({
                'id': user.pk,
                'full_name': full_name,
                'email': user.email or '',
                'phone_number': getattr(user, 'phone_number', '') or '',
                'city': getattr(user, 'city', '') or '',
            })
        return rows

    def get_client_name(self, obj):
        names = self.get_client_names(obj)
        return ', '.join(names) if names else None

    def get_client_email(self, obj):
        emails = [u.email for u in obj.clients.all() if u.email]
        return ', '.join(emails) if emails else None

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Le montant doit être supérieur à zéro.')
        return value

    def validate_currency(self, value):
        return (value or 'USD').strip().upper()

    def to_internal_value(self, data):
        raw_clients = None
        raw_legacy = None
        if hasattr(data, 'get'):
            raw_clients = data.get('clients')
            raw_legacy = data.get('client')
        if (raw_clients is None or raw_clients == '') and raw_legacy not in (None, ''):
            raw_clients = raw_legacy
        ids = _parse_client_ids(raw_clients)

        if hasattr(data, 'copy'):
            try:
                mutable = data.copy()
                mutable.setlist('clients', [str(i) for i in ids])
                data = mutable
            except Exception:
                pass
        elif isinstance(data, dict):
            data = dict(data)
            data['clients'] = ids

        return super().to_internal_value(data)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance is None and not attrs.get('proof_image'):
            raise serializers.ValidationError({
                'proof_image': (
                    'Ajoutez une preuve : photo du reçu ou capture '
                    'de la transaction.'
                ),
            })
        return attrs

    def create(self, validated_data):
        clients = validated_data.pop('clients', [])
        request = self.context.get('request')
        if request is not None:
            validated_data['recorded_by'] = request.user
        expense = super().create(validated_data)
        if clients:
            expense.clients.set(clients)
        return expense

    def update(self, instance, validated_data):
        clients = validated_data.pop('clients', None)
        expense = super().update(instance, validated_data)
        if clients is not None:
            expense.clients.set(clients)
        return expense


_AUDIO_EXTS = frozenset({
    'm4a', 'aac', 'mp3', 'ogg', 'oga', 'opus', 'wav', 'webm', 'caf', 'amr', '3gp',
})
_VIDEO_EXTS = frozenset({'mp4', 'm4v', 'mov', 'webm', '3gp', 'mkv'})


class SupportMessageSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    sender_name = serializers.SerializerMethodField()
    client_name = serializers.SerializerMethodField()
    client_email = serializers.SerializerMethodField()
    is_from_admin = serializers.SerializerMethodField()
    attachment_url = serializers.SerializerMethodField()
    attachment_name = serializers.SerializerMethodField()
    attachment_is_image = serializers.SerializerMethodField()
    attachment_is_video = serializers.SerializerMethodField()
    attachment_is_audio = serializers.SerializerMethodField()
    reply_to = serializers.SerializerMethodField()

    class Meta:
        model = SupportMessage
        fields = (
            'id', 'client', 'client_name', 'client_email',
            'sender', 'sender_name', 'is_from_admin',
            'body', 'attachment_url', 'attachment_name',
            'attachment_is_image', 'attachment_is_video', 'attachment_is_audio',
            'reply_to',
            'is_read', 'is_pinned', 'pinned_at', 'created_at',
        )
        read_only_fields = (
            'id', 'client', 'client_name', 'client_email',
            'sender', 'sender_name', 'is_from_admin',
            'attachment_url', 'attachment_name',
            'attachment_is_image', 'attachment_is_video', 'attachment_is_audio',
            'reply_to',
            'is_read', 'is_pinned', 'pinned_at', 'created_at',
        )

    def get_sender_name(self, obj):
        return (getattr(obj.sender, 'full_name', '') or '').strip() or obj.sender.email

    def get_client_name(self, obj):
        return (getattr(obj.client, 'full_name', '') or '').strip() or obj.client.email

    def get_client_email(self, obj):
        return getattr(obj.client, 'email', '') or ''

    def get_is_from_admin(self, obj):
        from users.roles import is_app_admin
        return is_app_admin(obj.sender)

    def get_attachment_url(self, obj):
        return absolute_media_url(
            obj.attachment,
            self.context.get('request'),
            label=f'SupportMessage #{obj.pk} attachment',
        )

    def get_attachment_name(self, obj):
        if not obj.attachment or not getattr(obj.attachment, 'name', None):
            return None
        import os
        return os.path.basename(str(obj.attachment.name))

    def get_attachment_is_image(self, obj):
        if obj.attachment_type:
            return obj.attachment_type == 'image'
        name = self.get_attachment_name(obj) or ''
        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        return ext in {'jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp', 'heic', 'heif'}

    def get_attachment_is_audio(self, obj):
        if obj.attachment_type:
            return obj.attachment_type == 'audio'
        name = self.get_attachment_name(obj) or ''
        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        return ext in _AUDIO_EXTS

    def get_attachment_is_video(self, obj):
        if obj.attachment_type:
            return obj.attachment_type == 'video'
        name = self.get_attachment_name(obj) or ''
        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        return ext in _VIDEO_EXTS

    def get_reply_to(self, obj):
        parent = getattr(obj, 'reply_to', None)
        if parent is None:
            return None
        from users.roles import is_app_admin
        import os
        name = None
        if parent.attachment and getattr(parent.attachment, 'name', None):
            name = os.path.basename(str(parent.attachment.name))
        ext = name.rsplit('.', 1)[-1].lower() if name and '.' in name else ''
        attachment_type = getattr(parent, 'attachment_type', '')
        body = (parent.body or '').strip()
        preview = body
        if not preview:
            if ext in _AUDIO_EXTS:
                preview = 'Note vocale'
            elif ext in {'jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp', 'heic', 'heif'}:
                preview = 'Photo'
            elif attachment_type == 'video' or ext in _VIDEO_EXTS:
                preview = 'Vidéo'
            elif name:
                preview = name
            else:
                preview = 'Message'
        return {
            'id': str(parent.uuid),
            'sender_name': (
                (getattr(parent.sender, 'full_name', '') or '').strip()
                or parent.sender.email
            ),
            'is_from_admin': is_app_admin(parent.sender),
            'body': body[:280],
            'preview': preview[:280],
            'attachment_is_image': (
                attachment_type == 'image'
                or (
                    not attachment_type
                    and ext in {
                        'jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp', 'heic', 'heif',
                    }
                )
            ),
            'attachment_is_audio': (
                attachment_type == 'audio'
                or (not attachment_type and ext in _AUDIO_EXTS)
            ),
            'attachment_is_video': (
                attachment_type == 'video'
                or (not attachment_type and ext in _VIDEO_EXTS)
            ),
        }


class SupportQuickReplySerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = SupportQuickReply
        fields = (
            'id',
            'label',
            'body',
            'language',
            'sort_order',
            'is_active',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'created_at', 'updated_at')


class SupportAutoMessageSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = SupportAutoMessage
        fields = (
            'id',
            'name',
            'body',
            'language',
            'trigger',
            'scheduled_time',
            'target',
            'is_active',
            'last_run_date',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'last_run_date', 'created_at', 'updated_at')
