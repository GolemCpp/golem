"""
Two digests of a directory tree, one of what it holds and one of how it looks.

`digest_stats` is fast to compute, but `digest_content` is accurate on the content.
Combined they allow to optimize change detection in a directory copy for example.
"""

import hashlib
import os

from golemcpp.golem import safe_part
from golemcpp.golem.directory_origin_record import ORIGIN_FILENAME

# Pieces that must be ignored when generating the digest of the directory's content.
# TODO: Make use of .gitignore, to make this a more general mechanism to ignore
# undesired files and directories.
NOT_IN_DIGEST = ("__pycache__", ORIGIN_FILENAME)

# Read in chunks rather than whole, since a source directory can hold gigabytes.
CHUNK_SIZE = 4 << 20


def walk(directory: str):
    """
    Walk a tree, yielding every entry once as `(relative path, full path)`.
    """
    for root, directories, filenames in os.walk(directory):
        directories[:] = sorted(
            name for name in directories if name not in NOT_IN_DIGEST
        )

        for name in directories + sorted(
            name for name in filenames if name not in NOT_IN_DIGEST
        ):
            path = os.path.join(root, name)
            yield os.path.relpath(path, directory).replace(os.sep, "/"), path


def digest_content(directory: str) -> str:
    """
    Digest what a tree holds, each file by its path and by its bytes.

    A symlink digests as the text of its target rather than as the target's content.
    """
    recorded = []

    for relative, path in walk(directory):
        if os.path.islink(path):
            recorded.append("{} -> {}".format(relative, os.readlink(path)))
        elif os.path.isdir(path):
            recorded.append("{}/".format(relative))
        else:
            with open(path, "rb") as filein:
                content = hashlib.file_digest(filein, "sha256").hexdigest()
            recorded.append("{} {}".format(relative, content))

    return safe_part.digest("\n".join(recorded))


def digest_stats(directory: str) -> str:
    """
    Digest how a tree looks, each entry by its path, its size and its timestamp.
    """
    recorded = []

    for relative, path in walk(directory):
        stats = os.lstat(path)
        recorded.append("{} {} {}".format(relative, stats.st_size, stats.st_mtime_ns))

    return safe_part.digest("\n".join(recorded))
