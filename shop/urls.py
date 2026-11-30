from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    ShopCartItemView,
    ShopCartView,
    ShopCheckoutView,
    ShopOrderViewSet,
    ShopProductViewSet,
    shop_admin_stats,
    shop_loyalty_settings,
    shop_promo_settings,
)

router = DefaultRouter()
router.register(r'products', ShopProductViewSet, basename='shop-product')
router.register(r'orders', ShopOrderViewSet, basename='shop-order')

urlpatterns = [
    path('', include(router.urls)),
    path('cart/', ShopCartView.as_view(), name='shop-cart'),
    path('cart/items/<str:item_id>/', ShopCartItemView.as_view(), name='shop-cart-item'),
    path('checkout/', ShopCheckoutView.as_view(), name='shop-checkout'),
    path('promo-settings/', shop_promo_settings, name='shop-promo-settings'),
    path('loyalty-settings/', shop_loyalty_settings, name='shop-loyalty-settings'),
    path('admin-stats/', shop_admin_stats, name='shop-admin-stats'),
]
