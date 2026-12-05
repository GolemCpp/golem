import json
from dataclasses import replace

import pytest

from golemcpp.golem import lockfile
from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.lockfile import Lock
from golemcpp.golem.lockfile import LockEntry
from golemcpp.golem.lockfile import Lockfile
from golemcpp.golem.requested_build import RequestedBuild
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId


def make_entry(name, version="^1.0.0", revision=None, dependencies=(), **request):
    return LockEntry(
        request=RequestedBuild(
            location="git+https://github.com/example/{}.git#{}".format(name, version),
            link="shared",
            **request,
        ),
        resolved=BuildResolution(
            identity=SourceId.parse("@{}@example@github.com".format(name)),
            version=ResolvedVersion(
                reference="v" + version.lstrip("^~"), revision=revision or name * 4
            ),
        ),
        dependencies=tuple(dependencies),
    )


def make_values(**changed):
    """What a build values the condition fields at."""
    values = {
        "link": "shared",
        "runtime_link": "shared",
        "runtime_variant": "release",
        "variant": "release",
        "osystem": "linux",
        "arch": "x86_64",
        "compiler": "gcc-15.2.0",
        "distribution": "",
        "release": "",
    }
    values.update(changed)
    return values


def make_chain():
    # A -> B -> C -> D, with D asked twice below C under two configurations.
    d_plain = make_entry("d", "^3.0.0")
    d_flagged = make_entry(
        "d", "^3.0.0", configuration={"cxxflags": ["-fno-exceptions"]}
    )
    c = make_entry("c", "~2.1", dependencies=(d_plain.id, d_flagged.id))
    b = make_entry("b", "^1.0.0", dependencies=(c.id,))
    lock = Lock(
        resolved_for={"osystem": "linux", "compiler": "gcc-15.2.0"},
        dependencies=(b.id,),
    )
    for entry in (b, c, d_plain, d_flagged):
        lock.add(entry)
    return lock, b, c, d_plain, d_flagged


def test_an_entry_writes_its_id_beside_its_request_and_reads_it_back():
    entry = make_entry("b", dependencies=("7f03b2d1",))

    recorded = entry.to_dict()

    assert recorded["id"] == entry.request.id
    assert recorded["dependencies"] == ["7f03b2d1"]
    assert "built" not in recorded
    assert "conditioned_on" not in recorded["resolved"]
    assert LockEntry.from_dict(recorded) == entry

    recorded["resolved"]["conditioned_on"] = ["osystem"]
    read_back = LockEntry.from_dict(dict(recorded, built="9e71b04a"))
    assert read_back.resolved.conditioned_on == ("osystem",)
    assert read_back.built == "9e71b04a"


def test_an_entry_whose_id_does_not_digest_its_request_is_refused():
    recorded = make_entry("b").to_dict()
    recorded["id"] = "00000000"

    with pytest.raises(ValueError, match="another golem, or edited"):
        LockEntry.from_dict(recorded)


def test_two_asks_of_one_source_are_two_entries():
    lock, _, c, d_plain, d_flagged = make_chain()

    assert d_plain.id != d_flagged.id
    assert d_plain.request.resolution_key == d_flagged.request.resolution_key
    assert set(lock.reachable(c.dependencies)) == {d_plain.id, d_flagged.id}


def test_a_lock_matches_a_context_on_the_fields_it_names_alone():
    lock, *_ = make_chain()

    assert lock.matches(
        {"osystem": "linux", "compiler": "gcc-15.2.0", "arch": "x86_64"}
    )
    assert lock.matches(
        {"osystem": "linux", "compiler": "gcc-15.2.0", "release": "trixie"}
    )
    assert not lock.matches({"osystem": "linux", "compiler": "gcc-15.2.1"})
    assert not lock.matches({"osystem": "linux"})
    assert lock.disagreements({"osystem": "linux", "compiler": "gcc-15.2.1"}) == [
        ("compiler", "gcc-15.2.0", "gcc-15.2.1")
    ]


def test_a_subtree_lock_is_an_entry_with_its_arrows_followed():
    lock, b, c, d_plain, d_flagged = make_chain()

    below_b = lock.subtree(b.id, make_values())

    assert below_b.dependencies == (c.id,)
    assert set(below_b.entries) == {c.id, d_plain.id, d_flagged.id}
    assert b.id not in below_b.entries
    assert lock.subtree(d_plain.id, make_values()).entries == {}


def conditioned_on(entry, *names):
    """The same entry, conditioned on the given fields."""
    return replace(entry, resolved=replace(entry.resolved, conditioned_on=names))


def test_a_subtree_lock_answers_for_what_its_entry_was_asked():
    # The build is asked static and the entry asked shared, therefore the lock
    # written under that dependency answers for shared, and for no field its own
    # conditions never named.
    lock, b, *_ = make_chain()
    lock.add(conditioned_on(b, "osystem", "link"))

    below_b = lock.subtree(b.id, make_values(link="static"))

    assert below_b.resolved_for == {"osystem": "linux", "link": "shared"}


def test_a_lock_answers_for_what_it_and_its_dependencies_are_conditioned_on():
    lock, b, *_ = make_chain()
    lock.add(conditioned_on(b, "link", "variant"))

    lock.settle_resolved_for(make_values(), ["osystem", "link"])

    assert lock.resolved_for == {
        "link": "shared",
        "osystem": "linux",
        "variant": "release",
    }


def test_an_entry_is_built_under_the_digest_of_what_it_was_asked():
    lock, b, *_ = make_chain()

    lock.settle_built(b.id, {"configuration": {}, "options": {}})
    named = lock.entries[b.id].built
    lock.settle_built(b.id, {"options": {}, "configuration": {}})

    # Canonical, so the same record written in another order names one build.
    assert lock.entries[b.id].built == named
    lock.settle_built(b.id, {"configuration": {"cxxflags": ["-O3"]}, "options": {}})
    assert lock.entries[b.id].built != named


def test_a_child_lock_merges_into_its_parent():
    parent = Lock(resolved_for={"osystem": "linux"}, dependencies=())
    b = make_entry("b")
    parent.add(b)
    child = Lock(resolved_for={"compiler": "gcc-15.2.0"})
    c = make_entry("c")
    child.add(c)
    child.add(b)  # a sibling resolved earlier, adopted: one entry, not two

    parent.merge(child)

    assert set(parent.entries) == {b.id, c.id}
    # What the child's conditions tested travels on its entry, not by merging
    # locks: the parent names its own fields.
    assert parent.resolved_for == {"osystem": "linux"}


def test_a_source_resolved_twice_is_a_conflict():
    parent = Lock()
    parent.add(make_entry("d", revision="aaaa"))
    child = Lock()
    child.add(make_entry("d", revision="bbbb", configuration={"defines": ["X"]}))

    with pytest.raises(ValueError, match="resolved twice"):
        parent.merge(child)


def test_a_lockfile_round_trips_through_disk(tmp_path):
    lock, *_ = make_chain()
    path = tmp_path / "golem" / "asked" / lockfile.LOCK_FILENAME
    written = Lockfile(locks=[lock])

    written.write(str(path))
    read = Lockfile.read(str(path))

    assert read.version == lockfile.LOCK_VERSION
    assert [held.to_dict() for held in read.locks] == [lock.to_dict()]
    assert not (path.parent / (lockfile.LOCK_FILENAME + ".tmp")).exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data) == ["version", "locks"]


def test_a_lockfile_of_another_version_is_refused(tmp_path):
    path = tmp_path / lockfile.LOCK_FILENAME
    path.write_text(json.dumps({"version": 0, "locks": []}), encoding="utf-8")

    with pytest.raises(ValueError, match="update golem"):
        Lockfile.read(str(path))


def test_a_lock_replaces_the_one_of_its_own_context_and_joins_the_others():
    held = Lockfile()
    linux = Lock(resolved_for={"osystem": "linux"})
    windows = Lock(resolved_for={"osystem": "windows"})
    held.record(linux, {"osystem": "linux", "arch": "x86_64"})
    held.record(windows, {"osystem": "windows", "arch": "x86_64"})
    again = Lock(resolved_for={"osystem": "linux"}, dependencies=("e41c8a0f",))

    held.record(again, {"osystem": "linux", "arch": "x86_64"})

    assert held.locks == [windows, again]
    assert held.lock_for({"osystem": "windows", "arch": "x86_64"}) is windows
    assert held.lock_for({"osystem": "macos"}) is None


def test_a_lock_matching_a_context_goes_however_few_fields_it_names():
    held = Lockfile()
    anything = Lock(resolved_for={})
    held.record(anything, {"osystem": "linux"})
    named = Lock(resolved_for={"osystem": "linux"})

    held.record(named, {"osystem": "linux"})

    # The lock resolved before a `when(osystem=...)` existed matched this
    # context too, therefore it claimed an answer this resolve has replaced.
    assert held.locks == [named]


def test_a_lock_resolved_for_another_context_stays():
    held = Lockfile()
    windows = Lock(resolved_for={"osystem": "windows"})
    held.record(windows, {"osystem": "windows"})

    held.forget({"osystem": "linux"})

    assert held.locks == [windows]
