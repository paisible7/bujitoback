from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from payments.models import Payment, PaymentMethod
from users.models import CustomUser

from .models import ExpeditionRequest, Order, Parcel


class AdminActionsTests(TestCase):
    def setUp(self):
        self.admin = CustomUser.objects.create_user(
            email="actions-admin@example.com",
            password="test-password",
            role="admin",
        )
        self.client_user = CustomUser.objects.create_user(
            email="actions-client@example.com",
            password="test-password",
            full_name="Client Test",
        )
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        self.card, _ = PaymentMethod.objects.get_or_create(
            code="card",
            defaults={"name": "Carte", "is_active": True},
        )

    def _paid_order(self):
        order = Order.objects.create(
            user=self.client_user,
            quote_ready=True,
            total_amount=Decimal("50.00"),
        )
        Payment.objects.create(
            user=self.client_user,
            order=order,
            amount=Decimal("50.00"),
            currency="USD",
            method=self.card,
            reference="PAY-TEST-OK",
            status="completed",
            provider_raw_response={"service_amount": "50.00"},
        )
        return order

    def _ids(self, status_filter):
        res = self.api.get(reverse("order-list-create"), {"status": status_filter})
        self.assertEqual(res.status_code, 200, res.data)
        rows = res.data["results"] if isinstance(res.data, dict) else res.data
        return {str(r["id"]) for r in rows}

    def test_supplier_validate_moves_order_from_ordered_to_validated(self):
        order = self._paid_order()
        self.assertIn(str(order.uuid), self._ids("ordered"))
        self.assertNotIn(str(order.uuid), self._ids("validated"))

        res = self.api.post(
            reverse("order-supplier-validate", kwargs={"pk": str(order.uuid)}),
            {"validated": True},
            format="json",
        )
        self.assertEqual(res.status_code, 200, res.data)
        self.assertIsNotNone(res.data["supplier_ordered_at"])
        self.assertNotIn(str(order.uuid), self._ids("ordered"))
        self.assertIn(str(order.uuid), self._ids("validated"))

        undo = self.api.post(
            reverse("order-supplier-validate", kwargs={"pk": str(order.uuid)}),
            {"validated": False},
            format="json",
        )
        self.assertEqual(undo.status_code, 200, undo.data)
        self.assertIsNone(undo.data["supplier_ordered_at"])
        self.assertIn(str(order.uuid), self._ids("ordered"))

    def test_supplier_validate_refuses_unpaid_order_and_clients(self):
        order = Order.objects.create(user=self.client_user, quote_ready=True)
        url = reverse("order-supplier-validate", kwargs={"pk": str(order.uuid)})
        self.assertEqual(self.api.post(url, {}, format="json").status_code, 400)

        other = APIClient()
        other.force_authenticate(self.client_user)
        self.assertEqual(other.post(url, {}, format="json").status_code, 403)

    def test_paid_at_office_marks_expedition_paid_once(self):
        parcel = Parcel.objects.create(tracking_number="BUJ-OFFICE-1", status="pending")
        exp = ExpeditionRequest.objects.create(
            user=self.client_user,
            mode="bujito_digital",
            status="awaiting_payment",
            grouping_fee=Decimal("12.00"),
            total_due_now=Decimal("28.28"),
        )
        exp.parcels.add(parcel)
        abandoned = Payment.objects.create(
            user=self.client_user,
            expedition=exp,
            amount=Decimal("29.00"),
            currency="USD",
            method=self.card,
            reference="EXP-ABANDONED",
            status="pending",
            payment_url="https://pay.example.com/x",
        )
        url = reverse("expedition-paid-at-office", kwargs={"pk": str(exp.uuid)})

        with self.captureOnCommitCallbacks(execute=True):
            res = self.api.post(url, {}, format="json")
        self.assertEqual(res.status_code, 201, res.data)

        exp.refresh_from_db()
        self.assertEqual(exp.status, "paid")
        office = Payment.objects.get(expedition=exp, status="completed")
        self.assertEqual(office.amount, Decimal("28.28"))
        self.assertEqual(office.currency, "USD")
        self.assertEqual(office.method.code, "cash")
        self.assertFalse(office.method.is_active)
        self.assertTrue(office.provider_raw_response["paid_at_office"])
        abandoned.refresh_from_db()
        self.assertEqual(abandoned.status, "cancelled")

        again = self.api.post(url, {}, format="json")
        self.assertEqual(again.status_code, 409, again.data)

    def test_paid_at_office_requires_awaiting_payment(self):
        exp = ExpeditionRequest.objects.create(
            user=self.client_user,
            mode="other_forwarder",
            status="quoted",
            total_due_now=Decimal("10.00"),
        )
        url = reverse("expedition-paid-at-office", kwargs={"pk": str(exp.uuid)})
        self.assertEqual(self.api.post(url, {}, format="json").status_code, 400)

    def test_admin_badges_lists_actionable_items(self):
        needs_quote = Order.objects.create(user=self.client_user)
        quoted = Order.objects.create(user=self.client_user, quote_ready=True)
        proof_pending = Payment.objects.create(
            user=self.client_user,
            amount=Decimal("10.00"),
            currency="USD",
            method=self.card,
            reference="TRF-PROOF",
            status="pending",
            proof_image="payments/proofs/x.jpg",
            payment_url="https://pay.example.com/a",
        )
        online_abandoned = Payment.objects.create(
            user=self.client_user,
            amount=Decimal("10.00"),
            currency="USD",
            method=self.card,
            reference="PAY-ONLINE",
            status="pending",
            payment_url="https://pay.example.com/b",
        )

        res = self.api.get(reverse("admin-badges"))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertIn(str(needs_quote.uuid), res.data["orders_needs_quote"])
        self.assertNotIn(str(quoted.uuid), res.data["orders_needs_quote"])
        self.assertIn(str(proof_pending.uuid), res.data["payments_to_review"])
        self.assertNotIn(str(online_abandoned.uuid), res.data["payments_to_review"])

    def test_parcel_user_id_only_for_admins(self):
        order = Order.objects.create(user=self.client_user)
        parcel = Parcel.objects.create(
            tracking_number="BUJ-OWNER-1",
            status="pending",
            order=order,
        )
        from .serializers import ParcelSerializer

        class _Req:
            def __init__(self, user):
                self.user = user

        admin_data = ParcelSerializer(parcel, context={"request": _Req(self.admin)}).data
        self.assertEqual(admin_data["user_id"], self.client_user.pk)
        client_data = ParcelSerializer(
            parcel, context={"request": _Req(self.client_user)}
        ).data
        self.assertIsNone(client_data["user_id"])


class ClientForwarderTransferTests(TestCase):
    def setUp(self):
        self.client_user = CustomUser.objects.create_user(
            email="transfer-client@example.com",
            password="test-password",
            full_name="Client Transfert",
        )
        self.api = APIClient()
        self.api.force_authenticate(self.client_user)

    def test_client_can_request_transfer_for_completed_grouping(self):
        from .models import Consolidation

        p1 = Parcel.objects.create(tracking_number="BUJ0051-02", status="in_warehouse")
        p2 = Parcel.objects.create(tracking_number="BUJ0051", status="in_warehouse")
        cons = Consolidation.objects.create(
            user=self.client_user,
            status="completed",
            weight_kg=Decimal("5.0"),
            grouping_fee=Decimal("12.5"),
        )
        cons.parcels.set([p1, p2])
        res = self.api.post(
            reverse("expedition-list-create"),
            {
                "tracking_numbers": ["BUJ0051-02", "BUJ0051"],
                "mode": "other_forwarder",
                "forwarder_address": "广州市白云区 仓库 张三 +243 842 959 930",
            },
            format="json",
        )
        self.assertIn(res.status_code, (200, 201), res.data)
        self.assertEqual(res.data["status"], "quoted")
        exp = ExpeditionRequest.objects.get()
        self.assertEqual(exp.mode, "other_forwarder")
        self.assertEqual(exp.parcels.count(), 2)
