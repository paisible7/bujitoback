from decimal import Decimal

from django.db.models import Avg, Count, F, Prefetch
from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.serializers import resolve_uuid_or_pk
from users.admin_permissions import PERM_SHOP, has_admin_permission

from .models import (
    ShopCartItem,
    ShopComment,
    ShopLike,
    ShopLoyaltySettings,
    ShopOrder,
    ShopProduct,
    ShopProductImage,
    ShopPromoSettings,
)
from .serializers import (
    ShopCartItemSerializer,
    ShopCommentSerializer,
    ShopLoyaltySettingsSerializer,
    ShopOrderSerializer,
    ShopProductDetailSerializer,
    ShopProductListSerializer,
    ShopProductWriteSerializer,
    ShopPromoSettingsSerializer,
    ShopProductImageSerializer,
)
from .services import (
    add_to_cart,
    cart_totals,
    checkout_from_cart,
    get_or_create_cart,
    update_cart_item,
)


def _liked_ids(user, products):
    if not user or not user.is_authenticated:
        return set()
    pks = [p.pk for p in products]
    return set(
        ShopLike.objects.filter(user=user, product_id__in=pks).values_list(
            'product_id', flat=True
        )
    )


class ShopProductViewSet(viewsets.ModelViewSet):
    parser_classes = [JSONParser, FormParser, MultiPartParser]
    lookup_url_kwarg = 'pk'

    def get_permissions(self):
        if self.action in ('list', 'retrieve', 'comments'):
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_queryset(self):
        qs = ShopProduct.objects.prefetch_related(
            Prefetch('images', queryset=ShopProductImage.objects.order_by('sort_order'))
        ).order_by('sort_order', '-created_at')
        user = self.request.user
        admin = user.is_authenticated and has_admin_permission(user, PERM_SHOP)
        # Admins: list with ?all=1 OR detail/write actions see drafts.
        show_all = admin and (
            self.action in ('retrieve', 'partial_update', 'update', 'destroy', 'image')
            or self.request.query_params.get('all') in ('1', 'true', 'yes')
        )
        if not show_all:
            qs = qs.filter(is_published=True)
        category = (self.request.query_params.get('category') or '').strip()
        if category:
            qs = qs.filter(category=category)
        return qs

    def get_serializer_class(self):
        if self.action in ('create', 'update', 'partial_update'):
            return ShopProductWriteSerializer
        if self.action == 'retrieve':
            return ShopProductDetailSerializer
        return ShopProductListSerializer

    def get_object(self):
        return resolve_uuid_or_pk(self.get_queryset(), self.kwargs['pk'])

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()
        page = self.paginate_queryset(qs)
        products = list(page if page is not None else qs)
        liked = _liked_ids(request.user, products)
        ser = self.get_serializer(
            products, many=True, context={'request': request, 'liked_ids': liked}
        )
        if page is not None:
            return self.get_paginated_response(ser.data)
        return Response(ser.data)

    def retrieve(self, request, *args, **kwargs):
        product = self.get_object()
        liked = _liked_ids(request.user, [product])
        ser = self.get_serializer(
            product, context={'request': request, 'liked_ids': liked}
        )
        return Response(ser.data)

    def create(self, request, *args, **kwargs):
        if not has_admin_permission(request.user, PERM_SHOP):
            return Response(status=status.HTTP_403_FORBIDDEN)
        ser = ShopProductWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        product = ser.save()
        self._save_images(product, request)
        return Response(
            ShopProductDetailSerializer(product, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )

    def partial_update(self, request, *args, **kwargs):
        if not has_admin_permission(request.user, PERM_SHOP):
            return Response(status=status.HTTP_403_FORBIDDEN)
        product = self.get_object()
        ser = ShopProductWriteSerializer(product, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        product = ser.save()
        self._save_images(product, request)
        return Response(
            ShopProductDetailSerializer(product, context={'request': request}).data
        )

    def update(self, request, *args, **kwargs):
        if not has_admin_permission(request.user, PERM_SHOP):
            return Response(status=status.HTTP_403_FORBIDDEN)
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        if not has_admin_permission(request.user, PERM_SHOP):
            return Response(status=status.HTTP_403_FORBIDDEN)
        self.get_object().delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _save_images(self, product, request):
        import json

        from core.images import normalize_uploaded_image

        files = list(request.FILES.getlist('images') or [])
        single = request.FILES.get('image')
        if single:
            files.append(single)
        if not files:
            return
        # Couleur de chaque nouvelle photo, dans le même ordre (JSON list).
        try:
            colors = json.loads(request.data.get('image_colors') or '[]')
            if not isinstance(colors, list):
                colors = []
        except (TypeError, ValueError):
            colors = []
        start = (
            product.images.order_by('-sort_order')
            .values_list('sort_order', flat=True)
            .first()
        )
        start = 0 if start is None else start + 1
        has_cover = product.images.filter(is_cover=True).exists()
        for idx, f in enumerate(files):
            color = str(colors[idx]).strip()[:60] if idx < len(colors) and colors[idx] else ''
            ShopProductImage.objects.create(
                product=product,
                image=normalize_uploaded_image(f),
                sort_order=start + idx,
                is_cover=(idx == 0 and not has_cover),
                color=color,
            )

    def _get_image(self, request, pk, image_id):
        if not has_admin_permission(request.user, PERM_SHOP):
            return None, Response(status=status.HTTP_403_FORBIDDEN)
        from django.core.exceptions import ValidationError

        product = self.get_object()
        try:
            image = product.images.filter(pk=image_id).first()
        except (ValidationError, ValueError):
            image = None
        if image is None:
            return None, Response(
                {'detail': 'Photo introuvable.'}, status=status.HTTP_404_NOT_FOUND
            )
        return image, None

    @action(
        detail=True,
        methods=['patch', 'delete'],
        url_path=r'images/(?P<image_id>[^/.]+)',
    )
    def image(self, request, pk=None, image_id=None):
        """Admin : modifier (couleur, couverture, ordre) ou supprimer une photo."""
        image, error = self._get_image(request, pk, image_id)
        if error is not None:
            return error
        product = image.product
        if request.method == 'DELETE':
            was_cover = image.is_cover
            image.image.delete(save=False)
            image.delete()
            if was_cover:
                nxt = product.images.order_by('sort_order').first()
                if nxt is not None:
                    nxt.is_cover = True
                    nxt.save(update_fields=['is_cover'])
            return Response(status=status.HTTP_204_NO_CONTENT)

        fields = []
        if 'color' in request.data:
            image.color = str(request.data.get('color') or '').strip()[:60]
            fields.append('color')
        if 'sort_order' in request.data:
            try:
                image.sort_order = max(0, int(request.data.get('sort_order')))
                fields.append('sort_order')
            except (TypeError, ValueError):
                return Response(
                    {'sort_order': 'Nombre attendu.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        if str(request.data.get('is_cover', '')).lower() in ('1', 'true', 'yes'):
            product.images.exclude(pk=image.pk).update(is_cover=False)
            image.is_cover = True
            fields.append('is_cover')
        if fields:
            image.save(update_fields=fields)
        return Response(
            ShopProductImageSerializer(image, context={'request': request}).data
        )

    @action(detail=True, methods=['post'], permission_classes=[IsAuthenticated])
    def like(self, request, pk=None):
        product = self.get_object()
        _, created = ShopLike.objects.get_or_create(
            product=product, user=request.user
        )
        if created:
            ShopProduct.objects.filter(pk=product.pk).update(
                likes_count=F('likes_count') + 1
            )
            product.refresh_from_db(fields=['likes_count'])
        return Response({'liked': True, 'likes_count': product.likes_count})

    @action(detail=True, methods=['post'], permission_classes=[IsAuthenticated])
    def unlike(self, request, pk=None):
        product = self.get_object()
        deleted, _ = ShopLike.objects.filter(
            product=product, user=request.user
        ).delete()
        if deleted:
            ShopProduct.objects.filter(pk=product.pk, likes_count__gt=0).update(
                likes_count=F('likes_count') - 1
            )
            product.refresh_from_db(fields=['likes_count'])
        return Response({'liked': False, 'likes_count': product.likes_count})

    @action(detail=True, methods=['get', 'post'])
    def comments(self, request, pk=None):
        product = self.get_object()
        if request.method == 'GET':
            qs = product.comments.select_related('user')[:50]
            return Response(ShopCommentSerializer(qs, many=True).data)
        if not request.user.is_authenticated:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        body = (request.data.get('body') or '').strip()
        if not body:
            return Response({'message': 'Commentaire vide.'}, status=400)
        rating = int(request.data.get('rating') or 5)
        comment = ShopComment.objects.create(
            product=product, user=request.user, body=body, rating=rating
        )
        agg = product.comments.aggregate(avg=Avg('rating'), cnt=Count('id'))
        product.rating_avg = agg['avg'] or Decimal('0')
        product.rating_count = agg['cnt'] or 0
        product.comments_count = product.rating_count
        product.save(
            update_fields=['rating_avg', 'rating_count', 'comments_count']
        )
        return Response(
            ShopCommentSerializer(comment).data, status=status.HTTP_201_CREATED
        )


class ShopCartView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        cart = get_or_create_cart(request.user)
        items = cart.items.select_related('product').prefetch_related(
            'product__images'
        )
        subtotal, discount, total = cart_totals(cart)
        return Response(
            {
                'items': ShopCartItemSerializer(
                    items, many=True, context={'request': request}
                ).data,
                'subtotal': str(subtotal),
                'discount_total': str(discount),
                'total': str(total),
            }
        )

    def post(self, request):
        try:
            item = add_to_cart(
                request.user,
                product_id=str(request.data.get('product_id') or ''),
                quantity=int(request.data.get('quantity') or 1),
                color=str(request.data.get('color') or ''),
                size=str(request.data.get('size') or ''),
            )
        except ShopProduct.DoesNotExist:
            return Response({'message': 'Article introuvable.'}, status=404)
        except ValueError as exc:
            return Response({'message': str(exc)}, status=400)
        return Response(
            ShopCartItemSerializer(item, context={'request': request}).data,
            status=201,
        )


class ShopCartItemView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, item_id):
        try:
            qty = request.data.get('quantity')
            item = update_cart_item(
                request.user,
                item_id,
                quantity=int(qty) if qty is not None else None,
            )
        except (ShopCartItem.DoesNotExist, ShopProduct.DoesNotExist):
            return Response({'message': 'Article introuvable.'}, status=404)
        except ValueError as exc:
            return Response({'message': str(exc)}, status=400)
        if item is None:
            return Response({'deleted': True})
        return Response(
            ShopCartItemSerializer(item, context={'request': request}).data
        )

    def delete(self, request, item_id):
        try:
            update_cart_item(request.user, item_id, quantity=0)
        except Exception:
            return Response({'message': 'Article introuvable.'}, status=404)
        return Response(status=204)


class ShopCheckoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        buy_now = None
        if request.data.get('product_id'):
            buy_now = {
                'product_id': str(request.data.get('product_id')),
                'quantity': int(request.data.get('quantity') or 1),
                'color': str(request.data.get('color') or ''),
                'size': str(request.data.get('size') or ''),
            }
        try:
            order = checkout_from_cart(
                request.user,
                delivery_city=str(request.data.get('delivery_city') or ''),
                delivery_phone=str(request.data.get('delivery_phone') or ''),
                delivery_note=str(request.data.get('delivery_note') or ''),
                buy_now_item=buy_now,
            )
        except ValueError as exc:
            return Response({'message': str(exc)}, status=400)
        except ShopProduct.DoesNotExist:
            return Response({'message': 'Article introuvable.'}, status=404)
        return Response(
            ShopOrderSerializer(order, context={'request': request}).data,
            status=201,
        )


class ShopOrderViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated]
    serializer_class = ShopOrderSerializer

    def get_queryset(self):
        qs = ShopOrder.objects.prefetch_related('items').order_by('-created_at')
        if has_admin_permission(
            self.request.user, PERM_SHOP
        ) and self.request.query_params.get(
            'all'
        ) in ('1', 'true'):
            return qs
        return qs.filter(user=self.request.user)

    def get_object(self):
        return resolve_uuid_or_pk(self.get_queryset(), self.kwargs['pk'])


@api_view(['GET', 'PATCH'])
@permission_classes([IsAuthenticated])
def shop_promo_settings(request):
    obj = ShopPromoSettings.load()
    if request.method == 'GET':
        return Response(ShopPromoSettingsSerializer(obj).data)
    if not has_admin_permission(request.user, PERM_SHOP):
        return Response(status=403)
    ser = ShopPromoSettingsSerializer(obj, data=request.data, partial=True)
    ser.is_valid(raise_exception=True)
    ser.save()
    return Response(ser.data)


@api_view(['GET', 'PATCH'])
@permission_classes([IsAuthenticated])
def shop_loyalty_settings(request):
    obj = ShopLoyaltySettings.load()
    if request.method == 'GET':
        return Response(ShopLoyaltySettingsSerializer(obj).data)
    if not has_admin_permission(request.user, PERM_SHOP):
        return Response(status=403)
    ser = ShopLoyaltySettingsSerializer(obj, data=request.data, partial=True)
    ser.is_valid(raise_exception=True)
    ser.save()
    return Response(ser.data)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def shop_admin_stats(request):
    if not has_admin_permission(request.user, PERM_SHOP):
        return Response(status=403)
    return Response(
        {
            'published_count': ShopProduct.objects.filter(is_published=True).count(),
            'draft_count': ShopProduct.objects.filter(is_published=False).count(),
            'orders_pending': ShopOrder.objects.filter(
                status='pending_payment'
            ).count(),
            'orders_paid': ShopOrder.objects.filter(status__in=('paid', 'fulfilling')).count(),
        }
    )
