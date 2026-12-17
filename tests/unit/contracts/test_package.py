import pytest
from pydantic import ValidationError

from src.contracts.package import DataPackage, Unit


def _unit(id: int = 1, type: str = "text") -> Unit:
    return Unit(
        id=id,
        markdown="hello",
        type=type,
        source_file="a.pdf",
        page=0,
    )


def test_unit_constructs_with_valid_fields() -> None:
    unit = _unit()
    assert unit.id == 1
    assert unit.type == "text"
    assert unit.markdown == "hello"
    assert unit.page == 0


def test_unit_is_immutable() -> None:
    unit = _unit()
    with pytest.raises(ValidationError):
        unit.markdown = "changed"  # type: ignore[misc]


def test_unit_accepts_any_type_value() -> None:
    """type 是 API 原值，本系统不维护取值表——白名单过滤发生在映射层。"""
    assert _unit(type="table_note").type == "table_note"


def test_unit_round_trips_through_dict() -> None:
    unit = Unit(id=3, markdown="## 标题", type="title", source_file="报告.pdf", page=2)
    assert Unit.model_validate(unit.model_dump()) == unit


def test_unit_supports_process_data_without_document_fields() -> None:
    """过程数据类 Unit 不需要 source_file/page，可携带 source_ref 与透传 metadata。"""
    unit = Unit(
        id=10,
        type="analysis_job",
        markdown="### [TMR拟合] tanh 模型拟合 Uout_inc(Im)，R²=0.999992",
        source_ref="analysis_job:job_dae65cdc94",
        metadata={"dataset_id": "data_068df91cc6", "experiment_type": "tmr"},
    )
    assert unit.source_file is None
    assert unit.page is None
    assert unit.source_ref == "analysis_job:job_dae65cdc94"
    assert Unit.model_validate_json(unit.model_dump_json()) == unit


def test_data_package_constructs_with_units() -> None:
    package = DataPackage(
        package_id="experiment/2025213223",
        units=[_unit(id=1), _unit(id=2)],
        provenance={"source_files": ["a.pdf"]},
    )
    assert package.package_id == "experiment/2025213223"
    assert len(package.units) == 2
    assert package.get_unit(2).id == 2
    assert package.get_unit(99) is None


def test_data_package_is_immutable() -> None:
    package = DataPackage(package_id="t/s", units=[], provenance={})
    with pytest.raises(ValidationError):
        package.package_id = "other"  # type: ignore[misc]


def test_data_package_rejects_duplicate_unit_ids() -> None:
    with pytest.raises(ValidationError, match="duplicate unit id 1"):
        DataPackage(package_id="t/s", units=[_unit(id=1), _unit(id=1)], provenance={})


def test_data_package_round_trips_through_dict() -> None:
    """model_validate 是把产物里的 unit_ids 解读回原文的唯一入口，字段必须无损往返。"""
    package = DataPackage(
        package_id="experiment/2025213223",
        units=[_unit(id=0), _unit(id=1, type="table")],
        provenance={"parsed_at": "2026-08-04T10:00:00", "excluded_layouts": {"foot": 3}},
    )
    assert DataPackage.model_validate(package.model_dump()) == package


def test_minimal_text_keeps_original_body_and_unknown_authorship() -> None:
    body = "  一段正文\n"
    package = DataPackage(package_id=" draft ", units=[Unit(id=0, type="text", markdown=body)])
    assert package.package_id == "draft"
    assert package.context.target == "artifact"
    assert package.context.artifact_scope == "unknown"
    assert package.units[0].markdown == body
    assert package.units[0].actor == "unknown"


@pytest.mark.parametrize(
    "patch",
    [
        {"id": True},
        {"id": "1"},
        {"id": 1.5},
        {"markdown": "  \n"},
        {"type": " "},
        {"actor": "assistant"},
        {"event_id": ""},
        {"occurred_at": "2026-12-17T10:00:00"},
        {"page": -1},
        {"page": True},
        {"extra": "cannot silently ignore"},
    ],
)
def test_invalid_unit_boundaries_are_rejected(patch: dict) -> None:
    with pytest.raises(ValidationError):
        Unit.model_validate({"id": 0, "type": "text", "markdown": "正文", **patch})


@pytest.mark.parametrize(
    "patch",
    [
        {"package_id": " "},
        {"context": {"target": "performance", "artifact_scope": "complete"}},
        {"context": {"target": "other"}},
        {"context": {"stage": " "}},
        {"context": {"unexpected": True}},
        {"unexpected": True},
    ],
)
def test_invalid_package_context_is_rejected(patch: dict) -> None:
    with pytest.raises(ValidationError):
        DataPackage.model_validate({"package_id": "p", "units": [], **patch})


@pytest.mark.parametrize("name", ["text", "process", "mixed"])
def test_v4_example_packages_round_trip(name: str) -> None:
    import json
    from pathlib import Path

    payload = json.loads(Path(f"docs/v4/examples/{name}.request.json").read_text())
    package = DataPackage.model_validate(payload["package"])
    restored = DataPackage.model_validate_json(package.model_dump_json())
    assert restored == package
    assert [u.id for u in restored.units] == [u["id"] for u in payload["package"]["units"]]
    if name != "text":
        assert package.context.target == "performance"
        assert any(u.actor == "system" for u in package.units)
        assert package.units[0].occurred_at.utcoffset().total_seconds() == 8 * 3600
