"""ADR-011: schema compatibility check used by CI (no registry)."""

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import fastavro
import pytest

from pipelines.kafka.schema_compat import (
    SCHEMA_DIR,
    avro_backward_errors,
    check_repository,
    compatibility_errors,
    main,
    policy_errors,
)

FIXTURES = Path(__file__).parent / "fixtures" / "avro"
BASE = json.loads((FIXTURES / "base.avsc").read_text("utf-8"))
SAMPLE = {"event_id": "e1", "count": 3, "kind": "B", "tags": ["x"], "timestamp": 1_767_225_600_000}


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def _fastavro_reads(new: dict, old: dict) -> bool:
    """Ground truth for Avro resolution: write SAMPLE with ``old``, read with ``new``."""
    buf = io.BytesIO()
    fastavro.schemaless_writer(buf, fastavro.parse_schema(old), SAMPLE)
    buf.seek(0)
    try:
        fastavro.schemaless_reader(buf, fastavro.parse_schema(old), fastavro.parse_schema(new))
    except Exception:  # noqa: BLE001
        return False
    return True


OK = sorted(p.name for p in FIXTURES.glob("ok_*.avsc"))
BAD = sorted(p.name for p in FIXTURES.glob("bad_*.avsc"))


@pytest.mark.parametrize("name", OK)
def test_compatible_changes_pass(name: str) -> None:
    new = _load(name)
    assert compatibility_errors(new, [("base", BASE)]) == []
    assert _fastavro_reads(new, BASE)


@pytest.mark.parametrize("name", BAD)
def test_incompatible_changes_fail(name: str) -> None:
    assert compatibility_errors(_load(name), [("base", BASE)]) != []


@pytest.mark.parametrize(
    ("name", "avro", "policy"),
    [
        # Avro itself allows removal, promotion and logical-type changes; STAS does not
        ("bad_removed_field.avsc", False, True),
        ("bad_type_promoted.avsc", False, True),
        ("bad_logical_type_dropped.avsc", False, True),
        ("bad_renamed.avsc", False, True),
        # These break Avro resolution too
        ("bad_added_without_default.avsc", True, False),
        ("bad_type_changed.avsc", True, True),
        ("bad_enum_symbol_removed.avsc", True, True),
    ],
)
def test_which_rule_catches_it(name: str, avro: bool, policy: bool) -> None:
    new = _load(name)
    assert bool(avro_backward_errors(new, BASE)) is avro
    assert bool(policy_errors(new, BASE)) is policy
    if avro:  # our resolver agrees with fastavro
        assert not _fastavro_reads(new, BASE)
    else:
        assert _fastavro_reads(new, BASE)


def test_messages_name_the_field() -> None:
    errors = compatibility_errors(_load("bad_added_without_default.avsc"), [("v1", BASE)])
    assert errors == ["vs v1: SampleEvent.repo: added without a default"]
    (renamed,) = policy_errors(_load("bad_renamed.avsc"), BASE)
    assert "renamed to total" in renamed


def test_transitive_against_every_version() -> None:
    v2 = _load("ok_added_with_default.avsc")
    # v3 drops v2's default-less re-declaration: fine vs v2, but check all versions
    v3 = json.loads(json.dumps(v2))
    v3["fields"] = [f for f in v3["fields"] if f["name"] != "count"]
    errors = compatibility_errors(v3, [("v1", BASE), ("v2", v2)])
    assert any(e.startswith("vs v1") for e in errors)
    assert any(e.startswith("vs v2") for e in errors)


def test_nested_and_union_resolution() -> None:
    old = {
        "type": "record",
        "name": "Outer",
        "fields": [
            {
                "name": "inner",
                "type": {
                    "type": "record",
                    "name": "Inner",
                    "fields": [{"name": "a", "type": "int"}],
                },
            },
            {"name": "maybe", "type": ["null", "string"], "default": None},
        ],
    }
    new = json.loads(json.dumps(old))
    new["fields"][0]["type"]["fields"].append({"name": "b", "type": "string", "default": ""})
    assert compatibility_errors(new, [("old", old)]) == []
    broken = json.loads(json.dumps(old))
    broken["fields"][1]["type"] = "string"  # null branch can no longer be read
    assert avro_backward_errors(broken, old)


# ── Repository check (what CI runs) ───────────────────────────────────────────


def test_repository_schemas_are_compatible() -> None:
    assert check_repository() == dict.fromkeys(
        sorted(p.name for p in SCHEMA_DIR.glob("*.avsc")), []
    )


def _repo(tmp_path: Path, current: str, history: list[str]) -> Path:
    schemas = tmp_path / "schemas"
    (schemas / "history").mkdir(parents=True)
    shutil.copy(FIXTURES / current, schemas / "sample_event.avsc")
    for i, name in enumerate(history, start=1):
        shutil.copy(FIXTURES / name, schemas / "history" / f"sample_event.v{i}.avsc")
    return schemas


def test_cli_fails_on_removed_field(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    schemas = _repo(tmp_path, "bad_removed_field.avsc", ["base.avsc"])
    assert main(["--schema-dir", str(schemas)]) == 1
    assert "count: field removed" in capsys.readouterr().out


def test_cli_fails_on_field_without_default(tmp_path: Path) -> None:
    schemas = _repo(tmp_path, "bad_added_without_default.avsc", ["base.avsc"])
    assert main(["--schema-dir", str(schemas)]) == 1


def test_cli_passes_compatible_change(tmp_path: Path) -> None:
    schemas = _repo(tmp_path, "ok_added_with_default.avsc", ["base.avsc"])
    assert main(["--schema-dir", str(schemas)]) == 0


def test_changed_schema_must_archive_its_base_version(tmp_path: Path) -> None:
    schemas = _repo(tmp_path, "ok_added_with_default.avsc", [])
    report = check_repository(schemas, base={"sample_event.avsc": BASE})
    assert report["sample_event.avsc"] == [
        "changed since base: copy the base version to history/sample_event.v1.avsc"
    ]
    archived = _repo(tmp_path / "b", "ok_added_with_default.avsc", ["base.avsc"])
    assert check_repository(archived, base={"sample_event.avsc": BASE}) == {
        "sample_event.avsc": []
    }


def test_unchanged_schema_needs_no_history(tmp_path: Path) -> None:
    schemas = _repo(tmp_path, "base.avsc", [])
    assert check_repository(schemas, base={"sample_event.avsc": BASE}) == {
        "sample_event.avsc": []
    }
