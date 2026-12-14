"""Restaure des comptes anonymisés par soft_delete_inactive_users.

Source : la sortie de la commande (lignes « soft-deleted id=… email=… phone=… »),
collée dans un fichier texte.

Usage:
  python manage.py restore_soft_deleted_users --log=soft_deleted.txt --dry-run
  python manage.py restore_soft_deleted_users --log=soft_deleted.txt

Ce qui est restauré : email, téléphone, compte réactivé.
Ce qui ne peut pas l'être (effacé) : nom, ville, photo, mot de passe,
notifications. L'utilisateur se reconnecte via « Mot de passe oublié »
(code envoyé sur son email restauré), ou via Google / Apple.
"""
import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Max
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from users.models import CustomUser

LINE_RE = re.compile(
    r'soft-deleted id=(?P<id>\d+) email=(?P<email>\S+) phone=(?P<phone>\S+)'
)


class Command(BaseCommand):
    help = 'Restaure email/téléphone et réactive des comptes soft-deleted.'

    def add_arguments(self, parser):
        parser.add_argument('--log', required=True, help='Fichier de sortie.')
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        try:
            with open(options['log'], encoding='utf-8') as fh:
                text = fh.read()
        except OSError as exc:
            raise CommandError(f'Lecture impossible : {exc}') from exc

        entries = {}
        for m in LINE_RE.finditer(text):
            entries[int(m['id'])] = (m['email'], m['phone'])
        if not entries:
            raise CommandError('Aucune ligne « soft-deleted id=… » trouvée.')

        dry_run = bool(options['dry_run'])
        last_activity = dict(
            OutstandingToken.objects.filter(user_id__in=entries)
            .values('user_id')
            .annotate(last=Max('created_at'))
            .values_list('user_id', 'last')
        )

        restored = skipped = 0
        for pk, (email, phone) in sorted(entries.items()):
            phone = None if phone == '-' else phone
            user = CustomUser.objects.filter(pk=pk).first()
            last = last_activity.get(pk)
            info = f'id={pk} {email} dernière session={last.date() if last else "jamais"}'

            if user is None:
                self.stdout.write(self.style.ERROR(f'introuvable  {info}'))
                skipped += 1
                continue
            if not user.email.endswith('@deleted.invalid'):
                self.stdout.write(f'déjà actif   {info}')
                skipped += 1
                continue
            taken = CustomUser.objects.exclude(pk=pk).filter(email__iexact=email)
            if taken.exists():
                self.stdout.write(self.style.ERROR(
                    f'email repris par un autre compte, ignoré  {info}'
                ))
                skipped += 1
                continue
            if phone and CustomUser.objects.exclude(pk=pk).filter(
                phone_number=phone
            ).exists():
                self.stdout.write(self.style.WARNING(
                    f'téléphone repris, restauré sans téléphone  {info}'
                ))
                phone = None

            if dry_run:
                self.stdout.write(f'[dry-run] restaurer  {info}')
                restored += 1
                continue

            with transaction.atomic():
                user.email = email
                user.phone_number = phone
                user.is_active = True
                user.save(update_fields=['email', 'phone_number', 'is_active'])
            self.stdout.write(self.style.SUCCESS(f'restauré     {info}'))
            restored += 1

        verb = 'à restaurer' if dry_run else 'restauré(s)'
        self.stdout.write(f'{restored} compte(s) {verb}, {skipped} ignoré(s).')
