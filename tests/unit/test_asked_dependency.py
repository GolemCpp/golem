import pytest

from golemcpp.golem import lock_built_digest
from golemcpp.golem.asked_dependency import AskedDependency


def test_an_arrow_records_the_entry_and_what_is_consumed_from_it():
    asked = AskedDependency(id="7f03b2d1", imports=("core",), targets=("tools",))

    assert asked.to_dict() == {
        "id": "7f03b2d1",
        "imports": ["core"],
        "targets": ["tools"],
        "not_in_built": ["imports", "targets"],
    }


def test_an_arrow_with_empty_fields_records_the_entry_id_alone():
    assert AskedDependency(id="7f03b2d1").to_dict() == {"id": "7f03b2d1"}


def test_an_arrow_survives_being_read_back():
    asked = AskedDependency(id="7f03b2d1", imports=("core",), targets=("tools",))

    assert AskedDependency.from_dict(asked.to_dict()) == asked


def test_the_imports_and_targets_are_not_in_the_digest_of_a_build():
    # Two consumers asking different targets of one source share one build, so
    # the asks must not change the name of that build.
    plain = AskedDependency(id="7f03b2d1")
    asking = AskedDependency(id="7f03b2d1", imports=("core",), targets=("tools",))

    assert lock_built_digest.digest_record(
        {"dependencies": [asking.to_dict()]}
    ) == lock_built_digest.digest_record({"dependencies": [plain.to_dict()]})


def test_an_arrow_without_an_entry_id_is_refused():
    with pytest.raises(ValueError, match="needs the id"):
        AskedDependency(targets=("tools",))
