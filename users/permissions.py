from rest_framework import permissions

from .roles import is_app_admin


class IsAdminUser(permissions.BasePermission):
    """
    Accès réservé aux admins app / superusers, lecture comprise.

    (Auparavant les méthodes GET étaient ouvertes à tout utilisateur
    authentifié, ce qui exposait lots MCO, imports, etc. aux clients.)
    """

    def has_permission(self, request, view):
        return is_app_admin(request.user)

    def has_object_permission(self, request, view, obj):
        return is_app_admin(request.user)


class IsAppAdmin(permissions.BasePermission):
    """Accès réservé aux admins de l'application (admin + superuser)."""

    def has_permission(self, request, view):
        return is_app_admin(request.user)
