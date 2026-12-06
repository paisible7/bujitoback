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


class ShopProductImagesTests(APITestCase):
    def setUp(self):
        import tempfile

        from django.test import override_settings

        self._media = tempfile.TemporaryDirectory()
        self._override = override_settings(MEDIA_ROOT=self._media.name)
        self._override.enable()
        self.admin = User.objects.create_user(
            email='shop-img@example.com',
            password='test-password-123',
            role='admin',
            admin_permissions=['shop'],
            permissions_restricted=True,
        )
        self.client.force_authenticate(self.admin)
        self.product = ShopProduct.objects.create(
            category=ShopCategory.CHINA_SALE,
            name='Tee',
            price='10.00',
            colors=['Noir', 'Blanc'],
            is_published=True,
        )

    def tearDown(self):
        self._override.disable()
        self._media.cleanup()

    @staticmethod
    def _png(name):
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        buf = BytesIO()
        Image.new('RGB', (20, 20), (10, 10, 10)).save(buf, format='PNG')
        return SimpleUploadedFile(name, buf.getvalue(), content_type='image/png')

    def _upload(self, names, colors):
        import json

        return self.client.patch(
            f'/api/shop/products/{self.product.pk}/',
            {
                'images': [self._png(n) for n in names],
                'image_colors': json.dumps(colors),
            },
            format='multipart',
        )

    def _images(self):
        res = self.client.get(f'/api/shop/products/{self.product.pk}/')
        self.assertEqual(res.status_code, 200)
        return res.json()['images']

    def test_multiple_photos_with_colors_and_cover(self):
        self.assertEqual(self._upload(['a.png', 'b.png', 'c.png'], ['Noir', 'Blanc', '']).status_code, 200)
        imgs = self._images()
        self.assertEqual([i['color'] for i in imgs], ['Noir', 'Blanc', ''])
        self.assertEqual([i['is_cover'] for i in imgs], [True, False, False])

        # Un second envoi s'ajoute à la suite, sans voler la couverture.
        self._upload(['d.png'], ['Blanc'])
        imgs = self._images()
        self.assertEqual(len(imgs), 4)
        self.assertEqual(sum(i['is_cover'] for i in imgs), 1)
        self.assertEqual(imgs[-1]['color'], 'Blanc')

    def test_set_cover_change_color_and_delete(self):
        self._upload(['a.png', 'b.png'], ['', ''])
        first, second = self._images()
        url = f'/api/shop/products/{self.product.pk}/images/{second["id"]}/'
        res = self.client.patch(url, {'is_cover': True, 'color': 'Blanc'}, format='json')
        self.assertEqual(res.status_code, 200)
        imgs = {i['id']: i for i in self._images()}
        self.assertTrue(imgs[second['id']]['is_cover'])
        self.assertFalse(imgs[first['id']]['is_cover'])
        self.assertEqual(imgs[second['id']]['color'], 'Blanc')

        # Supprimer la couverture : l'autre photo devient couverture.
        self.assertEqual(self.client.delete(url).status_code, 204)
        imgs = self._images()
        self.assertEqual(len(imgs), 1)
        self.assertTrue(imgs[0]['is_cover'])

    def test_image_actions_require_shop_permission(self):
        self._upload(['a.png'], [''])
        image_id = self._images()[0]['id']
        other = User.objects.create_user(
            email='orders-img@example.com',
            password='test-password-123',
            role='admin',
            admin_permissions=['orders'],
            permissions_restricted=True,
        )
        self.client.force_authenticate(other)
        url = f'/api/shop/products/{self.product.pk}/images/{image_id}/'
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.client.force_authenticate(self.admin)
        bad = f'/api/shop/products/{self.product.pk}/images/not-a-uuid/'
        self.assertEqual(self.client.delete(bad).status_code, 404)
