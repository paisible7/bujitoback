"""Suppression de compte à la demande de l'utilisateur.

Les commandes, paiements et colis sont conservés (obligations comptables),
mais toutes les données personnelles du compte sont effacées et le compte
ne peut plus se connecter.
"""
import logging
import uuid

from django.db import transaction

logger = logging.getLogger(__name__)


@transaction.atomic
def anonymize_and_deactivate(user) -> None:
    from notifications.models import FCMDevice, Notification
    from rest_framework_simplejwt.token_blacklist.models import (
        BlacklistedToken,
        OutstandingToken,
    )

    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)

    FCMDevice.objects.filter(user=user).delete()
    Notification.objects.filter(user=user).delete()

    if getattr(user, 'profile_photo', None):
        try:
            user.profile_photo.delete(save=False)
        except Exception:  # noqa: BLE001 — fichier déjà absent
            logger.warning('profile photo delete failed for user %s', user.pk)

    marker = uuid.uuid4().hex[:12]
    user.email = f'deleted-{marker}@deleted.invalid'
    user.phone_number = None
    user.full_name = ''
    user.first_name = ''
    user.last_name = ''
    user.city = ''
    user.profile_photo = None
    user.is_active = False
    user.set_unusable_password()
    user.save()
