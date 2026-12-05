"""
Where a copied tree came from, recorded inside the copy.

A directory copy has no remote to ask, therefore the only thing that can say where it
came from is a file the copy carries.
"""

import os
from dataclasses import dataclass

from golemcpp.golem.locator import Locator

# Sits at the top of a copy. A copy of a copy carries the record it inherited,
# until the copy that made it writes over it.
ORIGIN_FILENAME = ".golem-origin"


@dataclass(frozen=True)
class DirectoryOriginRecord:
    """A record containing where the copied tree came from."""

    locator: Locator

    @classmethod
    def read(cls, directory):
        """Read record, None when there is no record found."""
        path = os.path.join(directory, ORIGIN_FILENAME)
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as filein:
            recorded = filein.readline().strip()
        if not recorded:
            return None
        return cls(locator=Locator(recorded))

    def write(self, directory) -> None:
        """Write the record, over anything a copied copy carried."""
        path = os.path.join(directory, ORIGIN_FILENAME)
        with open(path, "w", encoding="utf-8") as fileout:
            fileout.write(str(self.locator))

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
