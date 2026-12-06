from rest_framework import serializers

from core.serializers import PublicUUIDSerializerMixin
from parcels.media_urls import absolute_media_url

from .models import (
    ShopCartItem,
    ShopComment,
    ShopLoyaltySettings,
    ShopOrder,
    ShopOrderItem,
    ShopProduct,
    ShopProductImage,
    ShopPromoSettings,
)


class ShopProductImageSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()

    class Meta:
        model = ShopProductImage
        fields = ('id', 'url', 'sort_order', 'is_cover', 'color')

    def get_url(self, obj):
        return absolute_media_url(
            obj.image, self.context.get('request'), label='shop_image'
        )


class ShopProductListSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    cover_url = serializers.SerializerMethodField()
    liked = serializers.SerializerMethodField()
    effective_price = serializers.SerializerMethodField()
    fulfillment_mode = serializers.CharField(read_only=True)

    class Meta:
        model = ShopProduct
        fields = (
            'id',
            'category',
            'name',
            'price',
            'compare_at_price',
            'discount_percent',
            'effective_price',
            'badge',
            'stock',
            'rating_avg',
            'rating_count',
            'likes_count',
            'comments_count',
            'is_published',
            'cover_url',
            'liked',
            'fulfillment_mode',
            'sort_order',
        )

    def get_cover_url(self, obj):
        cover = next((i for i in obj.images.all() if i.is_cover), None)
        if cover is None:
            cover = obj.images.first()
        if cover is None:
            return None
        return absolute_media_url(
            cover.image, self.context.get('request'), label='shop_cover'
        )

    def get_liked(self, obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return False
        liked_ids = self.context.get('liked_ids')
        if liked_ids is not None:
            return obj.pk in liked_ids
        return obj.likes.filter(user=request.user).exists()

    def get_effective_price(self, obj):
        return str(obj.effective_price())


class ShopProductDetailSerializer(ShopProductListSerializer):
    images = ShopProductImageSerializer(many=True, read_only=True)
    colors = serializers.JSONField()
    sizes = serializers.JSONField()
    description = serializers.CharField()

    class Meta(ShopProductListSerializer.Meta):
        fields = ShopProductListSerializer.Meta.fields + (
            'description',
            'colors',
            'sizes',
            'images',
        )


class ShopProductWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShopProduct
        fields = (
            'category',
            'name',
            'description',
            'price',
            'compare_at_price',
            'discount_percent',
            'badge',
            'stock',
            'colors',
            'sizes',
            'is_published',
            'sort_order',
        )


class ShopCommentSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    user_name = serializers.SerializerMethodField()

    class Meta:
        model = ShopComment
        fields = ('id', 'body', 'rating', 'user_name', 'created_at')
        read_only_fields = fields

    def get_user_name(self, obj):
        return obj.user.full_name or obj.user.email


class ShopCartItemSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    product = ShopProductListSerializer(read_only=True)
    product_id = serializers.CharField(write_only=True)
    line_total = serializers.SerializerMethodField()

    class Meta:
        model = ShopCartItem
        fields = (
            'id',
            'product',
            'product_id',
            'color',
            'size',
            'quantity',
            'unit_price',
            'line_total',
        )
        read_only_fields = ('unit_price',)

    def get_line_total(self, obj):
        return str((obj.unit_price * obj.quantity).quantize(obj.unit_price))


class ShopOrderItemSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    class Meta:
        model = ShopOrderItem
        fields = (
            'id',
            'product_name',
            'category',
            'color',
            'size',
            'quantity',
            'unit_price',
            'line_total',
        )


class ShopOrderSerializer(PublicUUIDSerializerMixin, serializers.ModelSerializer):
    items = ShopOrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = ShopOrder
        fields = (
            'id',
            'status',
            'fulfillment_mode',
            'subtotal',
            'discount_total',
            'total',
            'currency',
            'delivery_city',
            'delivery_phone',
            'delivery_note',
            'warehouse_order_id',
            'items',
            'created_at',
            'paid_at',
        )


class ShopPromoSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShopPromoSettings
        fields = ('interstitial_delay_seconds', 'updated_at')
        read_only_fields = ('updated_at',)


class ShopLoyaltySettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShopLoyaltySettings
        fields = (
            'enabled',
            'min_stars',
            'shipping_discount_percent',
            'shipping_min_kg',
            'transfer_discount_percent',
            'transfer_min_amount',
            'shop_order_discount_percent',
            'shop_order_min_amount',
            'updated_at',
        )
        read_only_fields = ('updated_at',)
