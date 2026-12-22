from golemcpp.golem import overrides_record
from golemcpp.golem.dependency_resolution import DependencyResolution
from golemcpp.golem.overrides_record import OverrideEffect
from golemcpp.golem.overrides_record import OverridesRecord
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId


def make_effect(entry_id, name="json", **changed):
    return OverrideEffect(
        id=entry_id,
        identity="@{}@example@github.com".format(name),
        changed=overrides_record.make_changed(changed),
    )


def test_a_scalar_is_rendered_the_way_the_request_beside_it_reads():
    # A declaration holds these as a list of one, and the request the record sits
    # beside holds one value.
    changed = overrides_record.make_changed(
        {"link": (["static"], ["shared"]), "version": ("^3.0.0", "^4.0.0")}
    )

    assert changed == {
        "link": {"from": "static", "to": "shared"},
        "version": {"from": "^3.0.0", "to": "^4.0.0"},
    }


def test_a_value_a_declaration_never_held_is_rendered_as_nothing():
    changed = overrides_record.make_changed({"variant": ([], ["debug"])})

    assert changed == {"variant": {"from": "", "to": "debug"}}


def test_a_forced_resolution_is_rendered_as_a_lock_describes_one():
    forced = DependencyResolution(
        identity=SourceId.parse("@json@nlohmann@github.com"),
        version=ResolvedVersion(reference="v3.12.0", revision="55f9368"),
    )

    changed = overrides_record.make_changed(
        {"resolved": (DependencyResolution(), forced)}
    )

    assert changed == {
        "resolved": {
            "from": "nothing",
            "to": "@json@nlohmann@github.com 55f9368",
        }
    }


def test_a_record_joins_what_the_resolves_below_reported():
    # An id is global, therefore one dependency is one effect however many
    # resolves saw it.
    record = OverridesRecord()
    record.add(make_effect("aaaa1111", link=(["static"], ["shared"])))
    below = OverridesRecord()
    below.add(make_effect("bbbb2222", name="fmt", version=("^9.0.0", "^10.0.0")))
    below.add(make_effect("aaaa1111", link=(["static"], ["shared"])))

    record.merge(below)

    assert set(record.effects) == {"aaaa1111", "bbbb2222"}


def test_a_record_reads_for_the_entries_a_lock_beside_it_holds():
    record = OverridesRecord()
    record.add(make_effect("aaaa1111", link=(["static"], ["shared"])))
    record.add(make_effect("bbbb2222", name="fmt", version=("^9.0.0", "^10.0.0")))

    narrowed = record.narrow(["bbbb2222", "cccc3333"])

    assert set(narrowed.effects) == {"bbbb2222"}
    assert set(record.effects) == {"aaaa1111", "bbbb2222"}


def test_a_record_round_trips_through_disk(tmp_path):
    path = str(tmp_path / "golem" / "resolution" / "overrides.json")
    record = OverridesRecord()
    record.add(make_effect("aaaa1111", link=(["static"], ["shared"])))

    record.write(path)

    assert OverridesRecord.read(path) == record


def test_two_records_of_one_effect_are_written_byte_identically(tmp_path):
    # Canonical, so a diff of two records of what's asked shows what really differs.
    first = OverridesRecord()
    first.add(make_effect("aaaa1111", link=(["static"], ["shared"])))
    first.add(make_effect("bbbb2222", name="fmt", version=("^9.0.0", "^10.0.0")))
    second = OverridesRecord()
    second.add(make_effect("bbbb2222", name="fmt", version=("^9.0.0", "^10.0.0")))
    second.add(make_effect("aaaa1111", link=(["static"], ["shared"])))

    first.write(str(tmp_path / "first.json"))
    second.write(str(tmp_path / "second.json"))

    assert (tmp_path / "first.json").read_bytes() == (
        tmp_path / "second.json"
    ).read_bytes()


def test_a_record_of_nothing_is_no_file(tmp_path):
    # An absent record and one holding no effect say the same thing, and a file
    # an earlier run left would say something else.
    path = tmp_path / "overrides.json"
    record = OverridesRecord()
    record.add(make_effect("aaaa1111", link=(["static"], ["shared"])))
    record.write(str(path))

    OverridesRecord().write(str(path))

    assert not path.exists()
    assert not OverridesRecord.read(str(path))


def test_a_record_golem_cannot_read_reads_as_nothing(tmp_path):
    path = tmp_path / "overrides.json"
    path.write_text("{", encoding="utf-8")

    assert not OverridesRecord.read(str(path))

    path.write_text('{"version": 99, "overridden": []}', encoding="utf-8")

    assert not OverridesRecord.read(str(path))
