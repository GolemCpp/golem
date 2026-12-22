import os

from golemcpp.golem.dependency_arrow import DependencyArrow
from golemcpp.golem.export_selection import ExportSelection
from golemcpp.golem.export_selection_record import ExportSelectionRecord


def test_a_record_holds_the_selection_of_every_arrow_given():
    record = ExportSelectionRecord.from_arrows(
        [
            DependencyArrow(id="7f03b2d1"),
            DependencyArrow(
                id="7f03b2d1", selection=ExportSelection(imports=("core",))
            ),
        ]
    )

    assert record.selections == (
        ExportSelection(),
        ExportSelection(imports=("core",)),
    )


def test_the_selections_come_back_as_they_were_written(tmp_path):
    path = str(tmp_path / "selections" / "7f03b2d1.json")
    record = ExportSelectionRecord(
        selections=(
            ExportSelection(),
            ExportSelection(imports=("core",), targets=("tools",)),
        )
    )

    record.write(path)

    assert os.path.isfile(path)
    assert ExportSelectionRecord.read(path) == record


def test_a_file_that_is_not_there_reads_as_an_empty_record(tmp_path):
    assert ExportSelectionRecord.read("") == ExportSelectionRecord()
    assert ExportSelectionRecord.read(str(tmp_path / "missing.json")).selections == ()


def test_the_names_add_up_and_each_is_listed_once_in_the_order_selected():
    record = ExportSelectionRecord(
        selections=(
            ExportSelection(imports=("core",), targets=("tools",)),
            ExportSelection(imports=("extra", "core")),
            ExportSelection(targets=("samples", "tools")),
        )
    )

    assert record.list_imports() == ["core", "extra"]
    assert record.list_targets() == ["tools", "samples"]


def test_a_record_holds_an_empty_selection_only_when_one_was_made():
    assert ExportSelectionRecord(
        selections=(ExportSelection(imports=("core",)), ExportSelection())
    ).holds_an_empty_one()
    assert not ExportSelectionRecord(
        selections=(ExportSelection(imports=("core",)),)
    ).holds_an_empty_one()
    assert not ExportSelectionRecord().holds_an_empty_one()


def test_a_record_covers_another_selecting_fewer_names():
    built = ExportSelectionRecord(
        selections=(
            ExportSelection(imports=("core",), targets=("tools",)),
            ExportSelection(imports=("extra",)),
        )
    )

    assert built.covers(
        ExportSelectionRecord(selections=(ExportSelection(imports=("extra",)),))
    )
    assert built.covers(ExportSelectionRecord())
    assert not built.covers(
        ExportSelectionRecord(selections=(ExportSelection(imports=("other",)),))
    )
    assert not built.covers(
        ExportSelectionRecord(selections=(ExportSelection(targets=("samples",)),))
    )


def test_the_same_names_cover_each_other_whichever_selection_holds_them():
    # Two declarations naming one export each, against one naming both: the same
    # names, grouped differently, and a build of either covers the other.
    apart = ExportSelectionRecord(
        selections=(
            ExportSelection(imports=("core",)),
            ExportSelection(imports=("extra",)),
        )
    )
    together = ExportSelectionRecord(
        selections=(ExportSelection(imports=("core", "extra")),)
    )

    assert apart.covers(together)
    assert together.covers(apart)


def test_a_record_without_an_empty_selection_does_not_cover_one():
    # An empty selection names nothing to compare, and the defaults it stands for
    # are only built where one was received.
    built = ExportSelectionRecord(selections=(ExportSelection(imports=("core",)),))

    assert not built.covers(ExportSelectionRecord(selections=(ExportSelection(),)))
    assert ExportSelectionRecord(selections=(ExportSelection(),)).covers(
        ExportSelectionRecord(selections=(ExportSelection(),))
    )


def test_merging_two_records_keeps_each_selection_once():
    first = ExportSelectionRecord(
        selections=(ExportSelection(imports=("core",)), ExportSelection())
    )
    second = ExportSelectionRecord(
        selections=(ExportSelection(), ExportSelection(targets=("tools",)))
    )

    assert first.merge(second).selections == (
        ExportSelection(imports=("core",)),
        ExportSelection(),
        ExportSelection(targets=("tools",)),
    )
