import pytest

from golemcpp.golem import lock_built_digest
from golemcpp.golem.dependency_arrow import DependencyArrow


def test_an_arrow_records_the_entry_and_what_is_consumed_from_it():
    arrow = DependencyArrow(id="7f03b2d1", imports=("core",), targets=("tools",))

    assert arrow.to_dict() == {
        "id": "7f03b2d1",
        "imports": ["core"],
        "targets": ["tools"],
        "not_in_built": ["imports", "targets"],
    }


def test_an_arrow_with_empty_fields_records_the_entry_id_alone():
    assert DependencyArrow(id="7f03b2d1").to_dict() == {"id": "7f03b2d1"}


def test_an_arrow_survives_being_read_back():
    arrow = DependencyArrow(id="7f03b2d1", imports=("core",), targets=("tools",))

    assert DependencyArrow.from_dict(arrow.to_dict()) == arrow


def test_the_imports_and_targets_are_not_in_the_digest_of_a_build():
    # Two consumers asking different targets of one source share one build, so
    # neither field may change the name of that build.
    plain = DependencyArrow(id="7f03b2d1")
    asking = DependencyArrow(id="7f03b2d1", imports=("core",), targets=("tools",))

    assert lock_built_digest.digest_record(
        {"dependencies": [asking.to_dict()]}
    ) == lock_built_digest.digest_record({"dependencies": [plain.to_dict()]})


def test_an_arrow_without_an_entry_id_is_refused():
    with pytest.raises(ValueError, match="needs the id"):
        DependencyArrow(targets=("tools",))
