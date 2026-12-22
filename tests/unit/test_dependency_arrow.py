import pytest

from golemcpp.golem import lock_built_digest
from golemcpp.golem.dependency_arrow import DependencyArrow
from golemcpp.golem.export_selection import ExportSelection


def select(imports=(), targets=()):
    return ExportSelection(imports=imports, targets=targets)


def test_an_arrow_records_the_entry_and_what_is_selected_out_of_it():
    arrow = DependencyArrow(
        id="7f03b2d1", selection=select(imports=("core",), targets=("tools",))
    )

    # The selection's fields sit beside the id rather than under one of their own,
    # which is the shape the lock has held since F2E1a.
    assert arrow.to_dict() == {
        "id": "7f03b2d1",
        "imports": ["core"],
        "targets": ["tools"],
        "not_in_built": ["imports", "targets"],
    }


def test_an_arrow_with_an_empty_selection_records_the_entry_id_alone():
    assert DependencyArrow(id="7f03b2d1").to_dict() == {"id": "7f03b2d1"}


def test_an_arrow_survives_being_read_back():
    arrow = DependencyArrow(
        id="7f03b2d1", selection=select(imports=("core",), targets=("tools",))
    )

    assert DependencyArrow.from_dict(arrow.to_dict()) == arrow


def test_the_selection_of_an_arrow_is_not_in_the_digest_of_a_build():
    # Two consumers asking different targets of one source share one build, so
    # neither field may change the name of that build.
    plain = DependencyArrow(id="7f03b2d1")
    selecting = DependencyArrow(
        id="7f03b2d1", selection=select(imports=("core",), targets=("tools",))
    )

    assert lock_built_digest.digest_record(
        {"dependencies": [selecting.to_dict()]}
    ) == lock_built_digest.digest_record({"dependencies": [plain.to_dict()]})


def test_an_arrow_without_an_entry_id_is_refused():
    with pytest.raises(ValueError, match="needs the id"):
        DependencyArrow(selection=select(targets=("tools",)))
