"""Logique métier boutique : panier, checkout, fulfillment hybride."""
from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.serializers import resolve_uuid_or_pk

from .models import (
    FulfillmentMode,
    ShopCart,
    ShopCartItem,
    ShopLoyaltySettings,
    ShopOrder,
    ShopOrderItem,
    ShopOrderStatus,
    ShopProduct,
    fulfillment_for_category,
)


def get_or_create_cart(user) -> ShopCart:
    cart, _ = ShopCart.objects.get_or_create(user=user)
    return cart


def add_to_cart(
    user,
    *,
    product_id: str,
    quantity: int = 1,
    color: str = '',
    size: str = '',
) -> ShopCartItem:
    product = resolve_uuid_or_pk(
        ShopProduct.objects.filter(is_published=True),
        product_id,
    )
    if product.stock < quantity:
        raise ValueError('Stock insuffisant.')
    cart = get_or_create_cart(user)
    unit = product.effective_price()
    item, created = ShopCartItem.objects.get_or_create(
        cart=cart,
        product=product,
        color=color or '',
        size=size or '',
        defaults={'quantity': quantity, 'unit_price': unit},
    )
    if not created:
        item.quantity += quantity
        item.unit_price = unit
        item.save(update_fields=['quantity', 'unit_price'])
    return item


def update_cart_item(user, item_id: str, *, quantity: int | None = None) -> ShopCartItem | None:
    cart = get_or_create_cart(user)
    item = resolve_uuid_or_pk(cart.items.select_related('product'), item_id)
    if quantity is not None:
        if quantity <= 0:
            item.delete()
            return None
        if item.product.stock < quantity:
            raise ValueError('Stock insuffisant.')
        item.quantity = quantity
        item.unit_price = item.product.effective_price()
        item.save(update_fields=['quantity', 'unit_price'])
    return item


def cart_totals(cart: ShopCart) -> tuple[Decimal, Decimal, Decimal]:
    subtotal = Decimal('0')
    for item in cart.items.select_related('product'):
        subtotal += item.unit_price * item.quantity
    discount = _shop_loyalty_discount(cart.user, subtotal)
    total = max(subtotal - discount, Decimal('0'))
    return subtotal, discount, total


def _shop_loyalty_discount(user, subtotal: Decimal) -> Decimal:
    settings = ShopLoyaltySettings.load()
    if not settings.enabled:
        return Decimal('0')
    stars = int(getattr(user, 'stars', 0) or 0)
    if stars < settings.min_stars:
        return Decimal('0')
    if settings.shop_order_discount_percent <= 0:
        return Decimal('0')
    if subtotal < settings.shop_order_min_amount:
        return Decimal('0')
    pct = Decimal(settings.shop_order_discount_percent) / Decimal(100)
    return (subtotal * pct).quantize(Decimal('0.01'))


@transaction.atomic
def checkout_from_cart(
    user,
    *,
    delivery_city: str = '',
    delivery_phone: str = '',
    delivery_note: str = '',
    buy_now_item: dict | None = None,
) -> ShopOrder:
    """
    Crée une ShopOrder depuis le panier, ou un achat immédiat
    (buy_now_item = {product_id, quantity, color, size}).
    """
    lines: list[tuple[ShopProduct, str, str, int, Decimal]] = []

    if buy_now_item:
        product = resolve_uuid_or_pk(
            ShopProduct.objects.filter(is_published=True),
            buy_now_item['product_id'],
        )
        qty = int(buy_now_item.get('quantity') or 1)
        if product.stock < qty:
            raise ValueError('Stock insuffisant.')
        lines.append(
            (
                product,
                buy_now_item.get('color') or '',
                buy_now_item.get('size') or '',
                qty,
                product.effective_price(),
            )
        )
    else:
        cart = get_or_create_cart(user)
        items = list(cart.items.select_related('product'))
        if not items:
            raise ValueError('Panier vide.')
        for item in items:
            if not item.product.is_published or item.product.stock < item.quantity:
                raise ValueError(f'Stock insuffisant pour {item.product.name}.')
            lines.append(
                (
                    item.product,
                    item.color,
                    item.size,
                    item.quantity,
                    item.product.effective_price(),
                )
            )

    modes = {fulfillment_for_category(p.category) for p, *_ in lines}
    # Si mixte, priorité warehouse (articles Chine traités comme entrepôt).
    fulfillment = (
        FulfillmentMode.WAREHOUSE
        if FulfillmentMode.WAREHOUSE in modes
        else FulfillmentMode.LOCAL
    )

    subtotal = sum((unit * qty for *_, qty, unit in lines), Decimal('0'))
    discount = _shop_loyalty_discount(user, subtotal)
    total = max(subtotal - discount, Decimal('0'))

    order = ShopOrder.objects.create(
        user=user,
        status=ShopOrderStatus.PENDING_PAYMENT,
        fulfillment_mode=fulfillment,
        subtotal=subtotal,
        discount_total=discount,
        total=total,
        delivery_city=delivery_city or getattr(user, 'city', '') or '',
        delivery_phone=delivery_phone or str(getattr(user, 'phone_number', '') or ''),
        delivery_note=delivery_note or '',
    )
    for product, color, size, qty, unit in lines:
        ShopOrderItem.objects.create(
            order=order,
            product=product,
            product_name=product.name,
            category=product.category,
            color=color,
            size=size,
            quantity=qty,
            unit_price=unit,
            line_total=(unit * qty).quantize(Decimal('0.01')),
        )

    if not buy_now_item:
        cart = get_or_create_cart(user)
        cart.items.all().delete()

    return order


@transaction.atomic
def mark_shop_order_paid(order: ShopOrder) -> ShopOrder:
    order = ShopOrder.objects.select_for_update().select_related('user').get(pk=order.pk)
    if order.status == ShopOrderStatus.PAID:
        return order
    if order.status == ShopOrderStatus.CANCELLED:
        raise ValueError('Commande annulée.')

    for item in order.items.select_related('product'):
        if item.product_id:
            product = ShopProduct.objects.select_for_update().get(pk=item.product_id)
            product.stock = max(0, product.stock - item.quantity)
            product.save(update_fields=['stock'])

    order.status = ShopOrderStatus.PAID
    order.paid_at = timezone.now()
    order.save(update_fields=['status', 'paid_at', 'updated_at'])

    if order.fulfillment_mode == FulfillmentMode.WAREHOUSE:
        _create_warehouse_intake(order)
        order.status = ShopOrderStatus.FULFILLING
        order.save(update_fields=['status', 'warehouse_order_id', 'updated_at'])
    else:
        order.status = ShopOrderStatus.FULFILLING
        order.save(update_fields=['status', 'updated_at'])

    return order


def _create_warehouse_intake(order: ShopOrder) -> None:
    """Crée une Order parcels minimale pour le flux entrepôt Chine."""
    from parcels.models import Order as ParcelOrder

    china_items = [
        i for i in order.items.all() if i.category in ('abandoned', 'china_sale')
    ]
    if not china_items:
        return

    lines = []
    for item in china_items:
        detail = item.product_name
        extras = ', '.join(x for x in (item.color, item.size) if x)
        if extras:
            detail = f'{detail} ({extras})'
        lines.append(f'{item.quantity}× {detail}')

    parcel_order = ParcelOrder.objects.create(
        user=order.user,
        origin=ParcelOrder.ORIGIN_SHOP,
        status='processing',
        quote_ready=False,
        total_amount=0,
        client_name=order.user.full_name or '',
        client_phone=order.delivery_phone or str(order.user.phone_number or ''),
        city=order.delivery_city or getattr(order.user, 'city', '') or '',
        product_links=' | '.join(lines)[:2000],
        quantity=sum(i.quantity for i in china_items),
        comment=f'Boutique #{order.uuid} — {order.delivery_note}'[:2000],
    )
    order.warehouse_order_id = parcel_order.pk
