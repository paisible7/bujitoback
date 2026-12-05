from io import BytesIO
from tempfile import TemporaryDirectory
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.test import APIClient

from pricing.models import BusinessSettings
from users.models import CustomUser

from .expedition_utils import build_expedition_quote, parcel_shipping_category
from .fulfillment import provision_order_parcels
from .models import Order, OrderImage, Parcel
from .quote_utils import parse_product_items
from .serializers import OrderQuoteSerializer


class OrderQuoteSerializerTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="photo@example.com",
            password="test-password",
        )
        self.signal_notification = patch(
            "parcels.signals.send_fcm_notification",
        )
        self.signal_admin_notification = patch(
            "parcels.signals.notify_admins",
        )
        self.signal_notification.start()
        self.signal_admin_notification.start()
        self.addCleanup(self.signal_notification.stop)
        self.addCleanup(self.signal_admin_notification.stop)

    def test_photo_only_order_can_receive_quote(self):
        order = Order.objects.create(user=self.user)
        serializer = OrderQuoteSerializer(
            order,
            data={
                "product_items": [
                    {
                        "description": "Produit présenté sur la photo",
                        "quantity": 2,
                        "price": "12.50",
                    }
                ],
                "withdrawal_fee": "5.00",
                "commission_fee": "2.50",
                "expected_parcel_count": 3,
            },
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)
        quoted_order = serializer.save()

        self.assertTrue(quoted_order.quote_ready)
        self.assertEqual(quoted_order.status, "pending")
        self.assertEqual(quoted_order.expected_parcel_count, 3)
        self.assertEqual(quoted_order.total_amount, Decimal("32.50"))
        self.assertEqual(quoted_order.commission_fee, Decimal("2.50"))
        items = parse_product_items(quoted_order.product_links)
        self.assertEqual(items[0]["description"], "Produit présenté sur la photo")
        self.assertEqual(items[0]["url"], "")

    def test_admin_can_patch_quote_by_public_uuid(self):
        """Régression UUID : PATCH /api/orders/<uuid>/ doit établir le devis."""
        order = Order.objects.create(user=self.user)
        admin = CustomUser.objects.create_user(
            email="quote-admin@example.com",
            password="test-password",
            role="admin",
            is_staff=True,
        )
        client = APIClient()
        client.force_authenticate(admin)

        response = client.patch(
            reverse("order-detail", kwargs={"pk": str(order.uuid)}),
            {
                "product_items": [
                    {
                        "description": "Article devis",
                        "quantity": 1,
                        "price": "3.00",
                    }
                ],
                "withdrawal_fee": "3.00",
                "commission_fee": "7.00",
                "expected_parcel_count": 2,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(str(response.data["id"]), str(order.uuid))
        self.assertTrue(response.data["quote_ready"])
        # total = lignes (3) + retrait (3) + commission (7) — hors multiplication colis
        self.assertEqual(Decimal(str(response.data["total_amount"])), Decimal("13.00"))
        order.refresh_from_db()
        self.assertTrue(order.quote_ready)
        self.assertEqual(order.expected_parcel_count, 2)


class OrderPhotoUploadTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="order-photo@example.com",
            password="test-password",
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _image(self, name):
        image = BytesIO()
        Image.new("RGB", (8, 8), color=(255, 200, 0)).save(image, format="JPEG")
        return SimpleUploadedFile(name, image.getvalue(), content_type="image/jpeg")

    def test_admin_can_add_and_replace_photos_while_saving_quote(self):
        import json

        admin = CustomUser.objects.create_user(
            email="quote-photo-admin@example.com",
            password="test-password-123",
            role="admin",
            is_staff=True,
        )
        order = Order.objects.create(user=self.user)
        old_image = OrderImage.objects.create(
            order=order,
            image=self._image("client-photo.jpg"),
            package_index=0,
        )
        self.client.force_authenticate(admin)

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                response = self.client.patch(
                    reverse("order-detail", kwargs={"pk": str(order.uuid)}),
                    {
                        "product_items": json.dumps([
                            {
                                "url": "https://shop.example/item",
                                "description": "Article",
                                "quantity": "1",
                                "price": "12.00",
                                "package_index": "0",
                            }
                        ]),
                        "withdrawal_fee": "2.00",
                        "commission_fee": "1.00",
                        "expected_parcel_count": "1",
                        "keep_image_ids": str(old_image.uuid),
                        "keep_image_package_indexes": f"{old_image.uuid}:0",
                        "image_package_indexes": "0",
                        "images": self._image("admin-photo.jpg"),
                    },
                    format="multipart",
                )
                self.assertEqual(response.status_code, 200, response.data)
                order.refresh_from_db()
                added_image = order.images.exclude(pk=old_image.pk).get()
                replace_response = self.client.patch(
                    reverse("order-detail", kwargs={"pk": str(order.uuid)}),
                    {
                        "product_items": json.dumps([
                            {
                                "url": "https://shop.example/item",
                                "description": "Article",
                                "quantity": "1",
                                "price": "12.00",
                                "package_index": "0",
                            }
                        ]),
                        "withdrawal_fee": "2.00",
                        "commission_fee": "1.00",
                        "expected_parcel_count": "1",
                        "keep_image_ids": str(added_image.uuid),
                        "keep_image_package_indexes": f"{added_image.uuid}:0",
                        "image_package_indexes": "0",
                        "images": self._image("admin-replacement.jpg"),
                    },
                    format="multipart",
                )

        self.assertEqual(replace_response.status_code, 200, replace_response.data)
        order.refresh_from_db()
        self.assertTrue(order.quote_ready)
        self.assertEqual(order.images.count(), 2)
        self.assertEqual(
            set(order.images.values_list("package_index", flat=True)),
            {0},
        )
        self.assertFalse(order.images.filter(pk=old_image.pk).exists())

    def test_order_creation_accepts_single_and_multiple_photo_field_names(self):
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                response = self.client.post(
                    reverse("order-list-create"),
                    {
                        "client_name": "Photo Client",
                        "images": [self._image("product-1.jpg"), self._image("product-2.jpg")],
                    },
                    format="multipart",
                )

                self.assertEqual(response.status_code, 201, response.data)
                order = Order.objects.get(uuid=response.data["id"])
                self.assertEqual(order.images.count(), 2)
                self.assertTrue(all(image.image.storage.exists(image.image.name) for image in order.images.all()))

    def test_order_creation_with_packages_and_photos(self):
        """Mimique l'envoi Flutter: packages JSON + images multipart."""
        import json

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                packages = json.dumps(
                    [
                        {
                            "description": "Produit sur photo",
                            "comment": "Produit sur photo",
                            "links": [],
                        }
                    ]
                )
                response = self.client.post(
                    reverse("order-list-create"),
                    {
                        "client_name": "Photo Client",
                        "city": "Kinshasa",
                        "country": "CD",
                        "packages": packages,
                        "expected_parcel_count": "1",
                        "quantity": "1",
                        "image_package_indexes": "0",
                        "images": self._image("package-photo.jpg"),
                    },
                    format="multipart",
                )

                self.assertEqual(response.status_code, 201, response.data)
                order = Order.objects.get(uuid=response.data["id"])
                self.assertEqual(order.images.count(), 1)
                self.assertEqual(order.images.first().package_index, 0)
                self.assertEqual(order.expected_parcel_count, 1)
                self.assertTrue(
                    order.images.first().image.storage.exists(
                        order.images.first().image.name
                    )
                )


class ComputerExpeditionPricingTests(TestCase):
    def test_computer_parcels_are_charged_per_piece_without_weight(self):
        parcels = [
            Parcel.objects.create(
                tracking_number=f'COMPUTER-{index}',
                description='Ordinateur portable',
            )
            for index in (1, 2)
        ]

        self.assertEqual(parcel_shipping_category(parcels[0]), 'computer')
        quote = build_expedition_quote(
            parcels=parcels,
            mode='bujito_digital',
            transport_mode='air',
            settings=BusinessSettings.load(),
        )

        self.assertEqual(quote['shipping_category'], 'computer')
        self.assertEqual(quote['shipping_fee'], 200.0)
        self.assertEqual(quote['total_due_now'], 200.0)


class OrderStatusSyncTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="sync@example.com",
            password="test-password",
        )
        self.signal_notification = patch("parcels.signals.send_fcm_notification")
        self.signal_admin_notification = patch("parcels.signals.notify_admins")
        self.signal_notification.start()
        self.signal_admin_notification.start()
        self.addCleanup(self.signal_notification.stop)
        self.addCleanup(self.signal_admin_notification.stop)

    def test_order_status_follows_parcel_progression(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("20.00"),
            expected_parcel_count=1,
        )
        provision_order_parcels(order.pk, notify=False)
        order.refresh_from_db()
        self.assertEqual(order.status, "processing")

        parcel = order.parcels.get()
        parcel.status = "pending"
        parcel.save(update_fields=["status", "last_updated"])
        order.refresh_from_db()
        self.assertEqual(order.status, "processing")

        parcel.status = "in_transit"
        parcel.save(update_fields=["status", "last_updated"])
        order.refresh_from_db()
        self.assertEqual(order.status, "shipped")

        parcel.status = "delivered"
        parcel.save(update_fields=["status", "last_updated"])
        order.refresh_from_db()
        self.assertEqual(order.status, "delivered")

    def test_manual_order_status_is_rejected_when_parcels_exist(self):
        admin = CustomUser.objects.create_user(
            email="admin-sync@example.com",
            password="test-password",
            role="admin",
            is_staff=True,
        )
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("20.00"),
            expected_parcel_count=1,
        )
        provision_order_parcels(order.pk, notify=False)
        client = APIClient()
        client.force_authenticate(admin)

        response = client.patch(
            reverse("order-detail", kwargs={"pk": order.pk}),
            {"status": "shipped"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.status, "processing")


class ParcelProvisioningTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="client@example.com",
            password="test-password",
            full_name="Client Test",
            phone_number="+243810001234",
        )
        self._patch_notification = patch(
            "parcels.signals.send_fcm_notification",
        )
        self._patch_admin_notification = patch(
            "parcels.signals.notify_admins",
        )
        self.signal_notification = self._patch_notification.start()
        self.signal_admin_notification = self._patch_admin_notification.start()
        self.addCleanup(self._patch_notification.stop)
        self.addCleanup(self._patch_admin_notification.stop)

    def test_shop_intake_order_does_not_send_purchase_quote_notifications(self):
        order = Order.objects.create(
            user=self.user,
            origin=Order.ORIGIN_SHOP,
            status="processing",
            quote_ready=False,
            total_amount=Decimal("0.00"),
            comment="Boutique #shop-order",
        )

        self.assertEqual(order.origin, Order.ORIGIN_SHOP)
        self.signal_notification.assert_not_called()
        self.signal_admin_notification.assert_not_called()

    def test_provisioning_is_idempotent(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("45.00"),
            expected_parcel_count=3,
        )

        first = provision_order_parcels(order.pk, notify=False)
        second = provision_order_parcels(order.pk, notify=False)

        self.assertEqual(first.created_count, 3)
        self.assertEqual(second.created_count, 0)
        self.assertEqual(order.parcels.count(), 3)
        self.assertEqual(
            set(order.parcels.values_list("order_sequence", flat=True)),
            {1, 2, 3},
        )
        self.assertEqual(
            set(order.parcels.values_list("status", flat=True)),
            {"awaiting_arrival"},
        )
        # Commander ne génère plus de n° de suivi automatiquement.
        self.assertEqual(
            order.parcels.filter(tracking_number__isnull=True).count(),
            3,
        )
        order.refresh_from_db()
        self.assertEqual(order.status, "processing")

    def test_warehouse_arrival_notifies_client_and_admins(self):
        from .models import Parcel

        order = Order.objects.create(
            user=self.user,
            status="processing",
            quote_ready=True,
            total_amount=Decimal("10.00"),
            expected_parcel_count=1,
        )
        parcel = Parcel.objects.create(
            order=order,
            tracking_number="BUJ-ARRIVE-1",
            status="awaiting_arrival",
        )
        self.signal_notification.reset_mock()
        self.signal_admin_notification.reset_mock()
        parcel.status = "pending"
        parcel.save()

        self.signal_notification.assert_called()
        client_call = self.signal_notification.call_args
        self.assertEqual(client_call.args[0], self.user)
        self.assertIn("entrepôt", client_call.args[1])
        self.signal_admin_notification.assert_called()
        admin_call = self.signal_admin_notification.call_args
        self.assertIn("entrepôt", admin_call.args[0])

    def test_warehouse_arrival_notifies_via_phone_without_order(self):
        from .models import Parcel

        client = CustomUser.objects.create_user(
            email="arrive-phone@example.com",
            password="test-password",
            phone_number="+243900000099",
        )
        parcel = Parcel.objects.create(
            tracking_number="BUJ-ARRIVE-PHONE",
            status="awaiting_arrival",
            client_phone="+243900000099",
            client_name="Phone Client",
        )
        self.signal_notification.reset_mock()
        self.signal_admin_notification.reset_mock()
        parcel.status = "pending"
        parcel.save()

        self.signal_notification.assert_called()
        self.assertEqual(self.signal_notification.call_args.args[0], client)
        self.assertIn("entrepôt", self.signal_notification.call_args.args[1])
        self.signal_admin_notification.assert_called()

    def test_generated_parcels_become_groupable_after_arrival(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("45.00"),
            expected_parcel_count=2,
        )
        provision_order_parcels(order.pk, notify=False)
        # Attribution des n° à l'arrivée (plus de génération auto au paiement).
        for index, parcel in enumerate(order.parcels.order_by("order_sequence"), start=1):
            parcel.tracking_number = f"BUJ-GROUP-{index}"
            parcel.save(update_fields=["tracking_number"])
        tracking_numbers = list(
            order.parcels.values_list("tracking_number", flat=True)
        )
        client = APIClient()
        client.force_authenticate(self.user)

        before_arrival = client.post(
            reverse("parcel-group"),
            {"tracking_numbers": tracking_numbers},
            format="json",
        )
        self.assertEqual(before_arrival.status_code, 400)

        order.parcels.update(status="pending")
        after_arrival = client.post(
            reverse("parcel-group"),
            {"tracking_numbers": tracking_numbers},
            format="json",
        )
        self.assertEqual(after_arrival.status_code, 201)

    def test_import_updates_generated_parcel_without_duplicate(self):
        admin = CustomUser.objects.create_user(
            email="admin@example.com",
            password="test-password",
            role="admin",
            is_staff=True,
        )
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("45.00"),
            expected_parcel_count=2,
        )
        provision_order_parcels(order.pk, notify=False)
        generated = order.parcels.get(order_sequence=1)
        self.assertIsNone(generated.tracking_number)
        client = APIClient()
        client.force_authenticate(admin)

        response = client.post(
            reverse("parcel-bulk-import"),
            {
                "parcels": [
                    {
                        "tracking_number": "SUPPLIER-TRACK-001",
                        "status": "pending",
                        "order": order.pk,
                        "order_sequence": 1,
                    }
                ]
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(order.parcels.count(), 2)
        generated.refresh_from_db()
        self.assertEqual(generated.tracking_number, "SUPPLIER-TRACK-001")
        self.assertFalse(generated.supplier_tracking_number)
        self.assertEqual(generated.status, "pending")


class OrderPaginationTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="orders-page@example.com",
            password="test-password",
        )
        self.signal_notification = patch("parcels.signals.send_fcm_notification")
        self.signal_admin_notification = patch("parcels.signals.notify_admins")
        self.signal_notification.start()
        self.signal_admin_notification.start()
        self.addCleanup(self.signal_notification.stop)
        self.addCleanup(self.signal_admin_notification.stop)
        for i in range(25):
            Order.objects.create(
                user=self.user,
                status="pending" if i % 2 == 0 else "shipped",
            )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_orders_without_page_use_default_page_size(self):
        # La pagination est toujours active (20 par défaut).
        response = self.client.get(reverse("order-list-create"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 25)
        self.assertEqual(len(response.data["results"]), 20)

    def test_orders_with_page_are_paginated(self):
        response = self.client.get(
            reverse("order-list-create"),
            {"page": 1, "page_size": 10},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 25)
        self.assertEqual(len(response.data["results"]), 10)

    def test_orders_status_filter_with_pagination(self):
        response = self.client.get(
            reverse("order-list-create"),
            {"page": 1, "page_size": 50, "status": "pending"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 13)
        self.assertTrue(
            all(item["status"] == "pending" for item in response.data["results"])
        )


class UuidLookupRegressionTests(TestCase):
    """Régressions UUID : groupage, MCO, frais d'expédition."""

    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="uuid-client@example.com",
            password="test-password",
        )
        self.admin = CustomUser.objects.create_user(
            email="uuid-admin@example.com",
            password="test-password",
            role="admin",
            is_staff=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.signal_notification = patch("parcels.signals.send_fcm_notification")
        self.signal_admin_notification = patch("parcels.signals.notify_admins")
        self.signal_notification.start()
        self.signal_admin_notification.start()
        self.addCleanup(self.signal_notification.stop)
        self.addCleanup(self.signal_admin_notification.stop)

    def test_groupage_parcel_decision_accepts_public_uuid(self):
        from .models import Consolidation, ConsolidationParcelDecision

        p1 = Parcel.objects.create(
            tracking_number="BUJ-UUID-1",
            description="A",
            status="pending",
        )
        p2 = Parcel.objects.create(
            tracking_number="BUJ-UUID-2",
            description="B",
            status="pending",
        )
        group = Consolidation.objects.create(user=self.user, status="pending")
        group.parcels.set([p1, p2])

        response = self.client.patch(
            reverse("consolidation-detail", kwargs={"pk": str(group.uuid)}),
            {"parcel_id": str(p1.uuid), "decision": "accepted"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        decision = ConsolidationParcelDecision.objects.get(
            consolidation=group, parcel=p1
        )
        self.assertEqual(decision.decision, "accepted")

    def test_grouping_list_can_filter_groups_with_validated_parcels(self):
        from .models import Consolidation, ConsolidationParcelDecision

        validated_parcel = Parcel.objects.create(
            tracking_number="BUJ-VALIDATED-1",
            description="A",
            status="pending",
        )
        pending_parcel = Parcel.objects.create(
            tracking_number="BUJ-PENDING-1",
            description="B",
            status="pending",
        )
        validated_group = Consolidation.objects.create(
            user=self.user,
            status="pending",
        )
        validated_group.parcels.add(validated_parcel)
        ConsolidationParcelDecision.objects.create(
            consolidation=validated_group,
            parcel=validated_parcel,
            decision="accepted",
        )
        Consolidation.objects.create(
            user=self.user,
            status="pending",
        ).parcels.add(pending_parcel)

        response = self.client.get(
            reverse("consolidation-list"),
            {"decision": "accepted"},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(
            response.data["results"][0]["id"],
            str(validated_group.uuid),
        )

    def test_shipment_bulk_status_accepts_public_uuid(self):
        from .models import ShipmentBatch

        batch = ShipmentBatch.objects.create(
            code="MCO-UUID-1",
            status="open",
            total_weight_kg=Decimal("7.00"),
        )
        response = self.client.post(
            reverse("shipment-bulk-status"),
            {"ids": [str(batch.uuid)], "status": "shipped"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["updated_count"], 1)
        batch.refresh_from_db()
        self.assertEqual(batch.status, "shipped")

    def test_shipment_batch_accepts_extended_mco_statuses(self):
        from .models import ShipmentBatch

        allowed = {c[0] for c in ShipmentBatch.STATUS_CHOICES}
        self.assertTrue(
            {
                "open",
                "ready",
                "shipped",
                "in_transit",
                "arrived",
                "out_for_delivery",
                "delivered",
                "closed",
                "exception",
            }.issubset(allowed)
        )
        batch = ShipmentBatch.objects.create(
            code="MCO-STATUS-2",
            status="open",
            total_weight_kg=Decimal("8.00"),
        )
        for status_code in ("ready", "in_transit", "arrived", "out_for_delivery"):
            response = self.client.post(
                reverse("shipment-bulk-status"),
                {"ids": [str(batch.uuid)], "status": status_code},
                format="json",
            )
            self.assertEqual(response.status_code, 200, response.data)
            batch.refresh_from_db()
            self.assertEqual(batch.status, status_code)

    def test_expedition_detail_and_transfer_fee_by_uuid(self):
        from .models import ExpeditionRequest

        parcel = Parcel.objects.create(
            tracking_number="BUJ-FEE-1",
            description="Fee parcel",
            status="pending",
        )
        exp = ExpeditionRequest.objects.create(
            user=self.user,
            mode="other_forwarder",
            status="quoted",
            forwarder_address="Adresse test",
            grouping_fee=Decimal("10.00"),
            forwarder_delivery_fee=Decimal("0.00"),
            total_due_now=Decimal("10.00"),
        )
        exp.parcels.add(parcel)

        detail = self.client.get(
            reverse("expedition-detail", kwargs={"pk": str(exp.uuid)})
        )
        self.assertEqual(detail.status_code, 200, detail.data)
        self.assertEqual(str(detail.data["id"]), str(exp.uuid))

        patched = self.client.patch(
            reverse("expedition-detail", kwargs={"pk": str(exp.uuid)}),
            {"forwarder_delivery_fee": "25.00"},
            format="json",
        )
        self.assertEqual(patched.status_code, 200, patched.data)
        exp.refresh_from_db()
        self.assertEqual(exp.status, "awaiting_payment")
        self.assertEqual(exp.forwarder_delivery_fee, Decimal("25.00"))
        self.assertEqual(exp.total_due_now, Decimal("35.00"))


class ShipmentReceptionPermissionTests(TestCase):
    def setUp(self):
        from .models import ShipmentBatch

        self.reception = CustomUser.objects.create_user(
            email="reception@example.com",
            password="test-password",
            role="admin",
            permissions_restricted=True,
            admin_permissions=["shipments_reception"],
        )
        self.full_admin = CustomUser.objects.create_user(
            email="ship-admin@example.com",
            password="test-password",
            role="admin",
        )
        self.client = APIClient()
        self.arrived = ShipmentBatch.objects.create(
            code="MCO-ARR-1",
            status="arrived",
            total_weight_kg=Decimal("12.00"),
        )
        self.open_batch = ShipmentBatch.objects.create(
            code="MCO-OPEN-1",
            status="open",
            total_weight_kg=Decimal("10.00"),
        )
        self.signal_notification = patch("parcels.signals.send_fcm_notification")
        self.signal_admin_notification = patch("parcels.signals.notify_admins")
        self.signal_notification.start()
        self.signal_admin_notification.start()
        self.addCleanup(self.signal_notification.stop)
        self.addCleanup(self.signal_admin_notification.stop)

    def test_reception_lists_only_arrived(self):
        self.client.force_authenticate(self.reception)
        response = self.client.get(reverse("shipment-list-create"))
        self.assertEqual(response.status_code, 200, response.data)
        codes = [b["code"] for b in response.data["results"]]
        self.assertIn("MCO-ARR-1", codes)
        self.assertNotIn("MCO-OPEN-1", codes)

    def test_reception_can_mark_picked_up_only(self):
        self.client.force_authenticate(self.reception)
        ok = self.client.patch(
            reverse("shipment-detail", kwargs={"pk": str(self.arrived.uuid)}),
            {"status": "out_for_delivery"},
            format="json",
        )
        self.assertEqual(ok.status_code, 200, ok.data)
        self.arrived.refresh_from_db()
        self.assertEqual(self.arrived.status, "out_for_delivery")

        denied = self.client.patch(
            reverse("shipment-detail", kwargs={"pk": str(self.open_batch.uuid)}),
            {"status": "out_for_delivery"},
            format="json",
        )
        self.assertEqual(denied.status_code, 403)

        generate = self.client.post(reverse("shipment-generate"), {}, format="json")
        self.assertEqual(generate.status_code, 403)

        bulk = self.client.post(
            reverse("shipment-bulk-status"),
            {"ids": [str(self.arrived.uuid)], "status": "delivered"},
            format="json",
        )
        self.assertEqual(bulk.status_code, 403)

    def test_full_admin_sees_all_batches(self):
        self.client.force_authenticate(self.full_admin)
        response = self.client.get(reverse("shipment-list-create"))
        self.assertEqual(response.status_code, 200, response.data)
        codes = [b["code"] for b in response.data["results"]]
        self.assertIn("MCO-ARR-1", codes)
        self.assertIn("MCO-OPEN-1", codes)


class ParcelPrivacyAndAdminReadTests(TestCase):
    """Suivi global sans fuite de données personnelles + lectures admin."""

    def setUp(self):
        self.client = APIClient()
        self.owner = CustomUser.objects.create_user(
            email="owner-privacy@example.com",
            password="pass12345",
            role="client",
            phone_number="+243 810 000 111",
        )
        self.stranger = CustomUser.objects.create_user(
            email="stranger-privacy@example.com",
            password="pass12345",
            role="client",
            phone_number="+243 899 999 222",
        )
        self.admin = CustomUser.objects.create_user(
            email="admin-privacy@example.com",
            password="pass12345",
            role="admin",
        )
        order = Order.objects.create(user=self.owner)
        self.parcel = Parcel.objects.create(
            order=order,
            tracking_number="BUJ0111",
            client_name="Client Prive",
            client_phone="+243 810 000 111",
            description="Telephone",
        )
        self.url = reverse("parcel-track", kwargs={"tracking_number": "BUJ0111"})

    def test_stranger_track_hides_personal_data(self):
        self.client.force_authenticate(self.stranger)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["tracking_number"], "BUJ0111")
        self.assertIn("status", response.data)
        for field in ("client_name", "client_phone", "user_email", "order", "description"):
            self.assertIsNone(response.data[field], field)

    def test_owner_track_sees_full_data(self):
        self.client.force_authenticate(self.owner)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["client_name"], "Client Prive")
        self.assertEqual(response.data["user_email"], self.owner.email)

    def test_admin_track_sees_full_data(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.data["client_phone"], "+243 810 000 111")

    def test_client_cannot_read_admin_lists(self):
        self.client.force_authenticate(self.stranger)
        for name in ("shipment-list-create", "parcel-imports-list"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 403, name)

    def test_admin_can_read_admin_lists(self):
        self.client.force_authenticate(self.admin)
        for name in ("shipment-list-create", "parcel-imports-list"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200, name)
