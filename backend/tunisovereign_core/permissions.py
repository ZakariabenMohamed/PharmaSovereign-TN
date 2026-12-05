"""Role-based access control (4 roles) + governorate scoping, shared by REST and GraphQL."""
from rest_framework import permissions

from .models import StakeholderUser

R = StakeholderUser.Role
ALL_ROLES = {R.PHARMACIST, R.REGIONAL_AUDITOR, R.NATIONAL_ADMIN, R.AGENT_SERVICE}


class _RolePermission(permissions.BasePermission):
    allowed_roles: set = set()

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.role in self.allowed_roles)


class IsPharmacist(_RolePermission):
    """Any authenticated stakeholder (pharmacist and every higher role)."""
    allowed_roles = ALL_ROLES


class IsRegionalAuditor(_RolePermission):
    allowed_roles = {R.REGIONAL_AUDITOR, R.NATIONAL_ADMIN, R.AGENT_SERVICE}


class IsHumanAuditor(_RolePermission):
    """Human approval gate: the AGENT_SERVICE account must never approve its own settlements."""
    allowed_roles = {R.REGIONAL_AUDITOR, R.NATIONAL_ADMIN}


class IsNationalAdmin(_RolePermission):
    allowed_roles = {R.NATIONAL_ADMIN}


class IsAgentOrAdmin(_RolePermission):
    allowed_roles = {R.AGENT_SERVICE, R.NATIONAL_ADMIN}


def scope_queryset(queryset, user, governorate_lookup: str):
    """Pharmacists and regional auditors only see data of their own governorate."""
    if user.role in (R.PHARMACIST, R.REGIONAL_AUDITOR):
        return queryset.filter(**{governorate_lookup: user.governorate})
    return queryset


def is_in_scope(user, governorate: str) -> bool:
    if user.role in (R.PHARMACIST, R.REGIONAL_AUDITOR):
        return user.governorate == governorate
    return True
