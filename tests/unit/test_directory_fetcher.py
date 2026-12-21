import os
import shutil

import pytest

from golemcpp.golem import helpers
from golemcpp.golem import directory_fetcher
from golemcpp.golem import tree_digest
from golemcpp.golem.directory_fetcher import DirectoryFetcher
from golemcpp.golem.directory_origin_record import DirectoryOriginRecord
from golemcpp.golem.fetch_policy import FetchPolicy
from golemcpp.golem.fetched import Fetched
from golemcpp.golem.locator import Locator
from golemcpp.golem.source import Source


@pytest.fixture
def git_calls(monkeypatch):
    """Every git invocation, so a copied source can be shown to make none."""
    calls = []
    monkeypatch.setattr(
        helpers, "run_git", lambda args, cwd=None, quiet=False: calls.append(args)
    )
    return calls


def make_fetcher(origin, destination):
    return DirectoryFetcher(
        str(destination), Source.for_directory(origin.resolve().as_uri()), FetchPolicy()
    )


def test_populate_copies_the_directory_and_records_its_origin(tmp_path, git_calls):
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("copied\n", encoding="utf-8")
    destination = tmp_path / "cache" / "mylib"

    result = make_fetcher(origin, destination).populate()

    assert (destination / "marker.txt").read_text(encoding="utf-8") == "copied\n"
    record = DirectoryOriginRecord.read(str(destination))
    assert str(record.locator) == origin.resolve().as_uri()
    assert record.origin_stats == tree_digest.digest_stats(str(origin))
    assert record.origin_content == tree_digest.digest_content(str(origin))
    assert record.copied_at
    # A copied source has no remote to talk to and no commit to name, so what it
    # held is what names it.
    assert git_calls == []
    assert result == Fetched(content=record.origin_content)


def test_refresh_recopies_the_directory_when_its_content_moved(tmp_path, git_calls):
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("fresh\n", encoding="utf-8")
    destination = tmp_path / "cache" / "mylib"
    destination.mkdir(parents=True)
    (destination / "marker.txt").write_text("stale\n", encoding="utf-8")

    result = make_fetcher(origin, destination).refresh()

    assert (destination / "marker.txt").read_text(encoding="utf-8") == "fresh\n"
    assert result.content == tree_digest.digest_content(str(origin))
    assert git_calls == []


def test_refresh_copies_nothing_when_the_origin_is_untouched(tmp_path, capsys):
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("copied\n", encoding="utf-8")
    destination = tmp_path / "cache" / "mylib"
    fetcher = make_fetcher(origin, destination)
    first = fetcher.populate()
    recorded = DirectoryOriginRecord.read(str(destination))
    capsys.readouterr()

    again = fetcher.refresh()

    assert again == first
    # Nothing read, nothing written: the record is the one the copy left.
    assert DirectoryOriginRecord.read(str(destination)) == recorded
    assert "Copying directory" not in capsys.readouterr().out


def test_refresh_copies_nothing_when_only_the_timestamps_moved(tmp_path, capsys):
    # What a checkout does to a tree: every mtime moves and no byte does.
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("copied\n", encoding="utf-8")
    destination = tmp_path / "cache" / "mylib"
    fetcher = make_fetcher(origin, destination)
    first = fetcher.populate()
    os.utime(origin / "marker.txt", (1, 1))
    capsys.readouterr()

    again = fetcher.refresh()

    assert again == first
    assert "Copying directory" not in capsys.readouterr().out
    # The record is brought up to date, so the next refresh stops at the stats.
    assert DirectoryOriginRecord.read(str(destination)).origin_stats == (
        tree_digest.digest_stats(str(origin))
    )


def test_refresh_restores_a_copy_something_wrote_into(tmp_path):
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("copied\n", encoding="utf-8")
    destination = tmp_path / "cache" / "mylib"
    fetcher = make_fetcher(origin, destination)
    fetcher.populate()
    (destination / "left-by-a-build.txt").write_text("stale\n", encoding="utf-8")

    fetcher.refresh()

    assert not (destination / "left-by-a-build.txt").exists()
    assert not directory_fetcher.was_dirtied(str(destination))


def test_a_copy_nothing_wrote_into_is_not_dirtied(tmp_path):
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("copied\n", encoding="utf-8")
    destination = tmp_path / "cache" / "mylib"
    make_fetcher(origin, destination).populate()

    assert not directory_fetcher.was_dirtied(str(destination))

    (destination / "marker.txt").write_text(
        "written by something else\n", encoding="utf-8"
    )

    assert directory_fetcher.was_dirtied(str(destination))


def test_a_tree_nobody_copied_is_not_dirtied(tmp_path):
    tree = tmp_path / "mylib"
    tree.mkdir()
    (tree / "marker.txt").write_text("original\n", encoding="utf-8")

    assert not directory_fetcher.was_dirtied(str(tree))


def test_refresh_keeps_the_copy_when_the_origin_is_gone(tmp_path, git_calls, capsys):
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("copied\n", encoding="utf-8")
    destination = tmp_path / "cache" / "mylib"
    fetcher = make_fetcher(origin, destination)
    first = fetcher.populate()
    shutil.rmtree(origin)
    capsys.readouterr()

    again = fetcher.refresh()

    assert again == first
    assert (destination / "marker.txt").exists()
    assert "is gone" in capsys.readouterr().out


def test_a_recopy_records_the_source_again(tmp_path, git_calls):
    # The record travels with the tree, therefore a copy of a copy arrives
    # holding the one it inherited.
    origin = tmp_path / "sources" / "formatter"
    origin.mkdir(parents=True)
    DirectoryOriginRecord(Locator((tmp_path / "elsewhere").resolve().as_uri())).write(
        str(origin)
    )
    destination = tmp_path / "cache" / "formatter"

    make_fetcher(origin, destination).populate()

    record = DirectoryOriginRecord.read(str(destination))
    assert str(record.locator) == origin.resolve().as_uri()


def test_what_the_source_no_longer_holds_does_not_survive_a_recopy(tmp_path, git_calls):
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "kept.txt").write_text("kept\n", encoding="utf-8")
    destination = tmp_path / "cache" / "mylib"
    destination.mkdir(parents=True)
    (destination / "gone.txt").write_text("removed upstream\n", encoding="utf-8")

    make_fetcher(origin, destination).refresh()

    assert (destination / "kept.txt").exists()
    assert not (destination / "gone.txt").exists()
