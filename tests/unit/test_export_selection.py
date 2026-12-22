from golemcpp.golem.export_selection import ExportSelection


def test_a_selection_naming_neither_an_import_nor_a_target_is_empty():
    assert ExportSelection().is_empty
    assert not ExportSelection(imports=("core",)).is_empty
    assert not ExportSelection(targets=("tools",)).is_empty


def test_a_selection_records_every_field_that_is_set():
    assert ExportSelection(imports=("core",)).to_dict() == {"imports": ["core"]}
    assert ExportSelection(targets=("tools",)).to_dict() == {"targets": ["tools"]}
    assert ExportSelection().to_dict() == {}


def test_a_selection_survives_being_read_back():
    selection = ExportSelection(imports=("core",), targets=("tools",))

    assert ExportSelection.from_dict(selection.to_dict()) == selection


def test_a_dict_naming_nothing_reads_as_an_empty_selection():
    assert ExportSelection.from_dict({}) == ExportSelection()
