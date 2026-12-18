"""API admin : statistiques, comptabilité, service client."""
from __future__ import annotations

import csv
from datetime import datetime, time
from decimal import Decimal, InvalidOperation

from django.contrib.auth import get_user_model
from django.db.models import BooleanField, Case, Count, F, Max, Q, Sum, Value, When
from django.db.models.functions import TruncDate
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework import generics
from rest_framework.views import APIView

from core.serializers import UUIDLookupMixin, resolve_uuid_or_pk
from parcels.models import Order, Parcel
from parcels.pagination import OptionalPageNumberPagination
from parcels.stats import PARCEL_RECEIVED_STATUSES, PARCEL_SENT_STATUSES
from payments.models import Payment
from payments.serializers import PaymentSerializer
from .models import (
    ClientFollowUp,
    Expense,
    SupportAutoMessage,
    SupportMessage,
    SupportQuickReply,
    SupportThreadMeta,
)
from .serializers import (
    ExpenseSerializer,
    SupportAutoMessageSerializer,
    SupportMessageSerializer,
    SupportQuickReplySerializer,
)
from .support_automation import (
    run_due_scheduled_auto_messages,
    send_first_client_message_autos,
)
from users.permissions import IsAppAdmin
from users.roles import CLIENT_ROLES, is_app_admin
from users.admin_permissions import (
    can_manage_china_expenses,
    can_view_full_accounting,
)
from users.serializers import (
    build_china_air_address,
    build_china_sea_address,
    build_china_warehouse_address,
)

CHINA_EXPENSE_CATEGORY = 'Chine'

User = get_user_model()


def _parse_date(value: str | None, *, end: bool = False):
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        day = datetime.strptime(text[:10], '%Y-%m-%d').date()
    except ValueError:
        return None
    dt = datetime.combine(day, time.max if end else time.min)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _period_bounds(request):
    start = _parse_date(request.query_params.get('from'))
    end = _parse_date(request.query_params.get('to'), end=True)
    return start, end


def _apply_created_range(qs, start, end, field='created_at'):
    if start is not None:
        qs = qs.filter(**{f'{field}__gte': start})
    if end is not None:
        qs = qs.filter(**{f'{field}__lte': end})
    return qs


def _is_grouping_payment(payment: Payment) -> bool:
    raw = payment.provider_raw_response
    if isinstance(raw, dict):
        t = (raw.get('type') or '').strip().lower()
        if t in ('grouping', 'groupage') or raw.get('was_grouped') is True:
            return True
    exp = getattr(payment, 'expedition', None)
    if exp is not None:
        if getattr(exp, 'was_grouped', False) or (getattr(exp, 'grouping_fee', None) or 0) > 0:
            return True
    return False


def _payment_meta_type(payment: Payment) -> str:
    raw = payment.provider_raw_response
    if payment.shop_order_id or (
        isinstance(raw, dict) and raw.get('type') == 'shop'
    ):
        return 'shop'
    if _is_grouping_payment(payment):
        return 'grouping'
    raw = payment.provider_raw_response
    if isinstance(raw, dict):
        t = (raw.get('type') or '').strip().lower()
        if t == 'money_transfer':
            return 'transfer'
        if t in ('grouping', 'groupage'):
            return 'grouping'
        if t == 'expedition':
            return 'expedition'
    if payment.expedition_id:
        return 'expedition'
    if payment.order_id:
        return 'order'
    return 'other'


def _filter_payments_by_type(qs, type_filter: str):
    t = (type_filter or 'all').strip().lower()
    if t in ('', 'all'):
        return qs
    if t == 'order':
        return (
            qs.filter(order_id__isnull=False, shop_order__isnull=True)
            .exclude(provider_raw_response__type='money_transfer')
            .exclude(provider_raw_response__type='shop')
        )
    if t == 'shop':
        return qs.filter(
            Q(shop_order__isnull=False)
            | Q(provider_raw_response__type='shop')
        )
    if t == 'transfer':
        return qs.filter(provider_raw_response__type='money_transfer')
    if t == 'expedition':
        return qs.filter(
            Q(expedition_id__isnull=False)
            | Q(provider_raw_response__type='expedition')
        )
    if t in ('grouping', 'groupage'):
        return qs.filter(
            Q(expedition__was_grouped=True)
            | Q(expedition__grouping_fee__gt=0)
            | Q(expedition__parcels__consolidations__status='completed')
            | Q(provider_raw_response__type__in=['grouping', 'groupage'])
            | Q(provider_raw_response__was_grouped=True)
        ).distinct()
    return qs


def _filter_payment_search(qs, params):
    name = (params.get('name') or '').strip()
    client = (params.get('client') or '').strip()
    search = (params.get('search') or '').strip()
    amount = (params.get('amount') or '').strip()
    date_value = (params.get('date') or '').strip()

    if name:
        qs = qs.filter(
            Q(user__full_name__icontains=name)
            | Q(user__email__icontains=name)
            | Q(order__client_name__icontains=name)
        )
    if client:
        qs = qs.filter(
            Q(user__full_name__icontains=client)
            | Q(user__email__icontains=client)
            | Q(user__phone_number__icontains=client)
            | Q(order__client_name__icontains=client)
            | Q(order__client_phone__icontains=client)
        )
    if search:
        qs = qs.filter(
            Q(reference__icontains=search)
            | Q(user__full_name__icontains=search)
            | Q(user__email__icontains=search)
            | Q(order__client_name__icontains=search)
        )
    if amount:
        try:
            qs = qs.filter(amount=Decimal(amount.replace(',', '.')))
        except (InvalidOperation, ValueError):
            pass
    if date_value:
        day = _parse_date(date_value)
        if day:
            qs = qs.filter(created_at__gte=day, created_at__lte=_parse_date(date_value, end=True))
    return qs


def _filter_expenses(qs, params):
    name = (params.get('name') or '').strip()
    client = (params.get('client') or '').strip()
    search = (params.get('search') or '').strip()
    amount = (params.get('amount') or '').strip()
    date_value = (params.get('date') or '').strip()

    if name:
        qs = qs.filter(name__icontains=name)
    if client:
        qs = qs.filter(
            Q(clients__full_name__icontains=client)
            | Q(clients__email__icontains=client)
            | Q(clients__phone_number__icontains=client)
        ).distinct()
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(category__icontains=search)
            | Q(description__icontains=search)
            | Q(clients__full_name__icontains=search)
            | Q(clients__email__icontains=search)
        ).distinct()
    if amount:
        try:
            qs = qs.filter(amount=Decimal(amount.replace(',', '.')))
        except (InvalidOperation, ValueError):
            pass
    if date_value:
        try:
            qs = qs.filter(expense_date=datetime.strptime(date_value[:10], '%Y-%m-%d').date())
        except ValueError:
            pass
    return qs


def _accounting_expenses(request):
    qs = Expense.objects.select_related('recorded_by').prefetch_related('clients').all()
    start, end = _period_bounds(request)
    if start:
        qs = qs.filter(expense_date__gte=start.date())
    if end:
        qs = qs.filter(expense_date__lte=end.date())
    return _filter_expenses(qs, request.query_params)


def _financial_summary(payments, expenses):
    revenues = {}
    for row in (
        payments.filter(status='completed')
        .values('currency')
        .annotate(amount=Sum('amount'))
    ):
        currency = _normalize_currency(row['currency'])
        revenues[currency] = revenues.get(currency, Decimal('0')) + (row['amount'] or Decimal('0'))

    expense_totals = {}
    loss_totals = {}
    for row in expenses.values('currency', 'entry_type').annotate(amount=Sum('amount')):
        currency = _normalize_currency(row['currency'])
        amount = row['amount'] or Decimal('0')
        if (row.get('entry_type') or 'expense') == 'loss':
            loss_totals[currency] = loss_totals.get(currency, Decimal('0')) + amount
        else:
            expense_totals[currency] = expense_totals.get(currency, Decimal('0')) + amount
    rows = []
    for currency in sorted(set(revenues) | set(expense_totals) | set(loss_totals)):
        revenue = revenues.get(currency, Decimal('0'))
        spent = expense_totals.get(currency, Decimal('0'))
        lost = loss_totals.get(currency, Decimal('0'))
        net = revenue - spent - lost
        rows.append({
            'currency': currency,
            'revenue': float(revenue),
            'expenses': float(spent),
            'losses': float(lost),
            'net': float(net),
            'profit': float(max(net, Decimal('0'))),
            # « loss » = pertes enregistrées (pas le déficit net).
            'loss': float(lost),
        })
    return rows


def _expedition_completed_totals(request, start, end):
    qs = Payment.objects.filter(status='completed')
    qs = _apply_created_range(qs, start, end, 'created_at')
    qs = _filter_payments_by_type(qs, 'expedition')
    rows = []
    for row in (
        qs.values('currency')
        .annotate(amount=Sum('amount'), count=Count('id'))
        .order_by('currency')
    ):
        rows.append({
            'currency': _normalize_currency(row['currency']),
            'amount': float(row['amount'] or 0),
            'count': row['count'] or 0,
        })
    return rows


def _normalize_currency(code: str | None) -> str:
    c = (code or 'USD').strip().upper()
    if c == 'XOF':
        return 'FCFA'
    if c == 'FC':
        return 'CDF'
    return c


def _amount_buckets(qs):
    rows = (
        qs.values('status', 'currency')
        .annotate(amount=Sum('amount'), count=Count('id'))
        .order_by('status', 'currency')
    )
    out = {}
    for row in rows:
        status = row['status'] or 'pending'
        currency = _normalize_currency(row['currency'])
        bucket = out.setdefault(status, [])
        bucket.append(
            {
                'currency': currency,
                'amount': float(row['amount'] or 0),
                'count': row['count'] or 0,
            }
        )
    return out


class AdminStatsView(APIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]

    def get(self, request):
        start, end = _period_bounds(request)

        clients_qs = User.objects.filter(role__in=CLIENT_ROLES, is_active=True)
        orders_qs = Order.objects.all()
        parcels_qs = Parcel.objects.all()
        payments_qs = Payment.objects.all()

        if start or end:
            # Orders use order_date; parcels last_updated; payments created_at
            orders_qs = _apply_created_range(orders_qs, start, end, 'order_date')
            parcels_qs = _apply_created_range(parcels_qs, start, end, 'last_updated')
            payments_qs = _apply_created_range(payments_qs, start, end, 'created_at')

        orders_by_status = [
            {'status': row['status'], 'count': row['count']}
            for row in orders_qs.values('status').annotate(count=Count('id')).order_by('status')
        ]
        parcels_by_status = [
            {'status': row['status'], 'count': row['count']}
            for row in parcels_qs.values('status').annotate(count=Count('id')).order_by('status')
        ]

        received = parcels_qs.filter(status__in=PARCEL_RECEIVED_STATUSES).count()
        sent = parcels_qs.filter(status__in=PARCEL_SENT_STATUSES).count()
        awaiting = parcels_qs.filter(status='awaiting_arrival').count()

        completed_payments = payments_qs.filter(status='completed')
        pending_payments = payments_qs.filter(status='pending')

        payments_by_day = []
        day_rows = (
            completed_payments.annotate(day=TruncDate('created_at'))
            .values('day', 'currency')
            .annotate(amount=Sum('amount'), count=Count('id'))
            .order_by('day', 'currency')
        )
        for row in day_rows:
            day = row['day']
            payments_by_day.append(
                {
                    'date': day.isoformat() if day else None,
                    'currency': _normalize_currency(row['currency']),
                    'amount': float(row['amount'] or 0),
                    'count': row['count'] or 0,
                }
            )

        revenue_by_method = []
        method_rows = (
            completed_payments.values('method__code', 'method__name', 'currency')
            .annotate(amount=Sum('amount'), count=Count('id'))
            .order_by('method__code', 'currency')
        )
        for row in method_rows:
            revenue_by_method.append(
                {
                    'method': row['method__code'] or 'unknown',
                    'method_name': row['method__name'] or row['method__code'] or '—',
                    'currency': _normalize_currency(row['currency']),
                    'amount': float(row['amount'] or 0),
                    'count': row['count'] or 0,
                }
            )

        completed_by_currency = []
        for row in (
            completed_payments.values('currency')
            .annotate(amount=Sum('amount'), count=Count('id'))
            .order_by('currency')
        ):
            completed_by_currency.append(
                {
                    'currency': _normalize_currency(row['currency']),
                    'amount': float(row['amount'] or 0),
                    'count': row['count'] or 0,
                }
            )

        return Response(
            {
                'period': {
                    'from': start.date().isoformat() if start else None,
                    'to': end.date().isoformat() if end else None,
                },
                'clients_count': clients_qs.count(),
                'orders': {
                    'total': orders_qs.count(),
                    'by_status': orders_by_status,
                },
                'parcels': {
                    'total': parcels_qs.count(),
                    'received': received,
                    'sent': sent,
                    'awaiting': awaiting,
                    'by_status': parcels_by_status,
                },
                'payments': {
                    'completed_count': completed_payments.count(),
                    'pending_count': pending_payments.count(),
                    'completed_by_currency': completed_by_currency,
                },
                'payments_by_day': payments_by_day,
                'orders_by_status': orders_by_status,
                'parcels_by_status': parcels_by_status,
                'revenue_by_method': revenue_by_method,
            }
        )


class AdminAccountingView(APIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]

    def get(self, request):
        if not can_view_full_accounting(request.user):
            # Dépenses Chine seules : pas de vue compta complète.
            if can_manage_china_expenses(request.user):
                return Response(
                    {
                        'detail': 'Accès compta complète refusé. Utilisez /expenses/ (Chine).',
                        'china_expenses_only': True,
                    },
                    status=403,
                )
            return Response({'detail': 'Accès comptabilité refusé.'}, status=403)

        start, end = _period_bounds(request)
        type_filter = request.query_params.get('type', 'all')
        page = max(1, int(request.query_params.get('page') or 1))
        page_size = min(100, max(1, int(request.query_params.get('page_size') or 20)))

        qs = Payment.objects.select_related(
            'user', 'method', 'order', 'expedition', 'shop_order'
        ).order_by('-created_at')
        qs = _apply_created_range(qs, start, end, 'created_at')
        qs = _filter_payments_by_type(qs, type_filter)
        qs = _filter_payment_search(qs, request.query_params)
        expenses = _accounting_expenses(request)
        expense_page = max(1, int(request.query_params.get('expense_page') or 1))
        expense_page_size = min(
            100, max(1, int(request.query_params.get('expense_page_size') or 20))
        )

        totals = _amount_buckets(qs)
        by_method = []
        for row in (
            qs.filter(status='completed')
            .values('method__code', 'method__name', 'currency')
            .annotate(amount=Sum('amount'), count=Count('id'))
            .order_by('method__code', 'currency')
        ):
            by_method.append(
                {
                    'method': row['method__code'] or 'unknown',
                    'method_name': row['method__name'] or '—',
                    'currency': _normalize_currency(row['currency']),
                    'amount': float(row['amount'] or 0),
                    'count': row['count'] or 0,
                }
            )

        total_count = qs.count()
        offset = (page - 1) * page_size
        page_qs = qs[offset : offset + page_size]
        transactions = PaymentSerializer(
            page_qs, many=True, context={'request': request}
        ).data
        expense_count = expenses.count()
        expense_offset = (expense_page - 1) * expense_page_size
        expense_rows = ExpenseSerializer(
            expenses.order_by('-expense_date', '-created_at')[
                expense_offset : expense_offset + expense_page_size
            ],
            many=True,
            context={'request': request},
        ).data

        return Response(
            {
                'period': {
                    'from': start.date().isoformat() if start else None,
                    'to': end.date().isoformat() if end else None,
                },
                'type': (type_filter or 'all').strip().lower() or 'all',
                'totals': {
                    'completed': totals.get('completed', []),
                    'pending': totals.get('pending', []),
                    'failed': totals.get('failed', []),
                    'cancelled': totals.get('cancelled', []),
                },
                'expedition_completed': _expedition_completed_totals(
                    request, start, end
                ),
                'by_method': by_method,
                'financial_summary': _financial_summary(qs, expenses),
                'expense_count': expense_count,
                'expense_page': expense_page,
                'expense_page_size': expense_page_size,
                'expenses': expense_rows,
                'count': total_count,
                'page': page,
                'page_size': page_size,
                'results': transactions,
            }
        )


class AdminAccountingExportView(APIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]

    def get(self, request):
        if not can_view_full_accounting(request.user):
            return Response({'detail': 'Accès export compta refusé.'}, status=403)
        start, end = _period_bounds(request)
        type_filter = request.query_params.get('type', 'all')
        qs = Payment.objects.select_related(
            'user', 'method', 'expedition', 'shop_order'
        ).order_by('-created_at')
        qs = _apply_created_range(qs, start, end, 'created_at')
        qs = _filter_payments_by_type(qs, type_filter)
        qs = _filter_payment_search(qs, request.query_params)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="accounting_export.csv"'
        response.write('\ufeff')  # Excel-friendly BOM
        writer = csv.writer(response, delimiter=';')
        writer.writerow(
            [
                'id',
                'reference',
                'status',
                'amount',
                'currency',
                'method',
                'type',
                'user_email',
                'client_name',
                'order_id',
                'expedition_id',
                'created_at',
            ]
        )
        for p in qs.iterator(chunk_size=200):
            writer.writerow(
                [
                    p.id,
                    p.reference,
                    p.status,
                    str(p.amount),
                    _normalize_currency(p.currency),
                    getattr(p.method, 'code', '') or '',
                    _payment_meta_type(p),
                    getattr(p.user, 'email', '') or '',
                    getattr(p.user, 'full_name', '') or '',
                    p.order_id or '',
                    p.expedition_id or '',
                    p.created_at.isoformat() if p.created_at else '',
                ]
            )
        return response


class AdminAccountingExpensesView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]
    serializer_class = ExpenseSerializer
    parser_classes = [JSONParser, FormParser, MultiPartParser]
    pagination_class = OptionalPageNumberPagination

    def get_queryset(self):
        if not can_manage_china_expenses(self.request.user):
            return Expense.objects.none()
        qs = _accounting_expenses(self.request)
        # Gestionnaire colis (dépenses Chine) : uniquement catégorie Chine.
        if not can_view_full_accounting(self.request.user):
            qs = qs.filter(category__icontains=CHINA_EXPENSE_CATEGORY)
        return qs

    def create(self, request, *args, **kwargs):
        if not can_manage_china_expenses(request.user):
            return Response({'detail': 'Accès dépenses refusé.'}, status=403)
        data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        if not can_view_full_accounting(request.user):
            # Force catégorie Chine pour le profil gestionnaire colis.
            cat = (data.get('category') or '').strip()
            if CHINA_EXPENSE_CATEGORY.lower() not in cat.lower():
                data['category'] = CHINA_EXPENSE_CATEGORY
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        serializer.save(recorded_by=request.user)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=201, headers=headers)


class AdminAccountingExpenseDetailView(UUIDLookupMixin, generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]
    serializer_class = ExpenseSerializer
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def get_queryset(self):
        if not can_manage_china_expenses(self.request.user):
            return Expense.objects.none()
        qs = Expense.objects.select_related('recorded_by').prefetch_related('clients')
        if not can_view_full_accounting(self.request.user):
            qs = qs.filter(category__icontains=CHINA_EXPENSE_CATEGORY)
        return qs


class AdminClientServiceView(APIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]

    def _find_client_user(self, raw_id: str):
        qs = User.objects.filter(role__in=CLIENT_ROLES)
        try:
            pk = int(raw_id)
            user = qs.filter(pk=pk).first()
            if user is not None:
                return user
        except (TypeError, ValueError):
            pass
        try:
            import uuid as _uuid
            uid = _uuid.UUID(str(raw_id))
            return qs.filter(uuid=uid).first()
        except (TypeError, ValueError):
            return None

    def get(self, request):
        search = (request.query_params.get('search') or '').strip()
        followup_only = (request.query_params.get('followup') or '').strip().lower() in (
            '1',
            'true',
            'yes',
            'on',
        )
        qs = (
            User.objects.filter(role__in=CLIENT_ROLES)
            .select_related('support_followup')
            .annotate(
                orders_count=Count('orders', distinct=True),
                parcels_count=Count('orders__parcels', distinct=True),
                parcels_received_count=Count(
                    'orders__parcels',
                    filter=Q(orders__parcels__status__in=PARCEL_RECEIVED_STATUSES),
                    distinct=True,
                ),
                parcels_sent_count=Count(
                    'orders__parcels',
                    filter=Q(orders__parcels__status__in=PARCEL_SENT_STATUSES),
                    distinct=True,
                ),
                support_messages_count=Count('support_threads', distinct=True),
                unread_support_count=Count(
                    'support_threads',
                    filter=Q(
                        support_threads__is_read=False,
                        support_threads__sender_id=F('id'),
                    ),
                    distinct=True,
                ),
                last_support_at=Max('support_threads__created_at'),
            )
        )
        if followup_only:
            qs = qs.filter(support_followup__needs_followup=True)
        if search:
            qs = qs.filter(
                Q(email__icontains=search)
                | Q(full_name__icontains=search)
                | Q(phone_number__icontains=search)
                | Q(city__icontains=search)
                | Q(support_followup__note__icontains=search)
            )
        qs = qs.order_by(
            '-unread_support_count',
            F('support_followup__needs_followup').desc(nulls_last=True),
            F('last_support_at').desc(nulls_last=True),
            '-orders_count',
            'email',
        )[:60]

        followup_count = ClientFollowUp.objects.filter(
            needs_followup=True, client__role__in=CLIENT_ROLES
        ).count()

        results = []
        for user in qs:
            recent_orders = list(
                user.orders.order_by('-order_date').values(
                    'id', 'status', 'total_amount', 'order_date'
                )[:5]
            )
            for o in recent_orders:
                if o.get('order_date'):
                    o['order_date'] = o['order_date'].isoformat()
                if isinstance(o.get('total_amount'), Decimal):
                    o['total_amount'] = float(o['total_amount'])

            recent_payments = Payment.objects.filter(user=user).order_by('-created_at')[:5]
            payments_data = PaymentSerializer(
                recent_payments, many=True, context={'request': request}
            ).data

            last_msg = (
                SupportMessage.objects.filter(client=user)
                .select_related('sender', 'client')
                .order_by('-created_at')
                .first()
            )
            last_msg_data = (
                SupportMessageSerializer(last_msg, context={'request': request}).data
                if last_msg is not None
                else None
            )

            followup_obj = getattr(user, 'support_followup', None)
            needs_followup = bool(getattr(followup_obj, 'needs_followup', False))
            followup_note = (getattr(followup_obj, 'note', '') or '').strip()
            last_reminded = getattr(followup_obj, 'last_reminded_at', None)

            results.append(
                {
                    'id': user.id,
                    'email': user.email,
                    'full_name': user.full_name or '',
                    'phone_number': user.phone_number or '',
                    'city': getattr(user, 'city', '') or '',
                    'stars': getattr(user, 'stars', 0) or 0,
                    'is_active': user.is_active,
                    'orders_count': user.orders_count,
                    'parcels_count': user.parcels_count,
                    'parcels_received_count': user.parcels_received_count,
                    'parcels_sent_count': user.parcels_sent_count,
                    'support_messages_count': user.support_messages_count,
                    'unread_support_count': user.unread_support_count,
                    'last_support_message': last_msg_data,
                    'needs_followup': needs_followup,
                    'followup_note': followup_note,
                    'last_reminded_at': (
                        last_reminded.isoformat() if last_reminded is not None else None
                    ),
                    'china_warehouse_address': build_china_warehouse_address(
                        user.full_name, user.phone_number, getattr(user, 'city', '') or ''
                    ),
                    'china_air_address': build_china_air_address(
                        user.full_name, user.phone_number, getattr(user, 'city', '') or ''
                    ),
                    'china_sea_address': build_china_sea_address(
                        user.full_name, user.phone_number, getattr(user, 'city', '') or ''
                    ),
                    'recent_orders': recent_orders,
                    'recent_payments': payments_data,
                }
            )

        return Response(
            {
                'count': len(results),
                'followup_count': followup_count,
                'results': results,
            }
        )

    def post(self, request, client_id=None):
        raw_id = (
            client_id
            or request.data.get('client_id')
            or request.data.get('client')
            or request.query_params.get('client_id')
            or request.query_params.get('client')
        )
        if not raw_id:
            return Response({'detail': 'client_id requis.'}, status=400)
        client = self._find_client_user(str(raw_id))
        if client is None:
            return Response({'detail': 'Client introuvable.'}, status=404)

        action = (request.data.get('action') or '').strip().lower()
        note = request.data.get('note')
        raw_needs = request.data.get('needs_followup')

        followup, created = ClientFollowUp.objects.get_or_create(
            client=client,
            defaults={
                'needs_followup': True,
                'note': (note or '').strip()[:500] if note is not None else '',
                'updated_by': request.user,
            },
        )
        if raw_needs is not None:
            if isinstance(raw_needs, str):
                followup.needs_followup = raw_needs.strip().lower() in (
                    '1',
                    'true',
                    'yes',
                    'on',
                )
            else:
                followup.needs_followup = bool(raw_needs)
        elif action == 'toggle' and not created:
            followup.needs_followup = not followup.needs_followup
        elif action in ('remove', 'clear', 'done'):
            followup.needs_followup = False
        elif action in ('add', 'remind', 'followup'):
            followup.needs_followup = True

        if note is not None:
            followup.note = str(note).strip()[:500]
        followup.updated_by = request.user

        sent_notification = False
        send_reminder = action == 'remind' or str(
            request.data.get('send_reminder') or ''
        ).strip().lower() in ('1', 'true', 'yes', 'on')

        if send_reminder:
            followup.last_reminded_at = timezone.now()
            reminder_title = (
                request.data.get('title') or 'Relance Service client Bujito'
            ).strip()
            default_body = (
                followup.note
                or 'Bonjour, notre équipe Service client vous relance concernant vos commandes / colis chez Bujito Digital. N’hésitez pas à nous répondre dans le chat.'
            )
            reminder_body = (request.data.get('message') or default_body).strip()

            send_in_chat = str(request.data.get('send_in_chat', 'true')).strip().lower() not in (
                '0',
                'false',
                'no',
            )
            if send_in_chat and reminder_body:
                SupportMessage.objects.create(
                    client=client,
                    sender=request.user,
                    body=reminder_body[:4000],
                    is_read=False,
                )

            try:
                from notifications.utils import send_fcm_notification

                send_fcm_notification(
                    client,
                    reminder_title,
                    reminder_body[:240],
                    type='support',
                    reference_id=str(client.pk),
                    request=request,
                    translate=False,
                )
                sent_notification = True
            except Exception:
                pass

        followup.save()
        return Response(
            {
                'client_id': client.pk,
                'needs_followup': followup.needs_followup,
                'followup_note': followup.note,
                'last_reminded_at': (
                    followup.last_reminded_at.isoformat()
                    if followup.last_reminded_at
                    else None
                ),
                'reminder_sent': sent_notification,
            }
        )


class SupportChatView(APIView):
    """Fil de chat Service client — admin (client_id ou liste de fils) ou client (son fil)."""

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def _resolve_client_id_param(self, request, client_id=None):
        if client_id is not None and str(client_id).strip():
            return str(client_id).strip()
        q_client = (request.query_params.get('client') or request.query_params.get('client_id') or '').strip()
        if q_client:
            return q_client
        if hasattr(request, 'data') and hasattr(request.data, 'get'):
            d_client = (
                request.data.get('client_id')
                or request.data.get('client')
                or ''
            )
            if str(d_client).strip():
                return str(d_client).strip()
        return None

    def _find_client_user(self, raw_id: str):
        qs = User.objects.filter(role__in=CLIENT_ROLES)
        try:
            pk = int(raw_id)
            user = qs.filter(pk=pk).first()
            if user is not None:
                return user
        except (TypeError, ValueError):
            pass
        try:
            import uuid as _uuid
            uid = _uuid.UUID(str(raw_id))
            return qs.filter(uuid=uid).first()
        except (TypeError, ValueError):
            return None

    def _client_user(self, request, client_id=None):
        if is_app_admin(request.user):
            resolved_id = self._resolve_client_id_param(request, client_id)
            if not resolved_id:
                return None, Response(
                    {'detail': 'client_id requis.'},
                    status=400,
                )
            client = self._find_client_user(resolved_id)
            if client is None:
                return None, Response({'detail': 'Client introuvable.'}, status=404)
            return client, None
        return request.user, None

    def _admin_threads_response(self, request):
        # Déclenche les envois programmés dus (1×/jour max par règle).
        try:
            run_due_scheduled_auto_messages()
        except Exception:
            pass

        search = (request.query_params.get('search') or '').strip()
        followup_only = (request.query_params.get('followup') or '').strip().lower() in (
            '1',
            'true',
            'yes',
            'on',
        )
        qs = (
            User.objects.filter(role__in=CLIENT_ROLES)
            .select_related('support_followup', 'support_thread_meta')
            .annotate(
                messages_count=Count('support_threads', distinct=True),
                unread_count=Count(
                    'support_threads',
                    filter=Q(
                        support_threads__is_read=False,
                        support_threads__sender_id=F('id'),
                    ),
                    distinct=True,
                ),
                last_message_at=Max('support_threads__created_at'),
                pinned_flag=Case(
                    When(support_thread_meta__is_pinned=True, then=Value(True)),
                    default=Value(False),
                    output_field=BooleanField(),
                ),
            )
        )
        if followup_only:
            qs = qs.filter(support_followup__needs_followup=True)
        if search:
            qs = qs.filter(
                Q(email__icontains=search)
                | Q(full_name__icontains=search)
                | Q(phone_number__icontains=search)
                | Q(city__icontains=search)
                | Q(support_followup__note__icontains=search)
            )
        # Chronologique (dernier message en premier), pas alphabétique.
        # Les clients sans message passent après ceux qui ont une activité.
        qs = qs.order_by(
            '-pinned_flag',
            '-unread_count',
            F('support_followup__needs_followup').desc(nulls_last=True),
            F('last_message_at').desc(nulls_last=True),
            '-messages_count',
            'full_name',
            'email',
        )[:100]

        threads = []
        unread_total = 0
        followup_total = ClientFollowUp.objects.filter(
            needs_followup=True, client__role__in=CLIENT_ROLES
        ).count()
        for u in qs:
            last_msg = (
                SupportMessage.objects.filter(client=u)
                .select_related('sender', 'client')
                .order_by('-created_at', '-pk')
                .first()
            )
            followup_obj = getattr(u, 'support_followup', None)
            thread_meta = getattr(u, 'support_thread_meta', None)
            needs_followup = bool(getattr(followup_obj, 'needs_followup', False))
            followup_note = (getattr(followup_obj, 'note', '') or '').strip()
            last_reminded = getattr(followup_obj, 'last_reminded_at', None)
            is_pinned = bool(getattr(thread_meta, 'is_pinned', False))
            unread_total += int(u.unread_count or 0)
            threads.append(
                {
                    'client_id': u.pk,
                    'full_name': u.full_name or '',
                    'email': u.email,
                    'phone_number': u.phone_number or '',
                    'city': getattr(u, 'city', '') or '',
                    'stars': getattr(u, 'stars', 0) or 0,
                    'messages_count': int(u.messages_count or 0),
                    'unread_count': int(u.unread_count or 0),
                    'needs_followup': needs_followup,
                    'followup_note': followup_note,
                    'is_pinned': is_pinned,
                    'last_reminded_at': (
                        last_reminded.isoformat() if last_reminded is not None else None
                    ),
                    'last_message': (
                        SupportMessageSerializer(
                            last_msg, context={'request': request}
                        ).data
                        if last_msg is not None
                        else None
                    ),
                }
            )
        return Response(
            {
                'threads': threads,
                'results': [],
                'unread_total': unread_total,
                'followup_total': followup_total,
            }
        )

    def get(self, request, client_id=None):
        if is_app_admin(request.user) and not self._resolve_client_id_param(request, client_id):
            return self._admin_threads_response(request)

        client, err = self._client_user(request, client_id)
        if err is not None:
            return err

        # mark_read=0 : lecture seule (badges accueil) sans consommer les non-lus.
        mark_read_raw = (request.query_params.get('mark_read') or '1').strip().lower()
        mark_read = mark_read_raw not in ('0', 'false', 'no', 'off')

        if mark_read:
            if is_app_admin(request.user):
                SupportMessage.objects.filter(
                    client=client, sender=client, is_read=False
                ).update(is_read=True)
            else:
                SupportMessage.objects.filter(
                    client=client, is_read=False
                ).exclude(sender=client).update(is_read=True)

        qs = SupportMessage.objects.filter(client=client).select_related(
            'sender', 'client', 'reply_to', 'reply_to__sender'
        )
        unread_count = (
            SupportMessage.objects.filter(
                client=client, is_read=False
            )
            .exclude(sender=request.user)
            .count()
        )
        followup_obj = ClientFollowUp.objects.filter(client=client).first()
        needs_followup = bool(getattr(followup_obj, 'needs_followup', False))
        followup_note = (getattr(followup_obj, 'note', '') or '').strip()
        last_reminded = getattr(followup_obj, 'last_reminded_at', None)
        thread_meta = SupportThreadMeta.objects.filter(client=client).first()
        is_pinned = bool(getattr(thread_meta, 'is_pinned', False))
        pinned_qs = (
            SupportMessage.objects.filter(client=client, is_pinned=True)
            .select_related('sender', 'client', 'reply_to', 'reply_to__sender')
            .order_by('-pinned_at', '-created_at')[:20]
        )
        # Limite les threads longs : dernières N messages (ordre chronologique).
        try:
            page_size = min(
                200, max(20, int(request.query_params.get('page_size') or 100))
            )
        except (TypeError, ValueError):
            page_size = 100
        total = qs.count()
        # Ordre chronologique strict (ancien → récent), pk en tie-break.
        ordered = qs.order_by('created_at', 'pk')
        if total > page_size:
            recent_ids = list(
                qs.order_by('-created_at', '-pk').values_list('pk', flat=True)[:page_size]
            )
            ordered = qs.filter(pk__in=recent_ids).order_by('created_at', 'pk')
        return Response(
            {
                'client_id': client.pk,
                'client_name': (client.full_name or '').strip() or client.email,
                'client_email': client.email,
                'client_phone': client.phone_number or '',
                'unread_count': unread_count,
                'needs_followup': needs_followup,
                'followup_note': followup_note,
                'is_pinned': is_pinned,
                'last_reminded_at': (
                    last_reminded.isoformat() if last_reminded is not None else None
                ),
                'count': total,
                'page_size': page_size,
                'pinned_messages': SupportMessageSerializer(
                    pinned_qs, many=True, context={'request': request}
                ).data,
                'results': SupportMessageSerializer(
                    ordered, many=True, context={'request': request}
                ).data,
            }
        )

    def post(self, request, client_id=None):
        client, err = self._client_user(request, client_id)
        if err is not None:
            return err
        body = (request.data.get('body') or '').strip()
        attachment = None
        if hasattr(request, 'FILES'):
            attachment = (
                request.FILES.get('attachment')
                or request.FILES.get('file')
                or request.FILES.get('image')
            )
        if len(body) < 1 and attachment is None:
            return Response({'detail': 'Message vide.'}, status=400)

        attachment_type = str(
            request.data.get('attachment_type') or ''
        ).strip().lower()
        if attachment_type and attachment_type not in {
            'image',
            'video',
            'audio',
            'file',
        }:
            return Response(
                {'detail': 'Type de pièce jointe invalide.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if attachment is None:
            attachment_type = ''

        reply_to = None
        raw_reply = (
            request.data.get('reply_to')
            or request.data.get('reply_to_id')
            or ''
        )
        raw_reply = str(raw_reply).strip()
        if raw_reply:
            try:
                candidate = resolve_uuid_or_pk(
                    SupportMessage.objects.filter(client=client),
                    raw_reply,
                )
                reply_to = candidate
            except SupportMessage.DoesNotExist:
                return Response(
                    {'detail': 'Message cité introuvable.'},
                    status=400,
                )

        if is_app_admin(request.user):
            SupportMessage.objects.filter(
                client=client, sender=client, is_read=False
            ).update(is_read=True)
        else:
            SupportMessage.objects.filter(
                client=client, is_read=False
            ).exclude(sender=client).update(is_read=True)

        msg = SupportMessage.objects.create(
            client=client,
            sender=request.user,
            body=body[:4000],
            attachment=attachment,
            attachment_type=attachment_type,
            reply_to=reply_to,
            is_read=False,
        )

        if not is_app_admin(request.user):
            try:
                preferred = (
                    getattr(request.user, 'preferred_language', None)
                    or request.headers.get('Accept-Language', '')[:2]
                    or None
                )
                send_first_client_message_autos(
                    client, preferred_lang=preferred
                )
            except Exception:
                pass

        # Notification push / in-app au destinataire
        try:
            from notifications.utils import notify_admins, send_fcm_notification

            if body:
                preview = body[:120]
            elif attachment is not None:
                import os
                fname = os.path.basename(str(getattr(attachment, 'name', '') or 'fichier'))
                ext = fname.rsplit('.', 1)[-1].lower() if '.' in fname else ''
                if ext in {
                    'm4a', 'aac', 'mp3', 'ogg', 'oga', 'opus', 'wav', 'webm', 'caf', 'amr', '3gp',
                }:
                    preview = 'Note vocale'
                else:
                    preview = f'Pièce jointe dans le chat : {fname}'
            else:
                preview = 'Nouveau message dans le chat support.'
            if is_app_admin(request.user):
                send_fcm_notification(
                    client,
                    'Service client Bujito',
                    preview,
                    type='support',
                    reference_id=str(client.pk),
                    data={
                        'type': 'support',
                        'client_id': str(client.pk),
                        'message_id': str(msg.pk),
                    },
                    request=request,
                    translate=False,
                )
            else:
                client_label = (client.full_name or '').strip() or client.email
                notify_admins(
                    f'Service client : {client_label}',
                    preview,
                    type='support',
                    reference_id=str(client.pk),
                    data={
                        'type': 'support',
                        'client_id': str(client.pk),
                        'client_label': client_label,
                        'message_id': str(msg.pk),
                    },
                )
        except Exception:
            pass

        msg = (
            SupportMessage.objects.select_related(
                'sender', 'client', 'reply_to', 'reply_to__sender'
            ).get(pk=msg.pk)
        )
        return Response(
            SupportMessageSerializer(msg, context={'request': request}).data,
            status=201,
        )


class SupportMessagePinView(APIView):
    """Épingler / désépingler un message du fil support."""

    permission_classes = [IsAuthenticated]

    def post(self, request, message_id):
        try:
            msg = resolve_uuid_or_pk(SupportMessage.objects.select_related('client'), message_id)
        except SupportMessage.DoesNotExist:
            return Response({'detail': 'Message introuvable.'}, status=404)

        if is_app_admin(request.user):
            pass
        elif msg.client_id != request.user.pk:
            return Response({'detail': 'Accès refusé.'}, status=403)

        pinned = request.data.get('pinned')
        if pinned is None:
            new_value = not msg.is_pinned
        else:
            new_value = str(pinned).strip().lower() in ('1', 'true', 'yes', 'on')

        msg.is_pinned = new_value
        msg.pinned_at = timezone.now() if new_value else None
        msg.save(update_fields=['is_pinned', 'pinned_at'])
        return Response(
            SupportMessageSerializer(msg, context={'request': request}).data
        )


class SupportThreadPinView(APIView):
    """Épingler / désépingler une conversation support (inbox)."""

    permission_classes = [IsAuthenticated]

    def post(self, request, client_id=None):
        if is_app_admin(request.user):
            raw = str(
                client_id
                or request.data.get('client_id')
                or request.data.get('client')
                or ''
            ).strip()
            if not raw:
                return Response({'detail': 'client_id requis.'}, status=400)
            client = SupportChatView()._find_client_user(raw)
            if client is None:
                return Response({'detail': 'Client introuvable.'}, status=404)
        else:
            client = request.user

        pinned = request.data.get('pinned')
        meta, _ = SupportThreadMeta.objects.get_or_create(client=client)
        if pinned is None:
            new_value = not meta.is_pinned
        else:
            new_value = str(pinned).strip().lower() in ('1', 'true', 'yes', 'on')

        meta.is_pinned = new_value
        meta.pinned_at = timezone.now() if new_value else None
        meta.save(update_fields=['is_pinned', 'pinned_at', 'updated_at'])
        return Response(
            {
                'client_id': client.pk,
                'is_pinned': meta.is_pinned,
                'pinned_at': meta.pinned_at.isoformat() if meta.pinned_at else None,
            }
        )


class SupportQuickReplyListCreateView(generics.ListCreateAPIView):
    """CRUD réponses rapides — lecture admin (chips chat) + gestion."""

    permission_classes = [IsAuthenticated, IsAppAdmin]
    serializer_class = SupportQuickReplySerializer

    def get_queryset(self):
        qs = SupportQuickReply.objects.all()
        lang = (self.request.query_params.get('lang') or '').strip().lower()
        active_only = (self.request.query_params.get('active') or '').strip().lower() in (
            '1',
            'true',
            'yes',
            'on',
        )
        if active_only or self.request.query_params.get('for_chat') in (
            '1',
            'true',
            'yes',
        ):
            qs = qs.filter(is_active=True)
        if lang:
            qs = qs.filter(Q(language__iexact=lang) | Q(language__iexact='all'))
        return qs.order_by('sort_order', 'id')


class SupportQuickReplyDetailView(UUIDLookupMixin, generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]
    serializer_class = SupportQuickReplySerializer
    queryset = SupportQuickReply.objects.all()


class SupportAutoMessageListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]
    serializer_class = SupportAutoMessageSerializer
    queryset = SupportAutoMessage.objects.all().order_by('name', 'id')


class SupportAutoMessageDetailView(UUIDLookupMixin, generics.RetrieveUpdateDestroyAPIView):
    permission_classes = [IsAuthenticated, IsAppAdmin]
    serializer_class = SupportAutoMessageSerializer
    queryset = SupportAutoMessage.objects.all()


class SupportAutoMessageRunDueView(APIView):
    """Force le passage des envois programmés dus (ou force=true)."""

    permission_classes = [IsAuthenticated, IsAppAdmin]

    def post(self, request):
        force = str(request.data.get('force') or '').strip().lower() in (
            '1',
            'true',
            'yes',
            'on',
        )
        result = run_due_scheduled_auto_messages(force=force)
        return Response(result)


class AdminBadgesView(APIView):
    """
    Badges de l'accueil admin : identifiants des éléments qui attendent une
    action. L'app retire ceux que l'admin a déjà ouverts sur son appareil.
    """

    permission_classes = [IsAuthenticated, IsAppAdmin]
    LIMIT = 500

    def get(self, request):
        orders = (
            Order.objects.filter(origin=Order.ORIGIN_BUJITO, quote_ready=False)
            .exclude(status='cancelled')
            .order_by('-order_date')
            .values_list('uuid', flat=True)[: self.LIMIT]
        )
        # Paiements à vérifier à la main : preuve / QR envoyé, ou paiement
        # hors page SasPay. Les checkouts SasPay abandonnés n'y figurent pas.
        payments = (
            Payment.objects.filter(status__in=['pending', 'processing'])
            .filter(
                (Q(proof_image__isnull=False) & ~Q(proof_image=''))
                | (Q(qr_image__isnull=False) & ~Q(qr_image=''))
                | Q(payment_url__isnull=True)
                | Q(payment_url='')
            )
            .order_by('-created_at')
            .values_list('uuid', flat=True)[: self.LIMIT]
        )
        return Response(
            {
                'orders_needs_quote': [str(u) for u in orders],
                'payments_to_review': [str(u) for u in payments],
            }
        )
