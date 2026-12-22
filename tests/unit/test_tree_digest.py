import os

from golemcpp.golem import tree_digest
from golemcpp.golem.directory_origin_record import ORIGIN_FILENAME


def make_tree(root, marker="one\n"):
    root.mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "main.cpp").write_text(marker, encoding="utf-8")
    (root / "README.md").write_text("read me\n", encoding="utf-8")
    return root


def test_two_trees_holding_the_same_files_digest_the_same(tmp_path):
    here = make_tree(tmp_path / "here")
    there = make_tree(tmp_path / "there")

    assert tree_digest.digest_content(str(here)) == tree_digest.digest_content(
        str(there)
    )


def test_a_changed_byte_changes_the_content_digest(tmp_path):
    tree = make_tree(tmp_path / "tree")
    before = tree_digest.digest_content(str(tree))

    (tree / "src" / "main.cpp").write_text("two\n", encoding="utf-8")

    assert tree_digest.digest_content(str(tree)) != before


def test_a_moved_timestamp_leaves_the_content_digest_alone(tmp_path):
    tree = make_tree(tmp_path / "tree")
    before = tree_digest.digest_content(str(tree))

    os.utime(tree / "src" / "main.cpp", (1, 1))

    assert tree_digest.digest_content(str(tree)) == before


def test_a_symlink_digests_as_its_target_and_not_as_what_it_points_at(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("not copied\n", encoding="utf-8")
    tree = make_tree(tmp_path / "tree")
    os.symlink(str(outside), str(tree / "link.txt"))
    before = tree_digest.digest_content(str(tree))

    outside.write_text("changed outside the tree\n", encoding="utf-8")

    assert tree_digest.digest_content(str(tree)) == before


def test_golem_s_own_files_are_not_content(tmp_path):
    tree = make_tree(tmp_path / "tree")
    before = tree_digest.digest_content(str(tree))

    (tree / ORIGIN_FILENAME).write_text("{}\n", encoding="utf-8")
    (tree / "src" / "__pycache__").mkdir()
    (tree / "src" / "__pycache__" / "x.pyc").write_bytes(b"\x00")

    assert tree_digest.digest_content(str(tree)) == before


def test_a_moved_timestamp_changes_the_stats_digest(tmp_path):
    tree = make_tree(tmp_path / "tree")
    before = tree_digest.digest_stats(str(tree))

    # Backwards, which is what restoring an archive does.
    os.utime(tree / "src" / "main.cpp", (1, 1))

    assert tree_digest.digest_stats(str(tree)) != before


def test_a_deleted_file_changes_the_stats_digest(tmp_path):
    tree = make_tree(tmp_path / "tree")
    before = tree_digest.digest_stats(str(tree))

    os.remove(tree / "README.md")

    assert tree_digest.digest_stats(str(tree)) != before


def test_a_deleted_empty_directory_changes_both_digests(tmp_path):
    tree = make_tree(tmp_path / "tree")
    (tree / "empty").mkdir()
    stats = tree_digest.digest_stats(str(tree))
    content = tree_digest.digest_content(str(tree))

    os.rmdir(tree / "empty")

    assert tree_digest.digest_stats(str(tree)) != stats
    assert tree_digest.digest_content(str(tree)) != content


def test_a_tree_nothing_touched_digests_the_same_twice(tmp_path):
    tree = make_tree(tmp_path / "tree")

    assert tree_digest.digest_stats(str(tree)) == tree_digest.digest_stats(str(tree))
