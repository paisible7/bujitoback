from decimal import Decimal
from unittest.mock import patch

from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from parcels.models import Order
from pricing.models import BusinessSettings
from users.models import CustomUser

from .models import Payment, PaymentMethod


class PaymentInitiationTests(APITestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="payer@example.com",
            password="test-password",
        )
        self.method, _ = PaymentMethod.objects.get_or_create(
            code="card",
            defaults={"name": "Carte", "is_active": True},
        )
        if not self.method.is_active:
            self.method.is_active = True
            self.method.save(update_fields=["is_active"])
        self.client.force_authenticate(self.user)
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

    @patch(
        "payments.views.PaymentService.initiate_payment",
        return_value="https://checkout.example.test",
    )
    def test_quote_ready_order_can_only_have_one_pending_payment(self, _mock):
        PaymentMethod.objects.get_or_create(
            code="orange_money",
            defaults={"name": "Orange Money", "is_active": True},
        )
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("25.00"),
        )
        payload = {
            "order_id": order.pk,
            "method": "orange_money",
            "phone_number": "0700000000",
        }

        first = self.client.post(reverse("payment-initiate"), payload)
        second = self.client.post(reverse("payment-initiate"), payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(Payment.objects.filter(order=order).count(), 1)
        self.assertEqual(Payment.objects.get(order=order).status, "pending")

    def test_card_payment_completes_in_app_without_redirect(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("25.00"),
        )

        response = self.client.post(
            reverse("payment-initiate"),
            {"order_id": order.pk, "method": "card"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIsNone(payload.get("redirect_url"))
        self.assertEqual(payload["transaction"]["status"], "completed")
        self.assertEqual(Payment.objects.get(order=order).status, "completed")

    def test_processing_fee_added_to_order_payment(self):
        cfg = BusinessSettings.load()
        cfg.payment_processing_fee_percent = Decimal("10.00")
        cfg.save(update_fields=["payment_processing_fee_percent"])

        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("100.00"),
        )
        response = self.client.post(
            reverse("payment-initiate"),
            {"order_id": order.pk, "method": "card"},
        )
        self.assertEqual(response.status_code, 200)
        tx = response.json()["transaction"]
        self.assertEqual(Decimal(str(tx["amount"])), Decimal("110.00"))
        self.assertEqual(Decimal(str(tx["processing_fee"])), Decimal("10.00"))
        self.assertEqual(Decimal(str(tx["service_amount"])), Decimal("100.00"))
        payment = Payment.objects.get(order=order)
        self.assertEqual(payment.amount, Decimal("110.00"))
        meta = payment.provider_raw_response
        self.assertEqual(meta["processing_fee"], "10.00")

    def test_receipt_pdf_for_completed_payment(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("25.00"),
        )
        initiate = self.client.post(
            reverse("payment-initiate"),
            {"order_id": order.pk, "method": "card"},
        )
        self.assertEqual(initiate.status_code, 200)
        payment_id = initiate.json()["transaction"]["id"]
        receipt = self.client.get(reverse("payment-receipt", kwargs={"pk": payment_id}))
        self.assertEqual(receipt.status_code, 200)
        self.assertEqual(receipt["Content-Type"], "application/pdf")
        self.assertTrue(receipt.content.startswith(b"%PDF"))
        self.assertIn("attachment", receipt["Content-Disposition"])
        self.assertIn(".pdf", receipt["Content-Disposition"])
        # Artefact local pour inspection visuelle du rendu maquette.
        from pathlib import Path

        import pymupdf

        out = (
            Path(__file__).resolve().parents[1].parent
            / "bujitodigital"
            / "tool"
            / "receipt_from_django_test.pdf"
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(receipt.content)
        doc = pymupdf.open(stream=receipt.content, filetype="pdf")
        self.assertEqual(doc.page_count, 1, "Un reçu court doit tenir sur une page")

        pending = Payment.objects.create(
            user=self.user,
            order=None,
            amount=Decimal("5.00"),
            currency="USD",
            reference="PAY-PENDING-RCPT",
            method=self.method,
            status="pending",
        )
        bad = self.client.get(reverse("payment-receipt", kwargs={"pk": pending.pk}))
        self.assertEqual(bad.status_code, 400)

    def test_receipt_pdf_paginates_when_many_service_lines(self):
        import io

        import pymupdf

        from .receipt import build_receipt_pdf

        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("120.00"),
        )
        payment = Payment.objects.create(
            user=self.user,
            order=order,
            amount=Decimal("120.00"),
            currency="USD",
            reference="PAY-MULTI-PAGE",
            method=self.method,
            status="completed",
            provider_raw_response={
                "type": "order",
                "service_amount": "120.00",
                "processing_fee": "0.00",
                "product_items": [
                    {
                        "description": f"Produit volumineux numéro {i} avec détail long",
                        "quantity": i,
                        "price": "10.00",
                    }
                    for i in range(1, 28)
                ],
            },
        )
        pdf = build_receipt_pdf(payment)
        self.assertTrue(pdf.startswith(b"%PDF"))
        doc = pymupdf.open(stream=pdf, filetype="pdf")
        self.assertGreaterEqual(doc.page_count, 2)
        multipage_out = (
            __import__("pathlib").Path(__file__).resolve().parents[1].parent
            / "bujitodigital"
            / "tool"
            / "receipt_multipage_django_test.pdf"
        )
        multipage_out.parent.mkdir(parents=True, exist_ok=True)
        multipage_out.write_bytes(pdf)

    def test_card_payment_completes_existing_pending_payment(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("25.00"),
        )
        Payment.objects.create(
            user=self.user,
            order=order,
            amount=Decimal("25.00"),
            currency="USD",
            reference="PAY-STUCK-PENDING",
            method=self.method,
            status="pending",
        )

        response = self.client.post(
            reverse("payment-initiate"),
            {"order_id": order.pk, "method": "card"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Payment.objects.filter(order=order).count(), 1)
        self.assertEqual(Payment.objects.get(order=order).status, "completed")

    def test_client_cannot_list_all_payments(self):
        response = self.client.get(reverse("payment-manage"))
        self.assertEqual(response.status_code, 403)

    def test_admin_can_list_all_payments(self):
        admin = CustomUser.objects.create_user(
            email="admin-pay@example.com",
            password="test-password",
            role="admin",
        )
        Payment.objects.create(
            user=self.user,
            amount=Decimal("25.00"),
            currency="USD",
            reference="PAY-ADMIN-LIST",
            method=self.method,
            status="completed",
        )
        self.client.force_authenticate(admin)

        response = self.client.get(reverse("payment-manage"))

        self.assertEqual(response.status_code, 200)
        data = response.json()["results"]
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["user_email"], self.user.email)

    def test_order_without_quote_cannot_be_paid(self):
        order = Order.objects.create(user=self.user)

        response = self.client.post(
            reverse("payment-initiate"),
            {"order_id": order.pk, "method": "card"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(order=order).exists())

    def test_alipay_and_wechat_recharges_apply_the_configured_fee(self):
        settings = BusinessSettings.load()
        settings.alipay_wechat_recharge_fee_percent = Decimal("15.87")
        settings.save(update_fields=["alipay_wechat_recharge_fee_percent"])

        for provider in ("alipay", "wechat"):
            with self.subTest(provider=provider):
                response = self.client.post(
                    reverse("payment-initiate"),
                    {
                        "type": "money_transfer",
                        "method": "card",
                        "amount": "100.00",
                        "currency": "USD",
                        "beneficiary_name": "Client recharge",
                        "beneficiary_phone": "+243800000001",
                        "purpose": "alipay_recharge",
                        "qr_provider": provider,
                    },
                )

                self.assertEqual(response.status_code, 200, response.data)
                tx = response.data["transaction"]
                transaction = Payment.objects.get(
                    pk=tx.get("pk") or tx["id"],
                )
                self.assertEqual(transaction.amount, Decimal("115.87"))
                self.assertEqual(
                    transaction.provider_raw_response["recharge_amount"],
                    "100.00",
                )
                self.assertEqual(
                    transaction.provider_raw_response["recharge_fee"],
                    "15.87",
                )
                self.assertEqual(
                    response.data["transaction"]["recharge_fee_rate"],
                    "15.87",
                )

    def test_regular_transfers_do_not_receive_the_recharge_fee(self):
        response = self.client.post(
            reverse("payment-initiate"),
            {
                "type": "money_transfer",
                "method": "card",
                "amount": "100.00",
                "currency": "USD",
                "beneficiary_name": "Agent transfer",
                "beneficiary_phone": "+243800000001",
                "purpose": "agent_transfer",
                "qr_provider": "wechat",
            },
        )

        self.assertEqual(response.status_code, 200, response.data)
        tx = response.data["transaction"]
        transaction = Payment.objects.get(pk=tx.get("pk") or tx["id"])
        self.assertEqual(transaction.amount, Decimal("100.00"))
        self.assertNotIn("recharge_fee", transaction.provider_raw_response)


class PaymentCompletionSignalTests(TransactionTestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="confirmed@example.com",
            password="test-password",
        )
        self.method, _ = PaymentMethod.objects.get_or_create(
            code="card",
            defaults={"name": "Carte", "is_active": True},
        )
        if not self.method.is_active:
            self.method.is_active = True
            self.method.save(update_fields=["is_active"])
        self.signal_notification = patch(
            "parcels.signals.send_fcm_notification",
        )
        self.signal_admin_notification = patch(
            "parcels.signals.notify_admins",
        )
        self.fulfillment_notification = patch(
            "parcels.fulfillment.send_fcm_notification",
        )
        self.fulfillment_admin_notification = patch(
            "parcels.fulfillment.notify_admins",
        )
        self.signal_notification.start()
        self.signal_admin_notification.start()
        self.fulfillment_notification.start()
        self.fulfillment_admin_notification.start()
        self.addCleanup(self.signal_notification.stop)
        self.addCleanup(self.signal_admin_notification.stop)
        self.addCleanup(self.fulfillment_notification.stop)
        self.addCleanup(self.fulfillment_admin_notification.stop)

    def test_completed_payment_generates_expected_parcels_once(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("60.00"),
            expected_parcel_count=2,
        )
        payment = Payment.objects.create(
            user=self.user,
            order=order,
            amount=Decimal("60.00"),
            currency="USD",
            reference="PAY-TEST-COMPLETE",
            method=self.method,
            status="pending",
        )

        payment.status = "completed"
        payment.save(update_fields=["status", "updated_at"])

        self.assertEqual(order.parcels.count(), 2)
        payment.save(update_fields=["status", "updated_at"])
        self.assertEqual(order.parcels.count(), 2)
        order.refresh_from_db()
        self.assertEqual(order.status, "processing")

    def test_card_initiate_provisions_parcels(self):
        client = APIClient()
        client.force_authenticate(self.user)
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("40.00"),
            expected_parcel_count=2,
        )

        response = client.post(
            reverse("payment-initiate"),
            {"order_id": order.pk, "method": "card"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(order.parcels.count(), 2)
        order.refresh_from_db()
        self.assertEqual(order.status, "processing")

    @override_settings(DEBUG=True, PAYMENT_WEBHOOK_SECRET="")
    def test_replayed_webhook_does_not_duplicate_parcels(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("80.00"),
            expected_parcel_count=2,
        )
        payment = Payment.objects.create(
            user=self.user,
            order=order,
            amount=Decimal("80.00"),
            currency="USD",
            reference="PAY-TEST-WEBHOOK",
            method=self.method,
            status="pending",
        )
        client = self.client_class()
        payload = {"reference": payment.reference, "status": "completed"}

        first = client.post(reverse("payment-webhook"), payload)
        second = client.post(reverse("payment-webhook"), payload)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(order.parcels.count(), 2)

    @override_settings(DEBUG=False, PAYMENT_WEBHOOK_SECRET="webhook-secret")
    def test_unsigned_production_webhook_is_rejected(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("80.00"),
            expected_parcel_count=2,
        )
        payment = Payment.objects.create(
            user=self.user,
            order=order,
            amount=Decimal("80.00"),
            currency="USD",
            reference="PAY-TEST-UNSIGNED",
            method=self.method,
            status="pending",
        )

        response = self.client.post(
            reverse("payment-webhook"),
            {"reference": payment.reference, "status": "completed"},
        )

        self.assertEqual(response.status_code, 401)
        self.assertFalse(order.parcels.exists())


class AdminPaymentSetStatusUuidTests(TransactionTestCase):
    """Confirmer un paiement Mobile Money par UUID public (admin)."""

    def setUp(self):
        self.user = CustomUser.objects.create_user(
            email="mm-payer@example.com",
            password="test-password",
        )
        self.admin = CustomUser.objects.create_user(
            email="mm-admin@example.com",
            password="test-password",
            role="admin",
            is_staff=True,
        )
        self.method, _ = PaymentMethod.objects.get_or_create(
            code="orange_money",
            defaults={"name": "Mobile Money", "is_active": True},
        )
        if not self.method.is_active:
            self.method.is_active = True
            self.method.save(update_fields=["is_active"])
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        for target in (
            "parcels.signals.send_fcm_notification",
            "parcels.signals.notify_admins",
            "parcels.fulfillment.send_fcm_notification",
            "parcels.fulfillment.notify_admins",
            "notifications.utils.send_fcm_notification",
        ):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_admin_confirms_mobile_money_payment_by_uuid(self):
        order = Order.objects.create(
            user=self.user,
            quote_ready=True,
            total_amount=Decimal("122.00"),
            expected_parcel_count=1,
        )
        payment = Payment.objects.create(
            user=self.user,
            order=order,
            amount=Decimal("122.00"),
            currency="USD",
            reference="PAY-MM-UUID",
            method=self.method,
            status="pending",
        )

        response = self.api.post(
            reverse("payment-set-status", kwargs={"pk": str(payment.uuid)}),
            {"status": "completed"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["transaction"]["status"], "completed")
        self.assertEqual(str(response.data["transaction"]["id"]), str(payment.uuid))
        self.assertEqual(
            str(response.data["transaction"]["order"]),
            str(order.uuid),
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, "completed")
        self.assertEqual(order.parcels.count(), 1)

    def test_admin_confirms_money_transfer_by_uuid(self):
        payment = Payment.objects.create(
            user=self.user,
            order=None,
            amount=Decimal("50.00"),
            currency="USD",
            reference="TRF-MM-UUID",
            method=self.method,
            status="pending",
            provider_raw_response={"type": "money_transfer"},
        )
        response = self.api.post(
            reverse("payment-set-status", kwargs={"pk": str(payment.uuid)}),
            {"status": "completed"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        payment.refresh_from_db()
        self.assertEqual(payment.status, "completed")
