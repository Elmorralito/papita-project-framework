"""Role-based access control over a tenant's scope tree, using live grants.

* A :class:`PermissionCatalog` declares every permission (``items:read``,
  ``items:write``, ...). ``<resource>:write`` implies ``<resource>:read`` when both are
  declared, and extra implications can be listed. Unknown permissions are rejected.
* Roles bundle permissions. A :class:`Grant` gives a principal a role anchored at a
  scope node (``scope_id``) or at the tenant root (``scope_id=None``).
* Scope nodes form a tree inside a tenant (for example ``region > office > team``). A
  grant at a node covers that node and every descendant; :class:`ScopeResolver` supplies
  the ancestors of a node.
* Roles listed in ``tenant_wide_roles`` cover the whole tenant wherever they are anchored.

:class:`Authorizer` loads grants from a :class:`GrantRepository` on every check, so
revoking a grant takes effect immediately. Token role claims are never consulted.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from papita.auth.principal import Principal
from papita.core.errors import ForbiddenError

logger = logging.getLogger(__name__)

PERMISSION_PATTERN = re.compile(r"^[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)*:[a-z][a-z0-9_-]*$")
_ROLE_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


class UnknownPermissionError(ValueError):
    """A permission or role references something the catalog does not declare."""


class PermissionCatalog:
    """The closed set of permissions an application understands.

    ``implies`` maps a permission to others it grants (for example
    ``{"items:admin": ["items:write"]}``); implications are transitive.
    """

    def __init__(
        self, permissions: Iterable[str], *, implies: Mapping[str, Iterable[str]] | None = None
    ) -> None:
        declared = frozenset(permissions)
        if not declared:
            raise ValueError("a permission catalog needs at least one permission")
        for permission in declared:
            if not PERMISSION_PATTERN.fullmatch(permission):
                raise ValueError(f"invalid permission {permission!r}; use '<resource>:<action>'")
        direct: dict[str, set[str]] = {permission: set() for permission in declared}
        for permission in declared:
            resource, _, action = permission.rpartition(":")
            if action == "write" and f"{resource}:read" in declared:
                direct[permission].add(f"{resource}:read")
        for source, targets in (implies or {}).items():
            implied = tuple(targets)
            unknown = {source, *implied} - declared
            if unknown:
                raise UnknownPermissionError(f"implies references undeclared permissions: {sorted(unknown)}")
            direct[source].update(implied)
        self._permissions = declared
        self._closure = {permission: _reachable(permission, direct) for permission in declared}

    @classmethod
    def for_resources(
        cls,
        resources: Iterable[str],
        *,
        actions: Sequence[str] = ("read", "write"),
        extra: Iterable[str] = (),
        implies: Mapping[str, Iterable[str]] | None = None,
    ) -> PermissionCatalog:
        """Catalog with ``<resource>:<action>`` for every pair, plus ``extra`` permissions."""
        generated = [f"{resource}:{action}" for resource in resources for action in actions]
        return cls([*generated, *extra], implies=implies)

    def __contains__(self, permission: object) -> bool:
        return permission in self._permissions

    def __len__(self) -> int:
        return len(self._permissions)

    def __repr__(self) -> str:
        return f"PermissionCatalog({len(self._permissions)} permissions)"

    @property
    def permissions(self) -> frozenset[str]:
        """Every declared permission."""
        return self._permissions

    def validate(self, permission: str) -> str:
        """Return ``permission`` or raise :class:`UnknownPermissionError`."""
        if permission not in self._permissions:
            raise UnknownPermissionError(f"unknown permission {permission!r}")
        return permission

    def expand(self, held: Iterable[str]) -> frozenset[str]:
        """``held`` plus everything it implies. Every entry must be declared."""
        expanded: set[str] = set()
        for permission in held:
            expanded |= self._closure[self.validate(permission)]
        return frozenset(expanded)

    def satisfies(self, held: Iterable[str], needed: str) -> bool:
        """True when ``held`` (after expansion) grants ``needed``."""
        self.validate(needed)
        return needed in self.expand(held)


@dataclass(frozen=True, slots=True)
class Grant:
    """``role`` held by ``principal_id``, anchored at ``scope_id`` (``None`` = tenant root)."""

    principal_id: str
    role: str
    scope_id: str | None = None


@dataclass(frozen=True, slots=True)
class ScopeAccess:
    """Where a principal holds a permission: everywhere, or under these scope nodes."""

    tenant_wide: bool
    scope_ids: frozenset[str]

    @property
    def none(self) -> bool:
        """True when the permission is held nowhere."""
        return not self.tenant_wide and not self.scope_ids


class ScopeResolver(Protocol):
    """Port that walks the scope tree."""

    def ancestors(self, tenant_id: str, scope_id: str) -> Sequence[str]:
        """Ancestors of ``scope_id``, nearest first, excluding the node itself.

        Must raise (for example ``NotFoundError``) when the node does not exist in
        ``tenant_id``, so a node from another tenant can never match a grant.
        """
        ...


class GrantRepository(Protocol):
    """Port that reads the current grants from the database."""

    def live_grants(self, principal_id: str, tenant_id: str) -> Iterable[Grant]:
        """Active (unexpired, unrevoked) grants of ``principal_id`` in ``tenant_id``."""
        ...


class Authorizer:
    """Answer "may this principal do X here?" from live grants.

    ``roles`` maps role names to the permissions they bundle; every permission must be in
    ``catalog``. Grants that reference an unknown role are ignored (and logged), which
    fails closed.
    """

    def __init__(
        self,
        grants: GrantRepository,
        catalog: PermissionCatalog,
        resolver: ScopeResolver,
        roles: Mapping[str, frozenset[str]],
        tenant_wide_roles: frozenset[str] = frozenset(),
    ) -> None:
        expanded: dict[str, frozenset[str]] = {}
        for role, permissions in roles.items():
            if not _ROLE_PATTERN.fullmatch(role):
                raise ValueError(f"invalid role name {role!r}")
            expanded[role] = catalog.expand(permissions)
        unknown_wide = set(tenant_wide_roles) - expanded.keys()
        if unknown_wide:
            raise ValueError(f"tenant_wide_roles references undefined roles: {sorted(unknown_wide)}")
        self._grants = grants
        self._catalog = catalog
        self._resolver = resolver
        self._roles = expanded
        self._tenant_wide = frozenset(tenant_wide_roles)

    def can(self, principal: Principal, permission: str, scope_id: str | None = None) -> bool:
        """True when a live grant gives ``principal`` ``permission`` at ``scope_id``.

        ``scope_id=None`` asks about the tenant as a whole, which only tenant-root grants
        and ``tenant_wide_roles`` satisfy. A given ``scope_id`` is always resolved through
        :class:`ScopeResolver`, even for tenant-wide grants, so a node from another tenant
        raises the resolver's error instead of being authorized.

        Raises:
            UnknownPermissionError: ``permission`` is not declared in the catalog.
        """
        self._catalog.validate(permission)
        tenant_id = principal.tenant_id
        if tenant_id is None:
            return False
        if principal.scopes is not None and not self._catalog.satisfies(
            self._declared(principal.scopes), permission
        ):
            return False
        matching = self._matching_grants(principal, tenant_id, permission)
        if not matching:
            return False
        anchors: set[str | None] = set()
        if scope_id is not None:
            anchors = {scope_id, *self._resolver.ancestors(tenant_id, scope_id)}
        if any(grant.scope_id is None or grant.role in self._tenant_wide for grant in matching):
            return True
        return any(grant.scope_id in anchors for grant in matching)

    def require(self, principal: Principal, permission: str, scope_id: str | None = None) -> None:
        """Raise ``ForbiddenError`` unless :meth:`can` allows the action."""
        if not self.can(principal, permission, scope_id):
            raise ForbiddenError(details={"permission": permission})

    def access(self, principal: Principal, permission: str) -> ScopeAccess:
        """Where ``principal`` holds ``permission``, for filtering list queries.

        ``scope_ids`` are the anchors of matching grants; their descendants are covered
        too, so a query should include each anchor's subtree.
        """
        self._catalog.validate(permission)
        tenant_id = principal.tenant_id
        denied = ScopeAccess(tenant_wide=False, scope_ids=frozenset())
        if tenant_id is None:
            return denied
        if principal.scopes is not None and not self._catalog.satisfies(
            self._declared(principal.scopes), permission
        ):
            return denied
        matching = self._matching_grants(principal, tenant_id, permission)
        if any(grant.scope_id is None or grant.role in self._tenant_wide for grant in matching):
            return ScopeAccess(tenant_wide=True, scope_ids=frozenset())
        return ScopeAccess(
            tenant_wide=False,
            scope_ids=frozenset(grant.scope_id for grant in matching if grant.scope_id is not None),
        )

    def _matching_grants(self, principal: Principal, tenant_id: str, permission: str) -> list[Grant]:
        matching: list[Grant] = []
        for grant in self._grants.live_grants(principal.subject, tenant_id):
            if grant.principal_id != principal.subject:
                continue
            bundled = self._roles.get(grant.role)
            if bundled is None:
                logger.warning("ignoring grant with undefined role %r", grant.role)
                continue
            if permission in bundled:
                matching.append(grant)
        return matching

    def _declared(self, scopes: Iterable[str]) -> list[str]:
        return [scope for scope in scopes if scope in self._catalog]


def _reachable(start: str, edges: Mapping[str, set[str]]) -> frozenset[str]:
    seen = {start}
    stack = [start]
    while stack:
        for target in edges[stack.pop()]:
            if target not in seen:
                seen.add(target)
                stack.append(target)
    return frozenset(seen)
