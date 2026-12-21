import json

from golemcpp.golem.directory_origin_record import DirectoryOriginRecord
from golemcpp.golem.directory_origin_record import ORIGIN_FILENAME
from golemcpp.golem.directory_origin_record import ORIGIN_VERSION
from golemcpp.golem.directory_origin_record import get_original_directory
from golemcpp.golem.locator import Locator


def test_a_copy_points_a_relative_declaration_back_at_its_origin(tmp_path):
    # `../clock` beside a copied project names a sibling of the original, since
    # a sibling of the copy holds nothing.
    origin = tmp_path / "sources" / "formatter"
    origin.mkdir(parents=True)
    copy = tmp_path / "cache" / "formatter"
    copy.mkdir(parents=True)

    DirectoryOriginRecord(Locator(origin.resolve().as_uri())).write(str(copy))

    record = DirectoryOriginRecord.read(str(copy))
    assert str(record.locator) == origin.resolve().as_uri()
    assert record.local_path == str(origin.resolve())
    assert get_original_directory(str(copy)) == str(origin.resolve())


def test_a_directory_nothing_copied_points_at_itself(tmp_path):
    clone = tmp_path / "clone"
    clone.mkdir()

    assert DirectoryOriginRecord.read(str(clone)) is None
    assert get_original_directory(str(clone)) == str(clone)


def test_a_record_written_twice_names_the_copy_that_wrote_it_last(tmp_path):
    # A copy of a copy carries the record it inherited until the copy that made
    # it writes over it.
    first = tmp_path / "first"
    second = tmp_path / "second"
    copy = tmp_path / "copy"
    for directory in (first, second, copy):
        directory.mkdir()

    DirectoryOriginRecord(Locator(first.resolve().as_uri())).write(str(copy))
    DirectoryOriginRecord(Locator(second.resolve().as_uri())).write(str(copy))

    assert get_original_directory(str(copy)) == str(second.resolve())


def test_a_record_of_another_version_reads_as_no_record(tmp_path):
    # The next resolve then copies the tree again, rather than reading a field of
    # its own name and another meaning.
    copy = tmp_path / "copy"
    copy.mkdir()
    DirectoryOriginRecord(
        Locator((tmp_path / "origin").resolve().as_uri()), copy_stats="aaaa"
    ).write(str(copy))
    path = copy / ORIGIN_FILENAME
    recorded = json.loads(path.read_text(encoding="utf-8"))
    recorded["version"] = ORIGIN_VERSION + 1
    path.write_text(json.dumps(recorded), encoding="utf-8")

    assert DirectoryOriginRecord.read(str(copy)) is None


def test_a_record_naming_no_version_reads_as_no_record(tmp_path):
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / ORIGIN_FILENAME).write_text(
        json.dumps({"locator": "file:///somewhere"}), encoding="utf-8"
    )

    assert DirectoryOriginRecord.read(str(copy)) is None
