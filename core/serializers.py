"""Mixins DRF pour exposer l'UUID public comme `id`."""
from __future__ import annotations

import uuid as uuid_lib


class PublicUUIDSerializerMixin:
    """
    Remplace `id` numérique par l'UUID public dans la réponse API.
    Conserve `pk` (entier interne) pour debug / admin si besoin.
    """

    public_id_field = 'uuid'

    def to_representation(self, instance):
        data = super().to_representation(instance)
        public = getattr(instance, self.public_id_field, None)
        if public is not None:
            data['id'] = str(public)
            data['pk'] = instance.pk
        return data


def lookup_optional(queryset, value):
    """Comme resolve_uuid_or_pk, mais retourne None si absent ou invalide."""
    if value in (None, ''):
        return None
    try:
        return resolve_uuid_or_pk(queryset, value)
    except queryset.model.DoesNotExist:
        return None


def resolve_uuid_or_pk(queryset, value):
    """
    Résout un objet par UUID public ou, en secours, par PK entière.
    Compatible clients anciens pendant la transition.
    Les valeurs non UUID / non-entières (ex. segment d'URL custom) lèvent
    DoesNotExist → 404, jamais ValueError → 500.
    """
    text = str(value).strip()
    if not text:
        raise queryset.model.DoesNotExist()
    try:
        uid = uuid_lib.UUID(text)
        return queryset.get(uuid=uid)
    except (ValueError, TypeError, AttributeError):
        pass
    except queryset.model.DoesNotExist:
        pass

    # Image models with UUID PK
    try:
        uid = uuid_lib.UUID(text)
        return queryset.get(pk=uid)
    except (ValueError, TypeError, AttributeError, queryset.model.DoesNotExist):
        pass

    # PK entière uniquement (évite 500 sur "unread-count", etc.)
    if text.isdigit():
        try:
            return queryset.get(pk=int(text))
        except (ValueError, TypeError, queryset.model.DoesNotExist):
            raise queryset.model.DoesNotExist() from None

    raise queryset.model.DoesNotExist()


class UUIDLookupMixin:
    """À mixer dans les APIView/GenericAPIView pour lookup uuid|pk."""

    lookup_url_kwarg = 'pk'

    def get_object(self):
        from django.http import Http404

        queryset = self.filter_queryset(self.get_queryset())
        lookup = self.kwargs.get(self.lookup_url_kwarg) or self.kwargs.get('pk')
        try:
            obj = resolve_uuid_or_pk(queryset, lookup)
        except (queryset.model.DoesNotExist, ValueError, TypeError) as exc:
            raise Http404 from exc
        self.check_object_permissions(self.request, obj)
        return obj
