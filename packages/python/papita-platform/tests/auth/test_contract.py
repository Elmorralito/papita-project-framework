from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from papita.auth import (
    AppAccessManifest,
    AppCapabilitiesSpec,
    CustomRoleSyncItem,
    GrantSyncBatch,
    ModuleSpec,
    PrincipalGrantSnapshot,
    RoleTemplateSpec,
    ScopeInstanceEvent,
    ScopeTypeSpec,
    SubmoduleSpec,
    SyncedGrantItem,
    UnknownPermissionError,
    check_manifest_compatibility,
)


def sample_piggies_manifest() -> AppAccessManifest:
    return AppAccessManifest(
        app_slug="piggies-vetpharma",
        display_name="VetPharma Track",
        modules=(
            ModuleSpec(
                code="stock",
                display_name="Stock",
                permissions=("stock:read", "stock:write"),
            ),
            ModuleSpec(
                code="procurement",
                display_name="Procurement",
                submodules=(
                    SubmoduleSpec(
                        code="purchase_orders",
                        display_name="Purchase Orders",
                        permissions=("procurement.po:read", "procurement.po:write", "procurement.po:approve"),
                    ),
                ),
            ),
        ),
        permission_implies={"procurement.po:approve": ("procurement.po:read",)},
        scope_types=(
            ScopeTypeSpec(code="region", display_name="Region"),
            ScopeTypeSpec(code="site", display_name="Farm / Site", parent_code="region"),
        ),
        builtin_roles=(
            RoleTemplateSpec(
                code="tenant_admin",
                display_name="Tenant Admin",
                permissions=("stock:write", "procurement.po:write", "procurement.po:approve"),
                tenant_wide=True,
            ),
            RoleTemplateSpec(
                code="inventory_manager",
                display_name="Inventory Manager",
                permissions=("stock:write", "procurement.po:read"),
                assignable_scope_types=("site",),
            ),
        ),
        capabilities=AppCapabilitiesSpec(
            allows_custom_roles=True,
            supports_external_collaborators=True,
            supported_zones=("public", "vpn", "lan"),
        ),
    )


class TestAppAccessManifest:
    def test_valid_manifest_builds_catalog_and_deterministic_digest(self) -> None:
        manifest = sample_piggies_manifest()
        catalog = manifest.to_permission_catalog()
        assert catalog.satisfies(["stock:write"], "stock:read")
        assert catalog.satisfies(["procurement.po:approve"], "procurement.po:read")
        assert len(manifest.sha256_digest()) == 64

        reloaded = AppAccessManifest.model_validate_json(manifest.model_dump_json())
        assert reloaded.sha256_digest() == manifest.sha256_digest()

    def test_rejects_duplicate_or_undeclared_permissions(self) -> None:
        with pytest.raises(ValidationError, match="declared in more than one module"):
            AppAccessManifest(
                app_slug="save-ma-money",
                display_name="Save Ma Money",
                modules=(
                    ModuleSpec(code="a", display_name="A", permissions=("accounts:read",)),
                    ModuleSpec(code="b", display_name="B", permissions=("accounts:read",)),
                ),
                builtin_roles=(
                    RoleTemplateSpec(
                        code="owner",
                        display_name="Owner",
                        permissions=("accounts:read",),
                        tenant_wide=True,
                    ),
                ),
            )

        with pytest.raises((ValidationError, UnknownPermissionError)):
            AppAccessManifest(
                app_slug="save-ma-money",
                display_name="Save Ma Money",
                modules=(
                    ModuleSpec(code="accounts", display_name="Accounts", permissions=("accounts:read",)),
                ),
                builtin_roles=(
                    RoleTemplateSpec(
                        code="owner",
                        display_name="Owner",
                        permissions=("accounts:write",),
                        tenant_wide=True,
                    ),
                ),
            )

    def test_rejects_scope_cycles_and_unknown_parents(self) -> None:
        with pytest.raises(ValidationError, match="cycle"):
            AppAccessManifest(
                app_slug="app-cycle",
                display_name="Cycle",
                modules=(ModuleSpec(code="m", display_name="M", permissions=("m:read",)),),
                scope_types=(
                    ScopeTypeSpec(code="a", display_name="A", parent_code="b"),
                    ScopeTypeSpec(code="b", display_name="B", parent_code="a"),
                ),
                builtin_roles=(
                    RoleTemplateSpec(code="r", display_name="R", permissions=("m:read",), tenant_wide=True),
                ),
            )

        with pytest.raises(ValidationError, match="unknown parent"):
            AppAccessManifest(
                app_slug="app-orphan",
                display_name="Orphan",
                modules=(ModuleSpec(code="m", display_name="M", permissions=("m:read",)),),
                scope_types=(ScopeTypeSpec(code="site", display_name="Site", parent_code="missing"),),
                builtin_roles=(
                    RoleTemplateSpec(code="r", display_name="R", permissions=("m:read",), tenant_wide=True),
                ),
            )

    def test_rejects_role_without_scope_or_unknown_scope_type(self) -> None:
        with pytest.raises(ValidationError, match="tenant_wide"):
            RoleTemplateSpec(code="orphan", display_name="Orphan", permissions=("m:read",))

        with pytest.raises(ValidationError, match="unknown scope types"):
            AppAccessManifest(
                app_slug="app-bad-scope",
                display_name="Bad Scope",
                modules=(ModuleSpec(code="m", display_name="M", permissions=("m:read",)),),
                scope_types=(ScopeTypeSpec(code="site", display_name="Site"),),
                builtin_roles=(
                    RoleTemplateSpec(
                        code="r",
                        display_name="R",
                        permissions=("m:read",),
                        assignable_scope_types=("ledger",),
                    ),
                ),
            )

    def test_manifest_compatibility_and_role_migrations(self) -> None:
        v1 = sample_piggies_manifest()
        v2_breaking = AppAccessManifest(
            app_slug="piggies-vetpharma",
            display_name="VetPharma Track",
            modules=v1.modules,
            permission_implies=v1.permission_implies,
            scope_types=(ScopeTypeSpec(code="region", display_name="Region"),),
            builtin_roles=(v1.builtin_roles[0],),
        )
        issues = check_manifest_compatibility(
            v1,
            v2_breaking,
            referenced_roles=["inventory_manager"],
            referenced_scope_types=["site"],
        )
        assert len(issues) == 2
        assert any("inventory_manager" in item for item in issues)
        assert any("site" in item for item in issues)

        v2_migrated = AppAccessManifest(
            app_slug="piggies-vetpharma",
            display_name="VetPharma Track",
            modules=v1.modules,
            permission_implies=v1.permission_implies,
            scope_types=v1.scope_types,
            builtin_roles=(v1.builtin_roles[0],),
            role_migrations={"inventory_manager": "tenant_admin"},
        )
        assert (
            check_manifest_compatibility(
                v1,
                v2_migrated,
                referenced_roles=["inventory_manager"],
                referenced_scope_types=["site"],
            )
            == ()
        )


class TestSyncPayloads:
    def test_scope_event_and_grant_sync_batch_validation(self) -> None:
        tid = uuid4()
        pid = uuid4()
        event = ScopeInstanceEvent(
            app_slug="save-ma-money",
            tenant_id=tid,
            operation="upsert",
            scope_type="ledger",
            external_scope_id="ledger-01",
            display_name="Household Ledger",
            occurred_at=datetime.now(UTC),
        )
        assert event.parent_external_scope_id is None

        batch = GrantSyncBatch(
            app_slug="save-ma-money",
            tenant_id=tid,
            sync_revision=7,
            custom_roles=(
                CustomRoleSyncItem(
                    role_code="tax_reviewer",
                    display_name="Tax Reviewer",
                    permissions=("transactions:read", "reports:export"),
                    assignable_scope_types=("ledger",),
                    version=1,
                ),
            ),
            principal_states=(
                PrincipalGrantSnapshot(
                    principal_id=pid,
                    email="reviewer@example.com",
                    display_name="External Reviewer",
                    grants=(
                        SyncedGrantItem(
                            role_code="tax_reviewer",
                            scope_type="ledger",
                            external_scope_id="ledger-01",
                        ),
                    ),
                ),
            ),
        )
        assert batch.sync_revision == 7

        with pytest.raises(ValidationError, match="provided together"):
            SyncedGrantItem(role_code="tax_reviewer", scope_type="ledger")
