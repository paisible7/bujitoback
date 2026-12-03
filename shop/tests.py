from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APITestCase

from payments.models import Payment, PaymentMethod
from users.salary_accrual import monthly_collections_usd

from .models import ShopCategory, ShopOrder, ShopProduct


User = get_user_model()


class ShopAdminPermissionTests(APITestCase):
    def setUp(self):
        self.shop_admin = User.objects.create_user(
            email='shop-admin@example.com',
            password='test-password-123',
            role='admin',
            admin_permissions=['shop'],
            permissions_restricted=True,
        )
        self.orders_admin = User.objects.create_user(
            email='orders-admin@example.com',
            password='test-password-123',
            role='admin',
            admin_permissions=['orders'],
            permissions_restricted=True,
        )

    def test_shop_permission_controls_admin_operations(self):
        self.client.force_authenticate(self.orders_admin)
        self.assertEqual(self.client.get('/api/shop/admin-stats/').status_code, 403)
        self.assertEqual(
            self.client.post('/api/shop/products/', {}).status_code,
            403,
        )

        self.client.force_authenticate(self.shop_admin)
        self.assertEqual(self.client.get('/api/shop/admin-stats/').status_code, 200)

    def test_only_shop_permission_can_list_unpublished_products(self):
        ShopProduct.objects.create(
            category=ShopCategory.CHINA_SALE,
            name='Published',
            price='10.00',
            is_published=True,
        )
        ShopProduct.objects.create(
            category=ShopCategory.CHINA_SALE,
            name='Draft',
            price='12.00',
            is_published=False,
        )

        self.client.force_authenticate(self.orders_admin)
        response = self.client.get('/api/shop/products/?all=1')
        self.assertEqual(response.status_code, 200)
        products = (
            response.data.get('results', response.data)
            if isinstance(response.data, dict)
            else response.data
        )
        self.assertEqual(
            [product['name'] for product in products],
            ['Published'],
        )

        self.client.force_authenticate(self.shop_admin)
        response = self.client.get('/api/shop/products/?all=1')
        self.assertEqual(response.status_code, 200)
        products = (
            response.data.get('results', response.data)
            if isinstance(response.data, dict)
            else response.data
        )
        self.assertCountEqual(
            [product['name'] for product in products],
            ['Published', 'Draft'],
        )

    def test_paid_shop_orders_are_attributed_to_shop_service(self):
        order = ShopOrder.objects.create(
            user=self.shop_admin,
            status='paid',
            total='25.00',
        )
        method = PaymentMethod.objects.create(name='Test', code='test-shop')
        Payment.objects.create(
            user=self.shop_admin,
            shop_order=order,
            amount='25.00',
            currency='USD',
            reference='shop-salary-test',
            method=method,
            status='completed',
            provider_raw_response={'type': 'shop'},
        )

        now = timezone.now()
        totals = monthly_collections_usd(
            start=now - timedelta(minutes=5),
            end=now + timedelta(minutes=5),
        )

        self.assertEqual(totals['shop'], 25)
