"""Boutique e-commerce additive (catalogue, panier, commandes, engagement)."""
from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.models import PublicUUIDModel, UUIDPrimaryModel


class ShopCategory(models.TextChoices):
    ABANDONED = 'abandoned', _('Colis abandonnés')
    CHINA_SALE = 'china_sale', _('En vente en Chine')
    LOCAL_DEALS = 'local_deals', _('Bon prix / Sur place')


class FulfillmentMode(models.TextChoices):
    WAREHOUSE = 'warehouse', _('Entrepôt Chine')
    LOCAL = 'local', _('Livraison locale')


def fulfillment_for_category(category: str) -> str:
    if category == ShopCategory.LOCAL_DEALS:
        return FulfillmentMode.LOCAL
    return FulfillmentMode.WAREHOUSE


class ShopProduct(PublicUUIDModel):
    category = models.CharField(
        max_length=32,
        choices=ShopCategory.choices,
        db_index=True,
        verbose_name=_('Rubrique'),
    )
    name = models.CharField(max_length=200, verbose_name=_('Nom'))
    description = models.TextField(blank=True, default='', verbose_name=_('Détails'))
    price = models.DecimalField(
        max_digits=12, decimal_places=2, verbose_name=_('Prix')
    )
    compare_at_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name=_('Prix barré'),
    )
    discount_percent = models.PositiveSmallIntegerField(
        default=0,
        validators=[MaxValueValidator(100)],
        verbose_name=_('Réduction %'),
    )
    badge = models.CharField(max_length=40, blank=True, default='', verbose_name=_('Badge'))
    stock = models.PositiveIntegerField(default=0, verbose_name=_('Stock'))
    colors = models.JSONField(default=list, blank=True, verbose_name=_('Couleurs'))
    sizes = models.JSONField(default=list, blank=True, verbose_name=_('Tailles'))
    rating_avg = models.DecimalField(
        max_digits=3,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(0), MaxValueValidator(5)],
        verbose_name=_('Note moyenne'),
    )
    rating_count = models.PositiveIntegerField(default=0, verbose_name=_('Nb notes'))
    likes_count = models.PositiveIntegerField(default=0, verbose_name=_('Likes'))
    comments_count = models.PositiveIntegerField(default=0, verbose_name=_('Commentaires'))
    is_published = models.BooleanField(default=False, db_index=True, verbose_name=_('Publié'))
    sort_order = models.PositiveIntegerField(default=0, verbose_name=_('Ordre'))
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['sort_order', '-created_at']
        verbose_name = _('Article boutique')
        verbose_name_plural = _('Articles boutique')

    def __str__(self):
        return self.name

    @property
    def fulfillment_mode(self) -> str:
        return fulfillment_for_category(self.category)

    def effective_price(self) -> Decimal:
        if self.discount_percent and self.discount_percent > 0:
            factor = Decimal(100 - self.discount_percent) / Decimal(100)
            return (self.price * factor).quantize(Decimal('0.01'))
        return self.price


class ShopProductImage(UUIDPrimaryModel):
    product = models.ForeignKey(
        ShopProduct, on_delete=models.CASCADE, related_name='images'
    )
    image = models.ImageField(upload_to='shop/products/%Y/%m/')
    sort_order = models.PositiveIntegerField(default=0)
    is_cover = models.BooleanField(default=False)
    # Couleur du produit montrée sur cette photo (une des valeurs de
    # ShopProduct.colors), vide = photo générale / autre angle.
    color = models.CharField(max_length=60, blank=True, default='')

    class Meta:
        ordering = ['sort_order', 'pk']


class ShopLike(models.Model):
    product = models.ForeignKey(
        ShopProduct, on_delete=models.CASCADE, related_name='likes'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='shop_likes'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('product', 'user')


class ShopComment(PublicUUIDModel):
    product = models.ForeignKey(
        ShopProduct, on_delete=models.CASCADE, related_name='comments'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='shop_comments'
    )
    body = models.TextField()
    rating = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(1), MaxValueValidator(5)]
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class ShopCart(PublicUUIDModel):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='shop_cart',
    )
    updated_at = models.DateTimeField(auto_now=True)


class ShopCartItem(PublicUUIDModel):
    cart = models.ForeignKey(ShopCart, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(ShopProduct, on_delete=models.CASCADE)
    color = models.CharField(max_length=64, blank=True, default='')
    size = models.CharField(max_length=64, blank=True, default='')
    quantity = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        unique_together = ('cart', 'product', 'color', 'size')


class ShopOrderStatus(models.TextChoices):
    PENDING_PAYMENT = 'pending_payment', _('En attente de paiement')
    PAID = 'paid', _('Payée')
    FULFILLING = 'fulfilling', _('En traitement')
    SHIPPED = 'shipped', _('Expédiée / en livraison')
    COMPLETED = 'completed', _('Terminée')
    CANCELLED = 'cancelled', _('Annulée')


class ShopOrder(PublicUUIDModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='shop_orders',
    )
    status = models.CharField(
        max_length=32,
        choices=ShopOrderStatus.choices,
        default=ShopOrderStatus.PENDING_PAYMENT,
        db_index=True,
    )
    fulfillment_mode = models.CharField(
        max_length=16,
        choices=FulfillmentMode.choices,
        default=FulfillmentMode.WAREHOUSE,
    )
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'))
    discount_total = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0')
    )
    total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'))
    currency = models.CharField(max_length=8, default='USD')
    delivery_city = models.CharField(max_length=120, blank=True, default='')
    delivery_phone = models.CharField(max_length=40, blank=True, default='')
    delivery_note = models.TextField(blank=True, default='')
    # Lien optionnel vers commande/colis entrepôt (rubriques Chine).
    warehouse_order_id = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class ShopOrderItem(PublicUUIDModel):
    order = models.ForeignKey(ShopOrder, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(
        ShopProduct, on_delete=models.SET_NULL, null=True, blank=True
    )
    product_name = models.CharField(max_length=200)
    category = models.CharField(max_length=32)
    color = models.CharField(max_length=64, blank=True, default='')
    size = models.CharField(max_length=64, blank=True, default='')
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2)


class ShopPromoSettings(models.Model):
    """Singleton : délai d'interstitiel boutique (secondes)."""

    interstitial_delay_seconds = models.PositiveIntegerField(
        default=45,
        verbose_name=_('Délai pub boutique (s)'),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Réglages pubs boutique')

    @classmethod
    def load(cls) -> 'ShopPromoSettings':
        obj = cls.objects.first()
        if obj is None:
            obj = cls.objects.create()
        return obj


class ShopLoyaltySettings(models.Model):
    """Singleton : avantages clients 5★ (boutique + logistique étendue)."""

    enabled = models.BooleanField(default=True)
    min_stars = models.PositiveSmallIntegerField(default=5)
    # Groupage / expédition : réduction % à partir d'un poids (kg).
    shipping_discount_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    shipping_min_kg = models.DecimalField(
        max_digits=8, decimal_places=2, default=Decimal('0')
    )
    # Transfert d'argent : réduction % à partir d'un montant USD.
    transfer_discount_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    transfer_min_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0')
    )
    # Grosses commandes boutique.
    shop_order_discount_percent = models.PositiveSmallIntegerField(
        default=0, validators=[MaxValueValidator(100)]
    )
    shop_order_min_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0')
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Avantages 5★ boutique')

    @classmethod
    def load(cls) -> 'ShopLoyaltySettings':
        obj = cls.objects.first()
        if obj is None:
            obj = cls.objects.create()
        return obj
