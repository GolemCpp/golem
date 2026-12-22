import json
import os

from golemcpp.golem import lockfile
from golemcpp.golem import resolution_store
from golemcpp.golem.lockfile import Lock
from golemcpp.golem.overrides_record import OverrideEffect
from golemcpp.golem.overrides_record import OverridesRecord
from golemcpp.golem.resolution_store import ResolutionStore


def make_store(tmp_path):
    return ResolutionStore(str(tmp_path / "build" / "golem"))


def test_the_lock_path_of_a_default_store_is_the_one_a_build_holds():
    # A reader given a build directory alone finds the lock at this path, which is
    # why `BuildManifest` records it rather than copying the file.
    assert ResolutionStore().lock_path == os.path.join(
        "golem", resolution_store.DIRECTORY_NAME, lockfile.LOCK_FILENAME
    )


def test_every_path_of_a_store_sits_in_its_resolution_directory(tmp_path):
    store = make_store(tmp_path)
    directory = str(tmp_path / "build" / "golem" / "resolution")

    assert store.directory == directory
    assert store.lock_path == os.path.join(directory, "golemfile.lock")
    assert store.pending_lock_path == os.path.join(directory, "golemfile.lock.pending")
    assert store.overrides_record_path == os.path.join(directory, "overrides.json")


def test_a_resolution_is_written_as_a_lock_and_an_overrides_record(tmp_path):
    store = make_store(tmp_path)
    overrides = OverridesRecord()
    overrides.add(OverrideEffect(id="7f03b2d1", identity="@d@example@example.com"))

    store.write(Lock(), overrides)

    with open(store.lock_path, encoding="utf-8") as filein:
        assert len(json.load(filein)["locks"]) == 1
    assert store.read_overrides_record() == overrides


def test_a_resolution_with_no_override_is_written_as_the_lock_alone(tmp_path):
    # A record of nothing is written as no file (see OverridesRecord.write).
    store = make_store(tmp_path)

    store.write(Lock(), OverridesRecord())

    assert os.path.isfile(store.lock_path)
    assert not os.path.exists(store.overrides_record_path)
    assert store.read_overrides_record() == OverridesRecord()
