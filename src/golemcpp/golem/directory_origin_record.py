"""
A record in copied directories about their content and their origin directory.

Since a directory copy has no remote, a record file is written in the copy to inform
about where it came from.

To optimize how copied directories are found dirty after a build or if they are out of
date with their origin, digests are included in the record about the origin and the
copy's content.
"""

import json
import os
from dataclasses import dataclass

from golemcpp.golem.locator import Locator
from golemcpp.golem.resource_manifest import utc_now

# Sits at the top of a copy. A copy of a copy carries the record it inherited,
# until the copy that made it writes over it.
ORIGIN_FILENAME = ".golem-origin"

# Bumped whenever the record's shape changes.
ORIGIN_VERSION = 1


@dataclass(frozen=True)
class DirectoryOriginRecord:
    """
    A record found in copied directories about their content and their origin
    directory.
    """

    locator: Locator
    # Digest of what the origin directory looked like.
    # (see`tree_digest.digest_stats`)
    origin_stats: str = ""
    # Digest of the origin's content (see`tree_digest.digest_content`).
    origin_content: str = ""
    # Digest of what the copied directory looked like, once fully copied.
    # Its supposed to be the same as origin_stats, but there could be expected
    # differences when the origin and the copy are in different filesystems with
    # different mtime precision for example. This is why we record both digests.
    copy_stats: str = ""
    copied_at: str = ""
    version: int = ORIGIN_VERSION

    @classmethod
    def create(
        cls, locator, origin_stats="", origin_content="", copy_stats=""
    ) -> "DirectoryOriginRecord":
        return cls(
            locator=locator,
            origin_stats=origin_stats,
            origin_content=origin_content,
            copy_stats=copy_stats,
            copied_at=utc_now(),
        )

    @classmethod
    def read(cls, directory):
        """Read the record of a copy, None where the copy carries none."""
        path = os.path.join(directory, ORIGIN_FILENAME)
        if not os.path.isfile(path):
            return None

        try:
            with open(path, "r", encoding="utf-8") as filein:
                recorded = json.load(filein)
        except (ValueError, OSError):
            return None

        if not isinstance(recorded, dict) or not recorded.get("locator"):
            return None

        if recorded.get("version") != ORIGIN_VERSION:
            return None

        return cls(
            version=recorded["version"],
            locator=Locator(recorded["locator"]),
            origin_stats=recorded.get("origin_stats", ""),
            origin_content=recorded.get("origin_content", ""),
            copy_stats=recorded.get("copy_stats", ""),
            copied_at=recorded.get("copied_at", ""),
        )

    def write(self, directory) -> None:
        """Write the record, over anything a copied copy carried."""
        path = os.path.join(directory, ORIGIN_FILENAME)
        with open(path, "w", encoding="utf-8") as fileout:
            json.dump(
                {
                    "version": self.version,
                    "locator": str(self.locator),
                    "origin_stats": self.origin_stats,
                    "origin_content": self.origin_content,
                    "copy_stats": self.copy_stats,
                    "copied_at": self.copied_at,
                },
                fileout,
                indent=2,
            )
            fileout.write("\n")

    @property
    def local_path(self):
        """The directory origin this record contains, None when not local."""
        return self.locator.get_local_path()


def get_original_directory(path) -> str:
    """
    Get the directory a tree came from, itself when it records no origin.

    Only a copy is displaced, and a copy records where it came from, therefore a
    tree recording nothing is an original directory.
    """
    record = DirectoryOriginRecord.read(path)
    if record is None:
        return path
    return record.local_path or path
