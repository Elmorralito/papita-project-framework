"""Declarative access-governance contracts between applications and a central auth hub.

An onboarded application publishes an :class:`AppAccessManifest` describing its modules,
submodules, ``<resource>:<action>`` permissions, grantable scope hierarchy and built-in
roles without coupling the central authorization registry to application-specific code.
Scope node lifecycle changes travel upward as :class:`ScopeInstanceEvent` messages, and
grant updates travel downward as monotonic :class:`GrantSyncBatch` snapshots.

This module uses only the standard library and Pydantic, so applications can build and
validate manifests without installing optional cryptography extras.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from papita.auth.rbac import PERMISSION_PATTERN, PermissionCatalog

ContractZone = Literal["public", "vpn", "lan"]
ManifestSchemaVersion = Literal["1.0"]

_SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,62}[a-z0-9]$")
_CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


def _validate_code(value: str, *, label: str) -> str:
    if not _CODE_PATTERN.fullmatch(value):
        raise ValueError(f"invalid {label} {value!r}")
    return value


class SubmoduleSpec(BaseModel):
    """Leaf functional area inside an application module."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    display_name: str = Field(min_length=1, max_length=120)
    permissions: tuple[str, ...] = Field(min_length=1)

    @field_validator("code")
    @classmethod
    def _check_code(cls, value: str) -> str:
        return _validate_code(value, label="submodule code")

    @field_validator("permissions")
    @classmethod
    def _check_permissions(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("submodule permissions must not contain duplicates")
        for perm in value:
            if not PERMISSION_PATTERN.fullmatch(perm):
                raise ValueError(f"invalid permission {perm!r}; use '<resource>:<action>'")
        return value


class ModuleSpec(BaseModel):
    """Top-level functional module grouping direct permissions and/or submodules."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    display_name: str = Field(min_length=1, max_length=120)
    permissions: tuple[str, ...] = ()
    submodules: tuple[SubmoduleSpec, ...] = ()

    @field_validator("code")
    @classmethod
    def _check_code(cls, value: str) -> str:
        return _validate_code(value, label="module code")

    @model_validator(mode="after")
    def _check_contents(self) -> ModuleSpec:
        if not self.permissions and not self.submodules:
            raise ValueError(f"module {self.code!r} must declare permissions or submodules")
        sub_codes = [sub.code for sub in self.submodules]
        if len(set(sub_codes)) != len(sub_codes):
            raise ValueError(f"module {self.code!r} has duplicate submodule codes")
        seen: set[str] = set()
        for perm in self.all_permissions():
            if not PERMISSION_PATTERN.fullmatch(perm):
                raise ValueError(f"invalid permission {perm!r}; use '<resource>:<action>'")
            if perm in seen:
                raise ValueError(f"duplicate permission {perm!r} inside module {self.code!r}")
            seen.add(perm)
        return self

    def all_permissions(self) -> tuple[str, ...]:
        """Every permission declared directly on this module or its submodules."""
        nested = [perm for sub in self.submodules for perm in sub.permissions]
        return (*self.permissions, *nested)


class ScopeTypeSpec(BaseModel):
    """Grantable resource scope type within an application's hierarchy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    display_name: str = Field(min_length=1, max_length=120)
    parent_code: str | None = None

    @field_validator("code")
    @classmethod
    def _check_code(cls, value: str) -> str:
        return _validate_code(value, label="scope type code")

    @field_validator("parent_code")
    @classmethod
    def _check_parent(cls, value: str | None) -> str | None:
        return None if value is None else _validate_code(value, label="parent scope type code")


class RoleTemplateSpec(BaseModel):
    """Built-in role published by an application manifest."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    display_name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    permissions: tuple[str, ...] = Field(min_length=1)
    assignable_scope_types: tuple[str, ...] = ()
    tenant_wide: bool = False

    @field_validator("code")
    @classmethod
    def _check_code(cls, value: str) -> str:
        return _validate_code(value, label="role code")

    @model_validator(mode="after")
    def _check_scope_mode(self) -> RoleTemplateSpec:
        if len(set(self.permissions)) != len(self.permissions):
            raise ValueError(f"role {self.code!r} lists duplicate permissions")
        if len(set(self.assignable_scope_types)) != len(self.assignable_scope_types):
            raise ValueError(f"role {self.code!r} lists duplicate assignable_scope_types")
        if not self.tenant_wide and not self.assignable_scope_types:
            raise ValueError(
                f"role {self.code!r} must allow tenant_wide assignment or list assignable_scope_types"
            )
        return self


class AppCapabilitiesSpec(BaseModel):
    """Governance features supported by the publishing application."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allows_custom_roles: bool = True
    supports_external_collaborators: bool = True
    supported_zones: tuple[ContractZone, ...] = ("public", "vpn", "lan")

    @field_validator("supported_zones")
    @classmethod
    def _check_zones(cls, value: tuple[ContractZone, ...]) -> tuple[ContractZone, ...]:
        if not value:
            raise ValueError("supported_zones must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("supported_zones must not contain duplicates")
        return value


class AppAccessManifest(BaseModel):
    """Versioned access contract published by an application to ``papita-unified-auth``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: ManifestSchemaVersion = "1.0"
    app_slug: str
    display_name: str = Field(min_length=1, max_length=120)
    modules: tuple[ModuleSpec, ...] = Field(min_length=1)
    permission_implies: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    scope_types: tuple[ScopeTypeSpec, ...] = ()
    builtin_roles: tuple[RoleTemplateSpec, ...] = Field(min_length=1)
    capabilities: AppCapabilitiesSpec = Field(default_factory=AppCapabilitiesSpec)
    role_migrations: dict[str, str] = Field(default_factory=dict)

    @field_validator("app_slug")
    @classmethod
    def _check_slug(cls, value: str) -> str:
        if not _SLUG_PATTERN.fullmatch(value):
            raise ValueError(f"invalid app_slug {value!r}")
        return value

    @model_validator(mode="after")
    def _validate_graph(self) -> AppAccessManifest:
        self._check_modules_and_catalog()
        scope_codes = self._check_scope_tree()
        role_codes = self._check_roles(scope_codes)
        for old_role, replacement in self.role_migrations.items():
            _validate_code(old_role, label="migrated role code")
            if replacement not in role_codes:
                raise ValueError(
                    f"role_migrations[{old_role!r}] targets unknown builtin role {replacement!r}"
                )
            if old_role in role_codes:
                raise ValueError(f"role_migrations[{old_role!r}] cannot migrate a role that still exists")
        return self

    def _check_modules_and_catalog(self) -> PermissionCatalog:
        mod_codes = [mod.code for mod in self.modules]
        if len(set(mod_codes)) != len(mod_codes):
            raise ValueError("manifest has duplicate module codes")
        all_perms: list[str] = []
        seen: set[str] = set()
        for mod in self.modules:
            for perm in mod.all_permissions():
                if perm in seen:
                    raise ValueError(f"permission {perm!r} is declared in more than one module")
                seen.add(perm)
                all_perms.append(perm)
        return PermissionCatalog(all_perms, implies=self.permission_implies)

    def _check_scope_tree(self) -> set[str]:
        by_code: dict[str, ScopeTypeSpec] = {}
        for spec in self.scope_types:
            if spec.code in by_code:
                raise ValueError(f"duplicate scope type {spec.code!r}")
            by_code[spec.code] = spec
        for spec in self.scope_types:
            if spec.parent_code is not None and spec.parent_code not in by_code:
                raise ValueError(
                    f"scope type {spec.code!r} references unknown parent {spec.parent_code!r}"
                )
            visited = {spec.code}
            cursor = spec.parent_code
            while cursor is not None:
                if cursor in visited:
                    raise ValueError(f"cycle detected in scope_types at {cursor!r}")
                visited.add(cursor)
                cursor = by_code[cursor].parent_code
        return set(by_code)

    def _check_roles(self, scope_codes: set[str]) -> set[str]:
        catalog = self.to_permission_catalog()
        role_codes: set[str] = set()
        for role in self.builtin_roles:
            if role.code in role_codes:
                raise ValueError(f"duplicate builtin role {role.code!r}")
            role_codes.add(role.code)
            for perm in role.permissions:
                catalog.validate(perm)
            unknown_scopes = set(role.assignable_scope_types) - scope_codes
            if unknown_scopes:
                raise ValueError(
                    f"role {role.code!r} references unknown scope types: {sorted(unknown_scopes)}"
                )
        return role_codes

    def to_permission_catalog(self) -> PermissionCatalog:
        """Build a :class:`PermissionCatalog` from this manifest's declared permissions."""
        perms = [perm for mod in self.modules for perm in mod.all_permissions()]
        return PermissionCatalog(perms, implies=self.permission_implies)

    def sha256_digest(self) -> str:
        """Deterministic SHA-256 hex digest of the canonical manifest payload."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_manifest_compatibility(
    previous: AppAccessManifest,
    candidate: AppAccessManifest,
    *,
    referenced_roles: Iterable[str] = (),
    referenced_scope_types: Iterable[str] = (),
) -> tuple[str, ...]:
    """Return breaking-change violations when upgrading ``previous`` to ``candidate``.

    An empty tuple means ``candidate`` can be activated safely given the currently
    referenced built-in roles and scope types.
    """
    issues: list[str] = []
    if previous.app_slug != candidate.app_slug:
        issues.append(
            f"app_slug changed from {previous.app_slug!r} to {candidate.app_slug!r}"
        )
    candidate_roles = {role.code for role in candidate.builtin_roles}
    for role_code in sorted(set(referenced_roles)):
        if role_code not in candidate_roles and role_code not in candidate.role_migrations:
            issues.append(
                f"active grants reference removed role {role_code!r} without a role_migrations entry"
            )
    candidate_scopes = {scope.code for scope in candidate.scope_types}
    for scope_code in sorted(set(referenced_scope_types)):
        if scope_code not in candidate_scopes:
            issues.append(f"active grants or scopes reference removed scope_type {scope_code!r}")
    return tuple(issues)


class ScopeInstanceEvent(BaseModel):
    """Upward notification emitted by an app when a grantable scope node changes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_slug: str
    tenant_id: UUID
    operation: Literal["upsert", "deactivate"]
    scope_type: str
    external_scope_id: str = Field(min_length=1, max_length=255)
    parent_external_scope_id: str | None = Field(default=None, max_length=255)
    display_name: str = Field(min_length=1, max_length=255)
    occurred_at: datetime

    @field_validator("app_slug")
    @classmethod
    def _check_slug(cls, value: str) -> str:
        if not _SLUG_PATTERN.fullmatch(value):
            raise ValueError(f"invalid app_slug {value!r}")
        return value

    @field_validator("scope_type")
    @classmethod
    def _check_scope_type(cls, value: str) -> str:
        return _validate_code(value, label="scope_type")


class CustomRoleSyncItem(BaseModel):
    """Tenant-defined custom role distributed to a target application."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role_code: str
    display_name: str = Field(min_length=1, max_length=120)
    permissions: tuple[str, ...] = Field(min_length=1)
    assignable_scope_types: tuple[str, ...] = ()
    tenant_wide: bool = False
    version: int = Field(ge=1)
    active: bool = True

    @field_validator("role_code")
    @classmethod
    def _check_code(cls, value: str) -> str:
        return _validate_code(value, label="role_code")


class SyncedGrantItem(BaseModel):
    """Single active role grant inside a :class:`PrincipalGrantSnapshot`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role_code: str
    scope_type: str | None = None
    external_scope_id: str | None = Field(default=None, max_length=255)
    expires_at: datetime | None = None

    @field_validator("role_code")
    @classmethod
    def _check_role(cls, value: str) -> str:
        return _validate_code(value, label="role_code")

    @model_validator(mode="after")
    def _check_scope_pair(self) -> SyncedGrantItem:
        if (self.scope_type is None) != (self.external_scope_id is None):
            raise ValueError("scope_type and external_scope_id must be provided together or both omitted")
        if self.scope_type is not None:
            _validate_code(self.scope_type, label="scope_type")
        return self


class PrincipalGrantSnapshot(BaseModel):
    """Complete current authorization state of one principal within a tenant and app."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    principal_id: UUID
    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=255)
    active: bool = True
    grants: tuple[SyncedGrantItem, ...] = ()


class GrantSyncBatch(BaseModel):
    """Idempotent, monotonically ordered grant sync payload pushed from hub to app."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app_slug: str
    tenant_id: UUID
    sync_revision: int = Field(ge=1)
    custom_roles: tuple[CustomRoleSyncItem, ...] = ()
    principal_states: tuple[PrincipalGrantSnapshot, ...] = ()
    revoked_principal_ids: tuple[UUID, ...] = ()

    @field_validator("app_slug")
    @classmethod
    def _check_slug(cls, value: str) -> str:
        if not _SLUG_PATTERN.fullmatch(value):
            raise ValueError(f"invalid app_slug {value!r}")
        return value
