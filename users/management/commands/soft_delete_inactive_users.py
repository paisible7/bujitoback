"""Soft-delete des comptes clients inactifs (sans activité métier).

Usage:
  python manage.py soft_delete_inactive_users --days=30 --dry-run
  python manage.py soft_delete_inactive_users --days=30

Critères (tous requis) :
  - rôle client
  - is_active=True
  - email non déjà anonymisé
  - inscrit depuis plus de N jours
  - aucune connexion NI renouvellement de session (OutstandingToken)
    depuis N jours
  - aucun order / consolidation / expédition / shop_order / payment lié

Les comptes avec historique métier sont conservés (compta / suivi colis).
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from parcels.models import Consolidation, ExpeditionRequest as Expedition, Order
from payments.models import Payment
from shop.models import ShopOrder
from users.account_deletion import anonymize_and_deactivate
from users.models import CustomUser
from users.roles import CLIENT_ROLES


class Command(BaseCommand):
    help = (
        'Soft-delete (anonymisation) des clients inactifs sans activité métier.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--days',
            type=int,
            default=30,
            help='Jours sans connexion (ou depuis inscription si jamais connecté).',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Affiche les comptes concernés sans les modifier.',
        )
        parser.add_argument(
            '--limit',
            type=int,
            default=0,
            help='Limite le nombre de suppressions (0 = pas de limite).',
        )

    def handle(self, *args, **options):
        days = max(1, int(options['days']))
        dry_run = bool(options['dry_run'])
        limit = max(0, int(options['limit']))
        cutoff = timezone.now() - timedelta(days=days)

        # Exists() plutôt que Count() : pas de jointures multipliées entre
        # relations inverses (lent et faux sur de gros volumes).
        def has(model, **extra):
            return Exists(model.objects.filter(user=OuterRef('pk'), **extra))

        qs = (
            CustomUser.objects.filter(role__in=CLIENT_ROLES, is_active=True)
            .exclude(email__iendswith='@deleted.invalid')
            .exclude(has(Order))
            .exclude(has(Consolidation))
            .exclude(has(Expedition))
            .exclude(has(ShopOrder))
            .exclude(has(Payment))
            # Activité réelle : chaque connexion ET chaque renouvellement de
            # session (rotation des refresh tokens) crée un OutstandingToken.
            # last_login seul ne suffit pas (il n'était pas renseigné en JWT).
            .exclude(
                Exists(
                    OutstandingToken.objects.filter(
                        user=OuterRef('pk'), created_at__gte=cutoff
                    )
                )
            )
            .filter(date_joined__lt=cutoff)
            .filter(Q(last_login__isnull=True) | Q(last_login__lt=cutoff))
            .order_by('date_joined')
        )

        if limit:
            qs = qs[:limit]

        users = list(qs)
        self.stdout.write(
            f'{len(users)} compte(s) client(s) inactif(s) > {days}j '
            f'sans activité métier.'
        )

        if not users:
            return

        for user in users:
            last = user.last_login or user.date_joined
            line = (
                f'id={user.pk} email={user.email} phone={user.phone_number or "-"} '
                f'joined={user.date_joined.date()} last={last.date()}'
            )
            if dry_run:
                self.stdout.write(f'[dry-run] {line}')
                continue
            anonymize_and_deactivate(user)
            self.stdout.write(self.style.WARNING(f'soft-deleted {line}'))

        if dry_run:
            self.stdout.write(
                self.style.NOTICE('Dry-run terminé — aucune modification.')
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(f'{len(users)} compte(s) anonymisé(s).')
            )
