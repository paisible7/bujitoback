import re
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction
from django.http import HttpResponse
from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.parsers import JSONParser, FormParser, MultiPartParser
from rest_framework.response import Response
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator

from core.serializers import UUIDLookupMixin, resolve_uuid_or_pk
from parcels.models import Order, ExpeditionRequest
from pricing.models import BusinessSettings

from .models import PaymentMethod, Payment, SavedPaymentMethod
from .serializers import (
    PaymentSerializer,
    SavedPaymentMethodSerializer,
)
from .services import PaymentService
from .saspay_client import SasPayError, saspay_enabled
from .webhook_security import verify_incoming_webhook
from parcels.pagination import OptionalPageNumberPagination


# Moyens affichés au checkout client (Mobile Money, Wave, carte).
CHECKOUT_METHOD_SPECS = (
    ("orange_money", "Mobile Money"),
    ("wave", "Wave"),
    ("card", "Carte bancaire"),
)

DEFAULT_METHOD_NAMES = {
    "orange_money": "Mobile Money",
    "mtn_momo": "MTN Mobile Money",
    "wave": "Wave",
    "moov": "Moov Money",
    "card": "Carte bancaire",
    "bank_transfer": "Virement bancaire",
}

MOBILE_MONEY_CODES = {"orange_money", "mtn_momo", "wave", "moov"}


def _http_status_for_saspay_error(exc: SasPayError) -> int:
    """Validation / config → 4xx ; panne upstream → 502."""
    code = (getattr(exc, "code", None) or "").strip().lower()
    upstream = getattr(exc, "http_status", None)
    if code in {"validation_error", "not_configured"}:
        return status.HTTP_400_BAD_REQUEST
    if isinstance(upstream, int):
        if upstream in {400, 422}:
            return status.HTTP_400_BAD_REQUEST
        if upstream in {401, 403}:
            return status.HTTP_502_BAD_GATEWAY
        if 400 <= upstream < 500:
            return status.HTTP_400_BAD_REQUEST
        if upstream == 429:
            return status.HTTP_429_TOO_MANY_REQUESTS
    if code in {"network_error", "auth_error", "rate_limited", "bad_response"}:
        return status.HTTP_502_BAD_GATEWAY
    return status.HTTP_502_BAD_GATEWAY


def _saspay_error_response(exc: SasPayError) -> Response:
    return Response(
        {
            "message": str(exc) or "Impossible d'initialiser le paiement SasPay",
            "code": getattr(exc, "code", None),
        },
        status=_http_status_for_saspay_error(exc),
    )


def _format_payment_amount(amount, currency: str | None) -> str:
    """Libellé montant pour notifications (USD / Fc / £ / FCFA — jamais XOF)."""
    code = (currency or "USD").strip().upper()
    if code == "XOF":
        code = "FCFA"
    if code == "FC":
        code = "CDF"
    try:
        value = float(amount)
    except (TypeError, ValueError):
        value = 0.0
    if code == "CDF":
        return f"{value:,.0f} Fc".replace(",", " ")
    if code == "GBP":
        return f"£{value:,.2f}"
    if code == "FCFA":
        return f"{value:,.0f} FCFA".replace(",", " ")
    if code == "CNY":
        return f"{value:,.2f} ¥"
    if code == "EUR":
        return f"{value:,.2f} €"
    return f"${value:,.2f}"


CHECKOUT_CURRENCIES = {"USD", "FCFA", "CDF", "GBP", "CNY", "EUR"}


def _normalize_checkout_currency(raw) -> str:
    """Normalise la devise choisie au checkout (commande / expédition)."""
    code = (raw or "USD").strip().upper()
    if code == "XOF":
        code = "FCFA"
    if code == "FC":
        code = "CDF"
    if code in {"RMB", "YUAN", "¥"}:
        code = "CNY"
    if code in {"€"}:
        code = "EUR"
    if code in {"$", "US$"}:
        code = "USD"
    if code not in CHECKOUT_CURRENCIES:
        return "USD"
    return code


def _usd_rate_for(currency: str, settings: BusinessSettings | None = None) -> Decimal:
    """Taux admin : 1 USD → devise (1 pour USD)."""
    cfg = settings or BusinessSettings.load()
    code = _normalize_checkout_currency(currency)
    if code == "USD":
        return Decimal("1")
    mapping = {
        "CDF": cfg.usd_to_cdf,
        "GBP": cfg.usd_to_gbp,
        "FCFA": cfg.usd_to_xof,
        "CNY": getattr(cfg, "usd_to_cny", None),
        "EUR": getattr(cfg, "usd_to_eur", None),
    }
    rate = mapping.get(code) or Decimal("0")
    try:
        rate = Decimal(str(rate))
    except (InvalidOperation, TypeError, ValueError):
        rate = Decimal("0")
    return rate if rate > 0 else Decimal("0")


def _convert_usd_amount(
    amount_usd: Decimal,
    currency: str,
    settings: BusinessSettings | None = None,
) -> tuple[Decimal, Decimal, str]:
    """
    Convertit un montant USD vers la devise choisie.
    Retourne (montant_converti, taux, devise_effective).
    Si le taux admin est absent → reste en USD. CDF/FCFA → entiers.
    """
    code = _normalize_checkout_currency(currency)
    usd = Decimal(str(amount_usd or 0)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    if code == "USD":
        return usd, Decimal("1"), "USD"
    rate = _usd_rate_for(code, settings)
    if rate <= 0:
        # Taux manquant → rester en USD plutôt que facturer un mauvais montant.
        return usd, Decimal("1"), "USD"
    converted = usd * rate
    if code in {"CDF", "FCFA"}:
        converted = converted.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    else:
        converted = converted.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return converted, rate, code


def _with_processing_fee(service_amount: Decimal, meta: dict | None = None):
    """Ajoute les frais gateway (debites au client) au montant service."""
    meta = dict(meta or {})
    fee_rate = BusinessSettings.load().payment_processing_fee_percent or Decimal("0")
    fee = (service_amount * fee_rate / Decimal("100")).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    total = service_amount + fee
    # Ne pas écraser service_amount s'il a déjà été fixé (ex. montant hors frais transfert).
    if "service_amount" not in meta:
        meta["service_amount"] = str(service_amount)
    meta.update(
        {
            "processing_fee": str(fee),
            "processing_fee_rate": str(fee_rate),
        }
    )
    return total, meta


def _with_money_transfer_fee(service_amount: Decimal, meta: dict | None = None):
    """Frais spécifiques au transfert d'argent (+ frais gateway éventuels)."""
    meta = dict(meta or {})
    settings = BusinessSettings.load()
    transfer_rate = settings.money_transfer_fee_percent or Decimal("0")
    transfer_fee = (service_amount * transfer_rate / Decimal("100")).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )
    after_transfer = service_amount + transfer_fee
    meta.update(
        {
            "service_amount": str(service_amount),
            "money_transfer_fee": str(transfer_fee),
            "money_transfer_fee_rate": str(transfer_rate),
        }
    )
    # Empile aussi les frais gateway (SasPay) si configurés.
    return _with_processing_fee(after_transfer, meta)


def _ensure_checkout_payment_methods():
    """Crée / réactive Mobile Money, Wave et carte bancaire."""
    for code, name in CHECKOUT_METHOD_SPECS:
        obj, created = PaymentMethod.objects.get_or_create(
            code=code,
            defaults={"name": name, "is_active": True},
        )
        updates = []
        if not obj.is_active:
            obj.is_active = True
            updates.append("is_active")
        if obj.name != name:
            obj.name = name
            updates.append("name")
        if updates:
            obj.save(update_fields=updates)


def _available_method_codes():
    _ensure_checkout_payment_methods()
    codes = list(
        PaymentMethod.objects.filter(is_active=True)
        .values_list("code", flat=True)
    )
    # Ordre stable pour le checkout : Mobile Money → Wave → carte, puis le reste.
    preferred = [c for c, _ in CHECKOUT_METHOD_SPECS]
    ordered = [c for c in preferred if c in codes]
    ordered.extend(c for c in codes if c not in ordered)
    return ordered


def _ensure_method(code: str) -> PaymentMethod:
    # Keep DB flexible: if not pre-seeded, create on demand (dev-friendly).
    obj, _ = PaymentMethod.objects.get_or_create(
        code=code,
        defaults={
            "name": DEFAULT_METHOD_NAMES.get(code, code),
            "is_active": True,
        },
    )
    if not obj.is_active:
        obj.is_active = True
        obj.save(update_fields=["is_active"])
    return obj


def _mock_ussd_code(method_code: str, phone_number: str) -> str:
    digits = "".join(ch for ch in (phone_number or "") if ch.isdigit()) or "0000"
    prefixes = {
        "orange_money": "*144*",
        "mtn_momo": "*105*",
        "wave": "*145*",
        "moov": "*155*",
    }
    prefix = prefixes.get(method_code, "*144*")
    return f"{prefix}{digits}#"


def _payment_service_amount(payment) -> Decimal | None:
    """Montant service (hors frais) pour comparer au devis / total_due_now."""
    meta = payment.provider_raw_response if isinstance(payment.provider_raw_response, dict) else {}
    raw = meta.get("service_amount")
    if raw is not None and raw != "":
        try:
            return Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError):
            pass
    return payment.amount


_BUJITO_REF_RE = re.compile(r"\b((?:PAY|EXP|TRF)-[A-Z0-9]+)\b", re.I)


def _find_payment_for_saspay_webhook(data: dict) -> Payment | None:
    """Résout un Payment via metadata Bujito, description, ou external_id."""
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    candidates = [
        (meta.get("bujito_reference") or "").strip(),
        (data.get("bujito_reference") or "").strip(),
        (data.get("external_reference") or "").strip(),
    ]
    for ref in candidates:
        if not ref:
            continue
        payment = Payment.objects.filter(reference=ref).first()
        if payment:
            return payment

    # Description checkout : "Commande Bujito PAY-XXXX"
    for text in (
        str(data.get("description") or ""),
        str(meta.get("description") or ""),
    ):
        match = _BUJITO_REF_RE.search(text)
        if match:
            payment = Payment.objects.filter(reference=match.group(1).upper()).first()
            if payment:
                return payment

    tx_id = str(data.get("id") or "").strip()
    if tx_id:
        payment = Payment.objects.filter(external_id=tx_id).first()
        if payment:
            return payment
    return None


class SavedPaymentMethodViewSet(UUIDLookupMixin, viewsets.ModelViewSet):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = SavedPaymentMethodSerializer

    def get_queryset(self):
        return SavedPaymentMethod.objects.filter(user=self.request.user)

    @action(detail=False, methods=["get"], url_path="available")
    def available(self, request):
        return Response(_available_method_codes())

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data
        ptype = (data.get("type") or "").strip().lower()
        phone = (data.get("phone_number") or "").strip()

        phone_required = ptype in {"orange_money", "mtn_momo", "wave", "moov"}
        if phone_required and not phone:
            return Response(
                {"message": "phone_number is required for this payment type"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Default rule: first method becomes default.
        make_default = bool(data.get("is_default"))
        if not SavedPaymentMethod.objects.filter(user=request.user).exists():
            make_default = True

        if make_default:
            SavedPaymentMethod.objects.filter(user=request.user, is_default=True).update(is_default=False)

        obj = SavedPaymentMethod.objects.create(
            user=request.user,
            type=ptype,
            label=data.get("label"),
            phone_number=phone or None,
            last_four=data.get("last_four"),
            is_default=make_default,
        )

        out = self.get_serializer(obj)
        return Response(out.data, status=status.HTTP_201_CREATED)


class PaymentViewSet(UUIDLookupMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Payment.objects.all()
    serializer_class = PaymentSerializer
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [JSONParser, FormParser, MultiPartParser]
    pagination_class = OptionalPageNumberPagination

    def get_queryset(self):
        return self.queryset.filter(user=self.request.user).order_by("-created_at")

    def _serialize_payment(self, payment, request):
        return PaymentSerializer(payment, context={'request': request}).data

    @action(detail=False, methods=["post"])
    def initiate(self, request):
        order_id = request.data.get("order_id")
        method_code = (request.data.get("method") or "").strip().lower()
        phone_number = (request.data.get("phone_number") or "").strip()
        saved_method_id = request.data.get("saved_method_id")
        transfer_type = (request.data.get("type") or "").strip().lower()
        is_transfer = transfer_type == "money_transfer"
        is_expedition = transfer_type == "expedition"
        is_shop = transfer_type == "shop"
        proof_image = request.FILES.get("proof_image") if is_transfer else None
        qr_image = request.FILES.get("qr_image") if is_transfer else None
        transfer_purpose = (request.data.get("purpose") or "").strip().lower() if is_transfer else ""
        qr_provider = (request.data.get("qr_provider") or "").strip().lower() if is_transfer else ""
        # Exception : client a payé via notre QR Alipay/WeChat → preuve + validation admin.
        via_company_qr = False
        if is_transfer:
            raw_via_qr = request.data.get("via_company_qr")
            via_company_qr = str(raw_via_qr).strip().lower() in {"1", "true", "yes"}
            if via_company_qr and proof_image is None:
                return Response(
                    {
                        "message": (
                            "proof_image is required when paying via company QR"
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if not method_code:
            return Response({"message": "method is required"}, status=status.HTTP_400_BAD_REQUEST)

        if via_company_qr:
            # Preuve QR : méthode libre (souvent bank_transfer), créée à la volée.
            method = _ensure_method(method_code)
        else:
            available = set(_available_method_codes())
            if method_code not in available:
                return Response(
                    {"message": "Payment method not available"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            method = _ensure_method(method_code)
        if not method.is_active:
            return Response({"message": "Payment method inactive"}, status=status.HTTP_400_BAD_REQUEST)

        order = None
        expedition = None
        shop_order = None
        amount = None
        meta = None

        transfer_currency = "FCFA"
        if is_transfer:
            try:
                amount = Decimal(str(request.data.get("amount")).replace(",", "."))
            except (InvalidOperation, TypeError, ValueError):
                return Response({"message": "amount is required"}, status=status.HTTP_400_BAD_REQUEST)
            if not amount.is_finite() or amount <= 0:
                return Response({"message": "amount must be positive"}, status=status.HTTP_400_BAD_REQUEST)

            raw_currency = (request.data.get("currency") or "FCFA").strip().upper()
            if raw_currency == "XOF":
                raw_currency = "FCFA"
            if raw_currency == "FC":
                raw_currency = "CDF"
            if raw_currency not in {"USD", "FCFA", "CDF", "GBP", "CNY", "EUR"}:
                return Response(
                    {"message": "currency must be USD, FCFA, CDF, GBP, CNY or EUR"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            transfer_currency = raw_currency

            beneficiary_name = (request.data.get("beneficiary_name") or "").strip()
            beneficiary_phone = (request.data.get("beneficiary_phone") or "").strip()
            note = (request.data.get("note") or "").strip()
            if not beneficiary_name:
                return Response({"message": "beneficiary_name is required"}, status=status.HTTP_400_BAD_REQUEST)
            if not beneficiary_phone:
                return Response({"message": "beneficiary_phone is required"}, status=status.HTTP_400_BAD_REQUEST)

            if not phone_number:
                phone_number = beneficiary_phone

            if transfer_purpose and transfer_purpose not in {
                "agent_transfer",
                "alipay_recharge",
                "china_supplier",
                "other",
            }:
                return Response(
                    {"message": "purpose invalide"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            recharge_amount = amount
            recharge_fee = Decimal("0.00")
            if transfer_purpose == "alipay_recharge":
                qr_provider = qr_provider or "alipay"
                if qr_provider not in {"alipay", "wechat"}:
                    return Response(
                        {"message": "qr_provider must be alipay or wechat for a recharge"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                fee_rate = BusinessSettings.load().alipay_wechat_recharge_fee_percent
                recharge_fee = (recharge_amount * fee_rate / Decimal("100")).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
                amount = recharge_amount + recharge_fee

            meta = {
                "type": "money_transfer",
                "beneficiary_name": beneficiary_name,
                "beneficiary_phone": beneficiary_phone,
                "note": note,
                "currency": transfer_currency,
                "purpose": transfer_purpose or "other",
                "via_company_qr": via_company_qr,
            }
            if qr_provider in ("alipay", "wechat"):
                meta["qr_provider"] = qr_provider
            if transfer_purpose == "alipay_recharge":
                meta.update({
                    "recharge_amount": str(recharge_amount),
                    "recharge_fee": str(recharge_fee),
                    "recharge_fee_rate": str(fee_rate),
                    "service_amount": str(recharge_amount),
                    "processing_fee": str(recharge_fee),
                    "processing_fee_rate": str(fee_rate),
                })
            else:
                amount, meta = _with_money_transfer_fee(amount, meta)
            if qr_image is not None:
                meta["has_qr_image"] = True
        elif is_expedition:
            expedition_id = request.data.get("expedition_id")
            if not expedition_id:
                return Response(
                    {"message": "expedition_id is required"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                expedition = resolve_uuid_or_pk(
                    ExpeditionRequest.objects.filter(user=request.user),
                    expedition_id,
                )
            except ExpeditionRequest.DoesNotExist:
                return Response(
                    {"message": "Expedition not found"},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if expedition.status != "awaiting_payment":
                return Response(
                    {"message": "Cette expédition n'est plus payable."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            from parcels.expedition_utils import (
                CONTENT_UNDETERMINED_BLOCK_MSG,
                parcels_content_undetermined,
            )

            if parcels_content_undetermined(list(expedition.parcels.all())):
                return Response(
                    {"message": CONTENT_UNDETERMINED_BLOCK_MSG},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if expedition.total_due_now <= 0:
                return Response(
                    {"message": "Montant d'expédition invalide."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if expedition.payments.filter(status="completed").exists():
                return Response(
                    {"message": "Cette expédition est déjà payée."},
                    status=status.HTTP_409_CONFLICT,
                )
            service_usd = Decimal(str(expedition.total_due_now))
            pricing = BusinessSettings.load()
            service_amount, fx_rate, transfer_currency = _convert_usd_amount(
                service_usd,
                request.data.get("currency") or "USD",
                pricing,
            )
            amount, meta = _with_processing_fee(
                service_amount,
                {
                    "type": "expedition",
                    "expedition_id": expedition.pk,
                    "mode": expedition.mode,
                    "was_grouped": bool(expedition.was_grouped),
                    "grouping_fee": str(expedition.grouping_fee or Decimal("0.00")),
                    "amount_usd": str(service_usd),
                    "service_amount_usd": str(service_usd),
                    "exchange_rate": str(fx_rate),
                    "currency": transfer_currency,
                },
            )
        else:
            if is_shop:
                shop_order_id = request.data.get("shop_order_id") or order_id
                if not shop_order_id:
                    return Response(
                        {"message": "shop_order_id is required"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                from shop.models import ShopOrder, ShopOrderStatus

                try:
                    shop_order = resolve_uuid_or_pk(
                        ShopOrder.objects.filter(user=request.user),
                        shop_order_id,
                    )
                except ShopOrder.DoesNotExist:
                    return Response(
                        {"message": "Shop order not found"},
                        status=status.HTTP_404_NOT_FOUND,
                    )
                if shop_order.status != ShopOrderStatus.PENDING_PAYMENT:
                    return Response(
                        {"message": "Cette commande boutique n'est plus payable."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if shop_order.total <= 0:
                    return Response(
                        {"message": "Montant boutique invalide."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if shop_order.payments.filter(status="completed").exists():
                    return Response(
                        {"message": "Cette commande boutique est déjà payée."},
                        status=status.HTTP_409_CONFLICT,
                    )
                service_usd = Decimal(str(shop_order.total))
                pricing = BusinessSettings.load()
                service_amount, fx_rate, transfer_currency = _convert_usd_amount(
                    service_usd,
                    request.data.get("currency") or "USD",
                    pricing,
                )
                amount, meta = _with_processing_fee(
                    service_amount,
                    {
                        "type": "shop",
                        "shop_order_id": shop_order.pk,
                        "amount_usd": str(service_usd),
                        "service_amount_usd": str(service_usd),
                        "exchange_rate": str(fx_rate),
                        "currency": transfer_currency,
                        "fulfillment_mode": shop_order.fulfillment_mode,
                    },
                )
            elif not order_id:
                return Response({"message": "order_id is required"}, status=status.HTTP_400_BAD_REQUEST)
            else:
                try:
                    order = resolve_uuid_or_pk(
                        Order.objects.filter(user=request.user),
                        order_id,
                    )
                except Order.DoesNotExist:
                    return Response({"message": "Order not found"}, status=status.HTTP_404_NOT_FOUND)

                if order.status.lower() not in {"pending", "processing"}:
                    return Response(
                        {"message": "Cette commande n'est plus payable."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if not order.quote_ready or order.total_amount <= 0:
                    return Response(
                        {"message": "Le devis n'est pas encore prêt."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if order.payments.filter(status="completed").exists():
                    return Response(
                        {"message": "Cette commande est déjà payée."},
                        status=status.HTTP_409_CONFLICT,
                    )
                service_usd = Decimal(str(order.total_amount))
                pricing = BusinessSettings.load()
                service_amount, fx_rate, transfer_currency = _convert_usd_amount(
                    service_usd,
                    request.data.get("currency") or "USD",
                    pricing,
                )
                amount, meta = _with_processing_fee(
                    service_amount,
                    {
                        "type": "order",
                        "order_id": order.pk,
                        "amount_usd": str(service_usd),
                        "service_amount_usd": str(service_usd),
                        "exchange_rate": str(fx_rate),
                        "currency": transfer_currency,
                    },
                )

        # SasPay pour commandes / expéditions / transferts en ligne.
        # Exception QR société : pas de checkout, validation admin sur preuve.
        live_saspay = saspay_enabled() and not via_company_qr

        if (
            method_code in {"orange_money", "mtn_momo", "wave", "moov"}
            and not phone_number
            and not live_saspay
        ):
            if saved_method_id:
                try:
                    saved = resolve_uuid_or_pk(
                        SavedPaymentMethod.objects.filter(user=request.user),
                        saved_method_id,
                    )
                    phone_number = (saved.phone_number or "").strip()
                except SavedPaymentMethod.DoesNotExist:
                    return Response({"message": "Invalid saved_method_id"}, status=status.HTTP_400_BAD_REQUEST)
            if not phone_number:
                return Response({"message": "phone_number is required"}, status=status.HTTP_400_BAD_REQUEST)

        # Simulation carte uniquement en DEV sans SasPay (tests / local).
        simulate_card = (
            method_code == "card"
            and not is_transfer
            and not live_saspay
            and (order is not None or expedition is not None or shop_order is not None)
        )

        def _reuse_pending(pending: Payment) -> bool:
            """
            Réutiliser un pending au lieu d'un 409.
            SasPay live : toujours OK — on recrée une session (montant à jour).
            """
            if simulate_card:
                return True
            if live_saspay:
                return True
            return False

        with transaction.atomic():
            if order is not None:
                order = Order.objects.select_for_update().get(pk=order.pk)
                if order.payments.filter(status="completed").exists():
                    return Response(
                        {"message": "Cette commande est déjà payée."},
                        status=status.HTTP_409_CONFLICT,
                    )
                pending_payment = (
                    order.payments.filter(status="pending")
                    .select_for_update()
                    .first()
                )
                if pending_payment is not None:
                    if not _reuse_pending(pending_payment):
                        return Response(
                            {
                                "message": "Un paiement est déjà en attente pour cette commande.",
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                    payment = pending_payment
                    payment.method = method
                    payment.phone_number = phone_number or payment.phone_number
                    payment.amount = amount
                    payment.currency = transfer_currency
                    # Nouvelle tentative → nouvelle session SasPay (lien précédent invalidé).
                    payment.payment_url = None
                    payment.external_id = None
                    if meta:
                        # Conserver les clés saspay_* utiles, écraser le meta métier.
                        prev = (
                            payment.provider_raw_response
                            if isinstance(payment.provider_raw_response, dict)
                            else {}
                        )
                        merged = dict(prev)
                        merged.update(meta)
                        payment.provider_raw_response = merged
                    payment.save(
                        update_fields=[
                            "method",
                            "phone_number",
                            "amount",
                            "currency",
                            "payment_url",
                            "external_id",
                            "provider_raw_response",
                            "updated_at",
                        ]
                    )
                else:
                    payment = Payment.objects.create(
                        user=request.user,
                        order=order,
                        amount=amount,
                        currency=transfer_currency,
                        method=method,
                        reference=f"PAY-{uuid.uuid4().hex[:10].upper()}",
                        status="pending",
                        phone_number=phone_number or None,
                        provider_raw_response=meta,
                    )
            elif expedition is not None:
                expedition = ExpeditionRequest.objects.select_for_update().get(pk=expedition.pk)
                if expedition.payments.filter(status="completed").exists():
                    return Response(
                        {"message": "Cette expédition est déjà payée."},
                        status=status.HTTP_409_CONFLICT,
                    )
                pending_payment = (
                    expedition.payments.filter(status="pending")
                    .select_for_update()
                    .first()
                )
                if pending_payment is not None:
                    if not _reuse_pending(pending_payment):
                        return Response(
                            {
                                "message": "Un paiement est déjà en attente pour cette expédition.",
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                    payment = pending_payment
                    payment.method = method
                    payment.phone_number = phone_number or payment.phone_number
                    payment.amount = amount
                    payment.currency = transfer_currency
                    payment.payment_url = None
                    payment.external_id = None
                    if meta:
                        prev = (
                            payment.provider_raw_response
                            if isinstance(payment.provider_raw_response, dict)
                            else {}
                        )
                        merged = dict(prev)
                        merged.update(meta)
                        payment.provider_raw_response = merged
                    payment.save(
                        update_fields=[
                            "method",
                            "phone_number",
                            "amount",
                            "currency",
                            "payment_url",
                            "external_id",
                            "provider_raw_response",
                            "updated_at",
                        ]
                    )
                else:
                    payment = Payment.objects.create(
                        user=request.user,
                        expedition=expedition,
                        amount=amount,
                        currency=transfer_currency,
                        method=method,
                        reference=f"EXP-{uuid.uuid4().hex[:10].upper()}",
                        status="pending",
                        phone_number=phone_number or None,
                        provider_raw_response=meta,
                    )
            elif shop_order is not None:
                from shop.models import ShopOrder

                shop_order = ShopOrder.objects.select_for_update().get(pk=shop_order.pk)
                if shop_order.payments.filter(status="completed").exists():
                    return Response(
                        {"message": "Cette commande boutique est déjà payée."},
                        status=status.HTTP_409_CONFLICT,
                    )
                pending_payment = (
                    shop_order.payments.filter(status="pending")
                    .select_for_update()
                    .first()
                )
                if pending_payment is not None:
                    if not _reuse_pending(pending_payment):
                        return Response(
                            {
                                "message": "Un paiement est déjà en attente pour cette commande boutique.",
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                    payment = pending_payment
                    payment.method = method
                    payment.phone_number = phone_number or payment.phone_number
                    payment.amount = amount
                    payment.currency = transfer_currency
                    payment.payment_url = None
                    payment.external_id = None
                    if meta:
                        prev = (
                            payment.provider_raw_response
                            if isinstance(payment.provider_raw_response, dict)
                            else {}
                        )
                        merged = dict(prev)
                        merged.update(meta)
                        payment.provider_raw_response = merged
                    payment.save(
                        update_fields=[
                            "method",
                            "phone_number",
                            "amount",
                            "currency",
                            "payment_url",
                            "external_id",
                            "provider_raw_response",
                            "updated_at",
                        ]
                    )
                else:
                    payment = Payment.objects.create(
                        user=request.user,
                        shop_order=shop_order,
                        amount=amount,
                        currency=transfer_currency,
                        method=method,
                        reference=f"SHP-{uuid.uuid4().hex[:10].upper()}",
                        status="pending",
                        phone_number=phone_number or None,
                        provider_raw_response=meta,
                    )
            else:
                payment = Payment.objects.create(
                    user=request.user,
                    order=order,
                    amount=amount,
                    currency=transfer_currency,
                    method=method,
                    reference=f"{'TRF' if is_transfer else 'PAY'}-{uuid.uuid4().hex[:10].upper()}",
                    status="pending",
                    phone_number=phone_number or None,
                    provider_raw_response=meta,
                    proof_image=proof_image,
                    qr_image=qr_image,
                )

        ussd_code = None
        checkout_url = None
        message = "Paiement initialisé"

        if is_transfer and (via_company_qr or not live_saspay):
            # QR société (+ preuve) ou environnement sans SasPay → validation admin.
            message = (
                "Transfert initié — en attente de confirmation"
                if via_company_qr or not live_saspay
                else message
            )
            try:
                from notifications.utils import notify_admins, send_fcm_notification

                amount_label = _format_payment_amount(payment.amount, payment.currency)
                beneficiary = (meta or {}).get("beneficiary_name") or "—"
                title = (
                    "Nouveau transfert (preuve QR)"
                    if via_company_qr
                    else "Nouveau transfert d'argent"
                )
                detail = (
                    f"Réf. {payment.reference}. Preuve à valider."
                    if via_company_qr
                    else f"Réf. {payment.reference}. À valider dans Gestion des paiements."
                )
                notify_admins(
                    title,
                    f"{request.user.email} · {amount_label} → {beneficiary}. {detail}",
                    type="payment",
                    reference_id=payment.pk,
                    data={
                        "type": "payment",
                        "payment_id": str(payment.pk),
                        "transfer": "1",
                        **({"via_company_qr": "1"} if via_company_qr else {}),
                    },
                )
                send_fcm_notification(
                    request.user,
                    "Transfert initié",
                    f"Votre transfert de {amount_label} est en attente de validation.",
                    type="payment",
                    reference_id=payment.pk,
                    data={"type": "payment", "payment_id": str(payment.pk)},
                    translate=False,
                )
            except Exception:
                pass
        elif live_saspay:
            try:
                checkout_url = PaymentService.initiate_payment(payment)
            except SasPayError as exc:
                # Garder pending pour permettre un nouvel essai (ne pas bloquer la commande).
                raw = payment.provider_raw_response if isinstance(payment.provider_raw_response, dict) else {}
                raw = dict(raw)
                raw.update(
                    {
                        "provider": "saspay",
                        "saspay_error": str(exc),
                        "saspay_error_code": getattr(exc, "code", None),
                        "saspay_error_payload": getattr(exc, "payload", None),
                    }
                )
                payment.provider_raw_response = raw
                payment.save(
                    update_fields=["provider_raw_response", "updated_at"]
                )
                return _saspay_error_response(exc)
            message = "Redirection vers la page de paiement sécurisée"
        elif simulate_card:
            raw = payment.provider_raw_response or {}
            if not isinstance(raw, dict):
                raw = {"previous": raw}
            raw.update({"simulated": True, "method": "card"})
            payment.status = "completed"
            payment.payment_url = None
            payment.provider_raw_response = raw
            payment.save(
                update_fields=[
                    "method",
                    "phone_number",
                    "amount",
                    "status",
                    "payment_url",
                    "provider_raw_response",
                    "updated_at",
                ]
            )
            if payment.shop_order_id:
                from shop.services import mark_shop_order_paid

                mark_shop_order_paid(payment.shop_order)
            message = "Paiement confirmé"
        elif method_code in MOBILE_MONEY_CODES:
            # DEV sans SasPay : USSD simulé (tests / local).
            ussd_code = _mock_ussd_code(method_code, phone_number)
            raw = payment.provider_raw_response or {}
            if not isinstance(raw, dict):
                raw = {"previous": raw}
            raw.update(
                {
                    "simulated": True,
                    "method": method_code,
                    "ussd_code": ussd_code,
                }
            )
            payment.payment_url = None
            payment.provider_raw_response = raw
            payment.save(
                update_fields=[
                    "method",
                    "phone_number",
                    "payment_url",
                    "provider_raw_response",
                    "updated_at",
                ]
            )
            message = "Composez le code USSD pour confirmer le paiement"
        else:
            try:
                checkout_url = PaymentService.initiate_payment(payment)
            except SasPayError as exc:
                return _saspay_error_response(exc)
            message = "Paiement initialisé"

        payment.refresh_from_db()
        tx = self._serialize_payment(payment, request)
        return Response(
            {
                "transaction": tx,
                "redirect_url": checkout_url or payment.payment_url,
                "ussd_code": ussd_code,
                "message": message,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["get"])
    def receipt(self, request, pk=None):
        """Reçu PDF téléchargeable pour un paiement completed."""
        from django.http import HttpResponse
        from users.roles import is_app_admin

        try:
            if is_app_admin(request.user):
                payment = resolve_uuid_or_pk(Payment.objects.all(), pk)
            else:
                payment = resolve_uuid_or_pk(self.get_queryset(), pk)
        except Payment.DoesNotExist:
            return Response(
                {"message": "Paiement non trouvé"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if payment.status != "completed":
            return Response(
                {"message": "Le reçu n'est disponible que pour un paiement confirmé."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            from .receipt import build_receipt_pdf

            pdf = build_receipt_pdf(payment)
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "receipt PDF failed payment=%s ref=%s",
                payment.pk,
                payment.reference,
            )
            return Response(
                {"message": "Impossible de générer le reçu. Réessayez plus tard."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        filename = f"recu-{payment.reference or payment.pk}.pdf"
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @action(detail=False, methods=["post"])
    def verify(self, request):
        reference = (request.data.get("reference") or "").strip()
        if not reference:
            return Response({"message": "reference is required"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            payment = Payment.objects.get(reference=reference, user=request.user)
        except Payment.DoesNotExist:
            return Response({"message": "Paiement non trouvé"}, status=status.HTTP_404_NOT_FOUND)

        # Filet de sécurité si le webhook SasPay est en retard / manquant.
        if payment.status == "pending" and saspay_enabled():
            try:
                PaymentService.verify_payment_status(payment)
                payment.refresh_from_db()
            except Exception:
                pass

        return Response(
            {
                "transaction": self._serialize_payment(payment, request),
                "message": f"Statut du paiement : {payment.get_status_display()}",
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=False, methods=["get"], url_path="return", permission_classes=[permissions.AllowAny])
    def payment_return(self, request):
        """Page HTML après redirection SasPay (return_url) — la confirmation passe par webhook/verify."""
        ref = (request.query_params.get("ref") or "").strip()
        html = f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Paiement Bujito</title>
<style>
body{{font-family:system-ui,sans-serif;background:#0b0b0f;color:#f5f5f5;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0;padding:24px}}
.card{{max-width:420px;background:#16161d;border:1px solid #2a2a35;border-radius:16px;padding:28px;text-align:center}}
h1{{font-size:1.25rem;margin:0 0 12px}} p{{color:#a1a1aa;line-height:1.5;margin:0}}
code{{color:#facc15}}
</style></head><body><div class="card">
<h1>Paiement en cours de confirmation</h1>
<p>Vous pouvez revenir dans l'application Bujito Digital.
{"Référence : <code>" + ref + "</code>" if ref else ""}</p>
</div></body></html>"""
        return HttpResponse(html, content_type="text/html; charset=utf-8")

    @action(detail=False, methods=["get"])
    def history(self, request):
        payments = self.get_queryset()
        page = self.paginate_queryset(payments)
        if page is not None:
            serializer = PaymentSerializer(
                page, many=True, context={"request": request}
            )
            return self.get_paginated_response(serializer.data)
        serializer = PaymentSerializer(
            payments, many=True, context={"request": request}
        )
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"])
    def manage(self, request):
        from users.roles import is_app_admin

        if not is_app_admin(request.user):
            return Response(
                {"message": "Accès refusé"},
                status=status.HTTP_403_FORBIDDEN,
            )
        payments = (
            Payment.objects.select_related(
                "user", "order", "method", "expedition"
            ).order_by("-created_at")
        )
        page = self.paginate_queryset(payments)
        if page is not None:
            serializer = PaymentSerializer(
                page, many=True, context={"request": request}
            )
            return self.get_paginated_response(serializer.data)
        serializer = PaymentSerializer(
            payments, many=True, context={"request": request}
        )
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="set-status")
    def set_status(self, request, pk=None):
        """Admin : confirmer / rejeter un paiement ou transfert d'argent."""
        from users.roles import is_app_admin
        from notifications.utils import send_fcm_notification
        import logging

        logger = logging.getLogger(__name__)

        if not is_app_admin(request.user):
            return Response(
                {"message": "Accès refusé"},
                status=status.HTTP_403_FORBIDDEN,
            )

        new_status = (request.data.get("status") or "").strip().lower()
        if new_status not in {"completed", "failed", "cancelled"}:
            return Response(
                {"message": "status must be completed, failed or cancelled"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            payment = resolve_uuid_or_pk(
                Payment.objects.select_related(
                    "user", "order", "method", "expedition"
                ),
                pk,
            )
        except (Payment.DoesNotExist, ValueError, TypeError) as exc:
            logger.warning("set_status lookup failed pk=%r: %s", pk, exc)
            return Response(
                {"message": "Paiement non trouvé"},
                status=status.HTTP_404_NOT_FOUND,
            )

        if payment.status not in {"pending", "processing"}:
            return Response(
                {"message": "Ce paiement ne peut plus être modifié."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Paiement commande : comparer au montant service (hors frais gateway).
        if (
            new_status == "completed"
            and payment.order_id is not None
        ):
            order = payment.order
            service_amount = _payment_service_amount(payment)
            try:
                amounts_match = (
                    order is not None
                    and order.quote_ready
                    and order.total_amount is not None
                    and order.total_amount > 0
                    and service_amount == order.total_amount
                )
            except Exception:
                amounts_match = False
            if not amounts_match:
                return Response(
                    {
                        "message": (
                            "Impossible de confirmer : devis invalide "
                            "ou montant ne correspond pas."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if new_status == "completed" and payment.expedition_id is not None:
            expedition = payment.expedition
            service_amount = _payment_service_amount(payment)
            try:
                amounts_match = (
                    expedition is not None
                    and expedition.status == "awaiting_payment"
                    and expedition.total_due_now is not None
                    and expedition.total_due_now > 0
                    and service_amount == expedition.total_due_now
                )
            except Exception:
                amounts_match = False
            if not amounts_match:
                return Response(
                    {
                        "message": (
                            "Impossible de confirmer : expédition invalide "
                            "ou montant ne correspond pas."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        payment.status = new_status
        payment.save(update_fields=["status", "updated_at"])

        if new_status == "completed" and payment.shop_order_id:
            try:
                from shop.services import mark_shop_order_paid

                mark_shop_order_paid(payment.shop_order)
            except Exception:
                logger.exception("mark_shop_order_paid failed payment=%s", payment.pk)

        meta = payment.provider_raw_response if isinstance(
            payment.provider_raw_response, dict
        ) else {}
        is_transfer = (
            meta.get("type") == "money_transfer"
            or (payment.order_id is None and (payment.reference or "").startswith("TRF"))
        )

        if is_transfer and payment.user_id:
            amount_label = _format_payment_amount(payment.amount, payment.currency)
            if new_status == "completed":
                title = "Transfert confirmé"
                body = f"Votre transfert de {amount_label} a été confirmé."
            elif new_status == "failed":
                title = "Transfert échoué"
                body = f"Votre transfert de {amount_label} a été rejeté."
            else:
                title = "Transfert annulé"
                body = f"Votre transfert de {amount_label} a été annulé."
            try:
                send_fcm_notification(
                    payment.user,
                    title,
                    body,
                    type="payment",
                    reference_id=payment.pk,
                    data={"type": "payment", "payment_id": str(payment.pk)},
                    translate=False,
                )
            except Exception:
                pass

        return Response(
            {
                "transaction": self._serialize_payment(payment, request),
                "message": f"Statut mis à jour : {payment.get_status_display()}",
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=False, methods=["post"], permission_classes=[permissions.AllowAny])
    @method_decorator(csrf_exempt)
    def webhook(self, request):
        if not verify_incoming_webhook(request):
            return Response({"message": "Invalid signature"}, status=status.HTTP_401_UNAUTHORIZED)

        payload = request.data if isinstance(request.data, dict) else {}
        event = (
            (request.headers.get("X-Webhook-Event") or "").strip()
            or (payload.get("event") or "").strip()
        )

        # Ping de test SasPay (dashboard) — ack sans traiter un paiement.
        if event == "webhook.test" or payload.get("event") == "webhook.test":
            return Response({"status": "received", "event": "webhook.test"}, status=status.HTTP_200_OK)

        # Enveloppe SasPay : {"event": "...", "data": {...}}
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if not isinstance(data, dict):
            data = {}

        with transaction.atomic():
            payment = _find_payment_for_saspay_webhook(data)
            if payment is None:
                # Compat ancien format plat {reference, status}
                reference = (
                    data.get("external_id")
                    or data.get("ref_command")
                    or data.get("reference")
                    or payload.get("reference")
                    or ""
                )
                reference = str(reference).strip()
                if reference:
                    payment = Payment.objects.filter(reference=reference).first()

            if payment is None:
                # 200 pour éviter les retries infinis sur events hors scope Bujito.
                return Response(
                    {"status": "ignored", "reason": "payment_not_found"},
                    status=status.HTTP_200_OK,
                )

            payment = Payment.objects.select_for_update().get(pk=payment.pk)

            if event.startswith("transaction.") or data.get("status") in {
                "SUCCESS",
                "FAILED",
                "CANCELLED",
                "CANCELED",
            }:
                PaymentService.apply_saspay_webhook_event(payment, event, data)
            else:
                # Ancien format : status en minuscules
                status_received = str(
                    data.get("status") or payload.get("status") or ""
                ).strip().lower()
                new_status = None
                if status_received in {"success", "completed", "paid"}:
                    new_status = "completed"
                elif status_received in {"failed", "error"}:
                    new_status = "failed"
                elif status_received in {"cancelled", "canceled"}:
                    new_status = "cancelled"
                if new_status and payment.status != new_status:
                    payment.status = new_status
                    payment.updated_at = timezone.now()
                    # Fusionner sans écraser service_amount / frais.
                    raw = (
                        dict(payment.provider_raw_response)
                        if isinstance(payment.provider_raw_response, dict)
                        else {}
                    )
                    raw["legacy_webhook"] = payload
                    payment.provider_raw_response = raw
                    payment.save(
                        update_fields=["status", "provider_raw_response", "updated_at"]
                    )

        return Response({"status": "received"}, status=status.HTTP_200_OK)

