from __future__ import annotations

from datetime import timedelta

import fakeredis
import pytest

from papita.redis import KeyBuilder, LuaScript, digest_segment, validate_segment
from papita.redis._client import as_text, to_milliseconds


class TestKeyBuilder:
    def test_build_and_tenant(self, keys: KeyBuilder) -> None:
        assert keys.build("cache", "x") == "papita:demo:test:cache:x"
        assert keys.tenant("tenant-a", "idem") == "papita:demo:test:tenant:tenant-a:idem"
        assert keys.tenant("tenant-a") == "papita:demo:test:tenant:tenant-a"

    def test_custom_prefix_and_cluster_hash_tag(self) -> None:
        assert KeyBuilder("demo", "prod", prefix="acme").build("a") == "acme:demo:prod:a"
        tagged = KeyBuilder("demo", "prod", cluster_hash_tag=True)
        assert tagged.build("a", "b") == "papita:{demo:prod}:a:b"
        assert "papita:{demo:prod}" in repr(tagged)

    @pytest.mark.parametrize(
        "bad", ["", "a b", "a*", "a?", "a:b", "x\n", "x" * 129, "caf\u00e9", "{tag}", "a/b"]
    )
    def test_rejects_unsafe_segments(self, keys: KeyBuilder, bad: str) -> None:
        with pytest.raises(ValueError, match="invalid Redis key") as info:
            keys.build("ok", bad)
        if bad:
            assert bad not in str(info.value)

    def test_tenant_colon_cannot_alias_another_tenant(self, keys: KeyBuilder) -> None:
        with pytest.raises(ValueError, match="tenant_id"):
            keys.tenant("tenant-a:cache", "x")

    @pytest.mark.parametrize(("app", "env"), [("", "prod"), ("demo", "pr od"), ("de*mo", "prod")])
    def test_rejects_bad_root(self, app: str, env: str) -> None:
        with pytest.raises(ValueError, match="invalid Redis key"):
            KeyBuilder(app, env)

    def test_requires_a_segment(self, keys: KeyBuilder) -> None:
        with pytest.raises(ValueError, match="at least one"):
            keys.build()

    def test_validate_segment_and_digest(self) -> None:
        assert validate_segment("a.b-c_1") == "a.b-c_1"
        with pytest.raises(ValueError, match="invalid"):
            validate_segment(123)  # type: ignore[arg-type]
        digest = digest_segment("user@example.com")
        assert len(digest) == 32
        assert validate_segment(digest) == digest
        assert digest == digest_segment("user@example.com") != digest_segment("other@example.com")


class TestHelpers:
    def test_to_milliseconds(self) -> None:
        assert to_milliseconds(2, name="t") == 2000
        assert to_milliseconds(timedelta(milliseconds=1500), name="t") == 1500
        for bad in (0, -1, timedelta(0)):
            with pytest.raises(ValueError, match="t must be positive"):
                to_milliseconds(bad, name="t")

    def test_as_text(self) -> None:
        assert as_text(None) is None
        assert as_text(b"abc") == "abc"
        assert as_text(12) == "12"

    def test_lua_script_falls_back_to_eval_then_uses_cache(self, client: fakeredis.FakeRedis) -> None:
        script = LuaScript("return tonumber(ARGV[1]) + 1")
        assert client.script_exists(script.sha) == [False]
        assert script(client, [], [41]) == 42
        assert client.script_exists(script.sha) == [True]
        assert script(client, [], [1]) == 2
