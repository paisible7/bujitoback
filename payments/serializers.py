from rest_framework import serializers
from core.serializers import PublicUUIDSerializerMixin
from parcels.media_urls import absolute_media_url
from .models import PaymentMethod, Payment, SavedPaymentMethod


def _payment_meta(obj):
    raw = obj.provider_raw_response
    return raw if isinstance(raw, dict) else {}


class SavedPaymentMethodSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = SavedPaymentMethod
        fields = ['id', 'type', 'label', 'last_four', 'phone_number', 'is_default']
        read_only_fields = ['id']


class PaymentMethodSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = PaymentMethod
        fields = ['id', 'name', 'code', 'is_active', 'icon_url']


class PaymentSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    method = serializers.SerializerMethodField()
    order = serializers.SerializerMethodField()
    expedition = serializers.SerializerMethodField()
    shop_order = serializers.SerializerMethodField()
    redirect_url = serializers.ReadOnlyField(source='payment_url')
    user_email = serializers.SerializerMethodField()
    client_name = serializers.SerializerMethodField()
    proof_image_url = serializers.SerializerMethodField()
    qr_image_url = serializers.SerializerMethodField()
    is_transfer = serializers.SerializerMethodField()
    is_expedition = serializers.SerializerMethodField()
    is_shop = serializers.SerializerMethodField()
    beneficiary_name = serializers.SerializerMethodField()
    beneficiary_phone = serializers.SerializerMethodField()
    note = serializers.SerializerMethodField()
    purpose = serializers.SerializerMethodField()
    qr_provider = serializers.SerializerMethodField()
    recharge_amount = serializers.SerializerMethodField()
    recharge_fee = serializers.SerializerMethodField()
    recharge_fee_rate = serializers.SerializerMethodField()
    money_transfer_fee = serializers.SerializerMethodField()
    money_transfer_fee_rate = serializers.SerializerMethodField()
    service_amount = serializers.SerializerMethodField()
    processing_fee = serializers.SerializerMethodField()
    processing_fee_rate = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = [
            'id',
            'user',
            'order',
            'expedition',
            'shop_order',
            'amount',
            'currency',
            'method',
            'status',
            'created_at',
            'reference',
            'redirect_url',
            'user_email',
            'client_name',
            'proof_image_url',
            'qr_image_url',
            'is_transfer',
            'is_expedition',
            'is_shop',
            'beneficiary_name',
            'beneficiary_phone',
            'note',
            'purpose',
            'qr_provider',
            'recharge_amount',
            'recharge_fee',
            'recharge_fee_rate',
            'money_transfer_fee',
            'money_transfer_fee_rate',
            'service_amount',
            'processing_fee',
            'processing_fee_rate',
        ]
        read_only_fields = [
            'reference',
            'status',
            'created_at',
            'proof_image_url',
            'qr_image_url',
            'qr_provider',
        ]

    def get_method(self, obj):
        # Flutter expects a string value like 'orange_money', not the FK id.
        return getattr(obj.method, 'code', None) or ''

    @staticmethod
    def _public_fk_id(related):
        if related is None:
            return None
        public = getattr(related, 'uuid', None)
        return str(public) if public is not None else related.pk

    def get_order(self, obj):
        return self._public_fk_id(obj.order)

    def get_expedition(self, obj):
        return self._public_fk_id(obj.expedition)

    def get_shop_order(self, obj):
        return self._public_fk_id(obj.shop_order)

    def get_user_email(self, obj):
        return getattr(obj.user, 'email', None)

    def get_client_name(self, obj):
        name = (getattr(obj.user, 'full_name', '') or '').strip()
        return name or getattr(obj.user, 'email', '')

    def get_proof_image_url(self, obj):
        return absolute_media_url(
            obj.proof_image,
            self.context.get('request'),
            label=f'Payment #{obj.pk} proof',
        )

    def get_qr_image_url(self, obj):
        return absolute_media_url(
            obj.qr_image,
            self.context.get('request'),
            label=f'Payment #{obj.pk} qr',
        )

    def get_qr_provider(self, obj):
        return (_payment_meta(obj).get('qr_provider') or '').strip() or None

    def get_is_transfer(self, obj):
        meta = _payment_meta(obj)
        if meta.get('type') == 'money_transfer':
            return True
        ref = (obj.reference or '')
        return obj.order_id is None and obj.expedition_id is None and ref.startswith('TRF')

    def get_is_expedition(self, obj):
        meta = _payment_meta(obj)
        if meta.get('type') == 'expedition':
            return True
        return obj.expedition_id is not None

    def get_is_shop(self, obj):
        meta = _payment_meta(obj)
        if meta.get('type') == 'shop':
            return True
        return obj.shop_order_id is not None

    def get_beneficiary_name(self, obj):
        return (_payment_meta(obj).get('beneficiary_name') or '').strip() or None

    def get_beneficiary_phone(self, obj):
        return (_payment_meta(obj).get('beneficiary_phone') or '').strip() or None

    def get_note(self, obj):
        return (_payment_meta(obj).get('note') or '').strip() or None

    def get_purpose(self, obj):
        return (_payment_meta(obj).get('purpose') or '').strip() or None

    def get_recharge_amount(self, obj):
        return _payment_meta(obj).get('recharge_amount')

    def get_recharge_fee(self, obj):
        return _payment_meta(obj).get('recharge_fee')

    def get_recharge_fee_rate(self, obj):
        return _payment_meta(obj).get('recharge_fee_rate')

    def get_money_transfer_fee(self, obj):
        return _payment_meta(obj).get('money_transfer_fee')

    def get_money_transfer_fee_rate(self, obj):
        return _payment_meta(obj).get('money_transfer_fee_rate')

    def get_service_amount(self, obj):
        meta = _payment_meta(obj)
        return meta.get('service_amount') or meta.get('recharge_amount')

    def get_processing_fee(self, obj):
        meta = _payment_meta(obj)
        return meta.get('processing_fee') or meta.get('recharge_fee')

    def get_processing_fee_rate(self, obj):
        meta = _payment_meta(obj)
        return meta.get('processing_fee_rate') or meta.get('recharge_fee_rate')
