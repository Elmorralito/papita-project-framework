from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence

import pytest

from papita.auth.principal import AuthMethod, Principal
from papita.auth.rbac import (
    Authorizer,
    Grant,
    PermissionCatalog,
    ScopeAccess,
    UnknownPermissionError,
)
from papita.core.errors import ForbiddenError, NotFoundError

TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"

# region-1 > office-1 > team-1, region-1 > office-2; region-2 stands alone.
PARENTS: dict[str, dict[str, str | None]] = {
    TENANT: {
        "region-1": None,
        "office-1": "region-1",
        "team-1": "office-1",
        "office-2": "region-1",
        "region-2": None,
    },
    OTHER_TENANT: {"foreign-1": None},
}


class TreeResolver:
    def __init__(self) -> None:
        self.calls = 0

    def ancestors(self, tenant_id: str, scope_id: str) -> Sequence[str]:
        self.calls += 1
        tree = PARENTS.get(tenant_id, {})
        if scope_id not in tree:
            raise NotFoundError()
        chain: list[str] = []
        parent = tree[scope_id]
        while parent is not None:
            chain.append(parent)
            parent = tree[parent]
        return chain


class MemoryGrants:
    def __init__(self, grants: dict[tuple[str, str], list[Grant]] | None = None) -> None:
        self.grants = grants or {}
        self.calls = 0

    def live_grants(self, principal_id: str, tenant_id: str) -> Iterable[Grant]:
        self.calls += 1
        return list(self.grants.get((principal_id, tenant_id), []))

    def give(self, grant: Grant, tenant_id: str = TENANT) -> None:
        self.grants.setdefault((grant.principal_id, tenant_id), []).append(grant)

    def revoke_all(self, principal_id: str, tenant_id: str = TENANT) -> None:
        self.grants.pop((principal_id, tenant_id), None)


@pytest.fixture
def catalog() -> PermissionCatalog:
    return PermissionCatalog.for_resources(["items", "reports"], extra=["members:admin", "members:read"])


@pytest.fixture
def grants() -> MemoryGrants:
    return MemoryGrants()


@pytest.fixture
def resolver() -> TreeResolver:
    return TreeResolver()


@pytest.fixture
def authorizer(grants: MemoryGrants, catalog: PermissionCatalog, resolver: TreeResolver) -> Authorizer:
    return Authorizer(
        grants,
        catalog,
        resolver,
        roles={
            "viewer": frozenset({"items:read"}),
            "editor": frozenset({"items:write", "reports:read"}),
            "auditor": frozenset({"reports:read"}),
        },
        tenant_wide_roles=frozenset({"auditor"}),
    )


def principal(tenant_id: str | None = TENANT, scopes: frozenset[str] | None = None) -> Principal:
    return Principal(
        subject="user-1",
        tenant_id=tenant_id,
        session_id="s-1",
        auth_method=AuthMethod.PASSWORD,
        scopes=scopes,
    )


class TestPermissionCatalog:
    def test_write_implies_read(self, catalog: PermissionCatalog) -> None:
        assert catalog.satisfies(["items:write"], "items:read")
        assert not catalog.satisfies(["items:read"], "items:write")
        assert catalog.expand(["items:write"]) == frozenset({"items:write", "items:read"})

    def test_write_without_declared_read(self) -> None:
        only_write = PermissionCatalog(["items:write"])
        assert only_write.expand(["items:write"]) == frozenset({"items:write"})

    def test_transitive_implications(self) -> None:
        catalog = PermissionCatalog(
            ["items:admin", "items:write", "items:read"], implies={"items:admin": ["items:write"]}
        )
        assert catalog.expand(["items:admin"]) == frozenset({"items:admin", "items:write", "items:read"})

    def test_unknown_permissions_rejected(self, catalog: PermissionCatalog) -> None:
        with pytest.raises(UnknownPermissionError):
            catalog.validate("items:delete")
        with pytest.raises(UnknownPermissionError):
            catalog.expand(["items:delete"])
        with pytest.raises(UnknownPermissionError):
            catalog.satisfies(["items:read"], "items:delete")
        assert issubclass(UnknownPermissionError, ValueError)

    def test_implies_must_reference_declared(self) -> None:
        with pytest.raises(UnknownPermissionError, match="undeclared"):
            PermissionCatalog(["items:read"], implies={"items:admin": ["items:read"]})
        with pytest.raises(UnknownPermissionError, match="undeclared"):
            PermissionCatalog(["items:read"], implies={"items:read": ["items:write"]})

    @pytest.mark.parametrize("bad", ["items", "Items:read", "items:", ":read", "items:read:x", "items read"])
    def test_invalid_permission_names(self, bad: str) -> None:
        with pytest.raises(ValueError, match="invalid permission"):
            PermissionCatalog([bad])

    def test_empty_catalog_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one"):
            PermissionCatalog([])

    def test_container_protocol(self, catalog: PermissionCatalog) -> None:
        assert "items:read" in catalog
        assert "items:delete" not in catalog
        assert 42 not in catalog
        assert len(catalog) == 6
        assert repr(catalog) == "PermissionCatalog(6 permissions)"
        assert "members:admin" in catalog.permissions
        assert catalog.validate("items:read") == "items:read"

    def test_dotted_resources_and_custom_actions(self) -> None:
        catalog = PermissionCatalog.for_resources(["billing.invoices"], actions=("read", "write", "export"))
        assert catalog.satisfies(["billing.invoices:write"], "billing.invoices:read")
        assert not catalog.satisfies(["billing.invoices:write"], "billing.invoices:export")


class TestAuthorizerConstruction:
    def test_role_with_unknown_permission(
        self, grants: MemoryGrants, catalog: PermissionCatalog, resolver: TreeResolver
    ) -> None:
        with pytest.raises(UnknownPermissionError):
            Authorizer(grants, catalog, resolver, roles={"viewer": frozenset({"items:delete"})})

    @pytest.mark.parametrize("name", ["Admin", "", "1role", "role with space", "r" * 65])
    def test_invalid_role_name(
        self, grants: MemoryGrants, catalog: PermissionCatalog, resolver: TreeResolver, name: str
    ) -> None:
        with pytest.raises(ValueError, match="invalid role name"):
            Authorizer(grants, catalog, resolver, roles={name: frozenset({"items:read"})})

    def test_unknown_tenant_wide_role(
        self, grants: MemoryGrants, catalog: PermissionCatalog, resolver: TreeResolver
    ) -> None:
        with pytest.raises(ValueError, match="undefined roles"):
            Authorizer(
                grants,
                catalog,
                resolver,
                roles={"viewer": frozenset({"items:read"})},
                tenant_wide_roles=frozenset({"owner"}),
            )


class TestCan:
    def test_tenant_root_grant_covers_everything(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer"))
        assert authorizer.can(principal(), "items:read")
        assert authorizer.can(principal(), "items:read", "team-1")
        assert not authorizer.can(principal(), "items:write", "team-1")

    def test_scoped_grant_covers_subtree_only(
        self, authorizer: Authorizer, grants: MemoryGrants, resolver: TreeResolver
    ) -> None:
        grants.give(Grant("user-1", "editor", "office-1"))
        assert authorizer.can(principal(), "items:write", "office-1")
        assert authorizer.can(principal(), "items:read", "team-1")
        assert not authorizer.can(principal(), "items:write", "office-2")
        assert not authorizer.can(principal(), "items:write", "region-1")
        assert not authorizer.can(principal(), "items:write", "region-2")
        assert resolver.calls == 5

    def test_scoped_grant_does_not_satisfy_tenant_question(
        self, authorizer: Authorizer, grants: MemoryGrants, resolver: TreeResolver
    ) -> None:
        grants.give(Grant("user-1", "editor", "office-1"))
        assert not authorizer.can(principal(), "items:write")
        assert resolver.calls == 0

    def test_tenant_wide_role_anchored_anywhere(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "auditor", "team-1"))
        assert authorizer.can(principal(), "reports:read")
        assert authorizer.can(principal(), "reports:read", "region-2")
        assert not authorizer.can(principal(), "items:read", "team-1")

    def test_live_grants_checked_every_call(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer"))
        assert authorizer.can(principal(), "items:read")
        grants.revoke_all("user-1")
        assert not authorizer.can(principal(), "items:read")
        grants.give(Grant("user-1", "viewer", "region-2"))
        assert authorizer.can(principal(), "items:read", "region-2")
        assert grants.calls == 3

    def test_principal_without_tenant(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer"))
        assert not authorizer.can(principal(tenant_id=None), "items:read")
        assert grants.calls == 0

    def test_grants_are_tenant_scoped(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer"), tenant_id=OTHER_TENANT)
        assert not authorizer.can(principal(), "items:read")
        assert authorizer.can(principal(tenant_id=OTHER_TENANT), "items:read")

    def test_foreign_scope_node_fails(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer", "office-1"))
        with pytest.raises(NotFoundError):
            authorizer.can(principal(), "items:read", "foreign-1")

    def test_tenant_root_grant_does_not_cover_foreign_scope(
        self, authorizer: Authorizer, grants: MemoryGrants
    ) -> None:
        grants.give(Grant("user-1", "viewer"))
        with pytest.raises(NotFoundError):
            authorizer.can(principal(), "items:read", "foreign-1")
        with pytest.raises(NotFoundError):
            authorizer.require(principal(), "items:read", "foreign-1")

    def test_tenant_wide_role_does_not_cover_foreign_scope(
        self, authorizer: Authorizer, grants: MemoryGrants
    ) -> None:
        grants.give(Grant("user-1", "auditor", "team-1"))
        with pytest.raises(NotFoundError):
            authorizer.can(principal(), "reports:read", "foreign-1")

    def test_grant_for_other_principal_ignored(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.grants[("user-1", TENANT)] = [Grant("user-2", "viewer")]
        assert not authorizer.can(principal(), "items:read")

    def test_undefined_role_fails_closed(
        self, authorizer: Authorizer, grants: MemoryGrants, caplog: pytest.LogCaptureFixture
    ) -> None:
        grants.give(Grant("user-1", "superuser"))
        with caplog.at_level(logging.WARNING, logger="papita.auth.rbac"):
            assert not authorizer.can(principal(), "items:read")
        assert "undefined role" in caplog.text

    def test_unknown_permission_raises(self, authorizer: Authorizer) -> None:
        with pytest.raises(UnknownPermissionError):
            authorizer.can(principal(), "items:delete")

    def test_credential_scopes_narrow_grants(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "editor"))
        read_only = principal(scopes=frozenset({"items:read"}))
        assert authorizer.can(read_only, "items:read")
        assert not authorizer.can(read_only, "items:write")
        assert not authorizer.can(read_only, "reports:read")
        assert authorizer.can(principal(scopes=frozenset({"items:write"})), "items:read")

    def test_scopes_never_widen_grants(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer"))
        assert not authorizer.can(principal(scopes=frozenset({"items:write"})), "items:write")

    def test_empty_or_undeclared_scopes_deny(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "editor"))
        assert not authorizer.can(principal(scopes=frozenset()), "items:read")
        assert not authorizer.can(principal(scopes=frozenset({"everything", "items:delete"})), "items:read")


class TestRequire:
    def test_require_allows(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer", "office-1"))
        authorizer.require(principal(), "items:read", "team-1")

    def test_require_raises_forbidden(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer", "office-1"))
        with pytest.raises(ForbiddenError) as info:
            authorizer.require(principal(), "items:write", "team-1")
        assert info.value.details == {"permission": "items:write"}
        assert info.value.http_status == 403


class TestAccess:
    def test_tenant_wide_access(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer"))
        grants.give(Grant("user-1", "viewer", "office-1"))
        assert authorizer.access(principal(), "items:read") == ScopeAccess(
            tenant_wide=True, scope_ids=frozenset()
        )

    def test_tenant_wide_role_access(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "auditor", "team-1"))
        assert authorizer.access(principal(), "reports:read").tenant_wide

    def test_scoped_access(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        grants.give(Grant("user-1", "viewer", "office-1"))
        grants.give(Grant("user-1", "editor", "region-2"))
        access = authorizer.access(principal(), "items:read")
        assert access == ScopeAccess(tenant_wide=False, scope_ids=frozenset({"office-1", "region-2"}))
        assert not access.none
        assert authorizer.access(principal(), "items:write").scope_ids == frozenset({"region-2"})

    def test_no_access(self, authorizer: Authorizer, grants: MemoryGrants) -> None:
        assert authorizer.access(principal(), "items:read").none
        grants.give(Grant("user-1", "editor"))
        assert authorizer.access(principal(tenant_id=None), "items:read").none
        assert authorizer.access(principal(scopes=frozenset({"reports:read"})), "items:read").none

    def test_unknown_permission_raises(self, authorizer: Authorizer) -> None:
        with pytest.raises(UnknownPermissionError):
            authorizer.access(principal(), "items:delete")


def test_grant_is_frozen() -> None:
    grant = Grant("user-1", "viewer")
    assert grant.scope_id is None
    with pytest.raises(AttributeError):
        grant.role = "editor"  # type: ignore[misc]
