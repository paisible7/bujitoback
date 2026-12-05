"""Réinitialisation du mot de passe par code à usage unique envoyé par email."""
from __future__ import annotations

import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import PasswordResetCode

logger = logging.getLogger(__name__)

CODE_LENGTH = 6
CODE_TTL = timedelta(minutes=15)
MAX_ATTEMPTS = 5
# Délai minimal entre deux envois pour un même compte.
RESEND_COOLDOWN = timedelta(seconds=60)


def _generate_code() -> str:
    return ''.join(secrets.choice('0123456789') for _ in range(CODE_LENGTH))


def request_reset_code(email: str) -> None:
    """
    Envoie un code si un compte actif existe.
    Ne révèle jamais si l'email existe (réponse identique côté API).
    """
    User = get_user_model()
    user = User.objects.filter(email__iexact=email, is_active=True).first()
    if user is None:
        return

    now = timezone.now()
    recent = PasswordResetCode.objects.filter(
        user=user, created_at__gte=now - RESEND_COOLDOWN
    ).exists()
    if recent:
        return

    code = _generate_code()
    with transaction.atomic():
        # Un seul code valide à la fois.
        PasswordResetCode.objects.filter(user=user, used_at__isnull=True).update(
            used_at=now
        )
        PasswordResetCode.objects.create(
            user=user,
            code_hash=make_password(code),
            expires_at=now + CODE_TTL,
        )

    minutes = int(CODE_TTL.total_seconds() // 60)
    subject = 'Bujito Digital — code de réinitialisation'
    body = (
        f'Votre code de réinitialisation est : {code}\n\n'
        f'Il expire dans {minutes} minutes. '
        "Si vous n'êtes pas à l'origine de cette demande, ignorez cet email.\n\n"
        f'Your Bujito Digital reset code is: {code} (valid {minutes} minutes).'
    )
    try:
        send_mail(
            subject,
            body,
            getattr(settings, 'DEFAULT_FROM_EMAIL', None),
            [user.email],
            fail_silently=False,
        )
    except Exception:  # noqa: BLE001 — ne pas révéler l'erreur au client
        logger.exception('Échec envoi email de réinitialisation (user=%s)', user.pk)


def consume_reset_code(email: str, code: str):
    """
    Vérifie le code et le marque comme utilisé.
    Retourne l'utilisateur, ou None si le code est invalide / expiré.
    """
    User = get_user_model()
    code = (code or '').strip()
    if not code:
        return None
    user = User.objects.filter(email__iexact=email, is_active=True).first()
    if user is None:
        return None

    with transaction.atomic():
        entry = (
            PasswordResetCode.objects.select_for_update()
            .filter(user=user, used_at__isnull=True)
            .order_by('-created_at')
            .first()
        )
        if entry is None or not entry.is_usable:
            return None
        if entry.attempts >= MAX_ATTEMPTS:
            entry.used_at = timezone.now()
            entry.save(update_fields=['used_at'])
            return None
        if not check_password(code, entry.code_hash):
            entry.attempts += 1
            fields = ['attempts']
            if entry.attempts >= MAX_ATTEMPTS:
                entry.used_at = timezone.now()
                fields.append('used_at')
            entry.save(update_fields=fields)
            return None
        entry.used_at = timezone.now()
        entry.save(update_fields=['used_at'])
    return user
