from django.contrib import admin

from .models import (
    ShopCart,
    ShopComment,
    ShopLoyaltySettings,
    ShopOrder,
    ShopOrderItem,
    ShopProduct,
    ShopProductImage,
    ShopPromoSettings,
)


class ShopProductImageInline(admin.TabularInline):
    model = ShopProductImage
    extra = 0


@admin.register(ShopProduct)
class ShopProductAdmin(admin.ModelAdmin):
    list_display = (
        'name',
        'category',
        'price',
        'stock',
        'is_published',
        'likes_count',
    )
    list_filter = ('category', 'is_published')
    search_fields = ('name',)
    inlines = [ShopProductImageInline]


class ShopOrderItemInline(admin.TabularInline):
    model = ShopOrderItem
    extra = 0
    readonly_fields = (
        'product_name',
        'category',
        'color',
        'size',
        'quantity',
        'unit_price',
        'line_total',
    )


@admin.register(ShopOrder)
class ShopOrderAdmin(admin.ModelAdmin):
    list_display = ('uuid', 'user', 'status', 'fulfillment_mode', 'total', 'created_at')
    list_filter = ('status', 'fulfillment_mode')
    inlines = [ShopOrderItemInline]


admin.site.register(ShopCart)
admin.site.register(ShopComment)
admin.site.register(ShopPromoSettings)
admin.site.register(ShopLoyaltySettings)
