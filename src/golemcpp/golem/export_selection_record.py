"""
The selections of all what the consumers want of a build, as a file.

A build is invoked once per lock entry, and several consumers may select different
exports of that one entry. It's up to the build to resolve what to produce out of
all the selections wanted from it.
"""

import json
import os
from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem.export_selection import ExportSelection

# Where a parent keeps the selections, under its own golem directory.
SELECTIONS_DIRNAME = "selections"


@dataclass
class ExportSelectionRecord:
    """Every export selection wanted from a build."""

    selections: tuple = field(default_factory=tuple)

    @classmethod
    def from_arrows(cls, arrows) -> "ExportSelectionRecord":
        """Read the selection off every arrow."""
        return cls(selections=tuple(arrow.selection for arrow in arrows))

    def merge(self, other: "ExportSelectionRecord") -> "ExportSelectionRecord":
        """Add another record's selections to this one's, each kept once."""
        merged = list(self.selections)
        for selection in other.selections:
            if selection not in merged:
                merged.append(selection)

        return ExportSelectionRecord(selections=tuple(merged))

    def list_imports(self) -> list:
        """List every export selected whole, in the order it was selected."""
        return list(
            dict.fromkeys(
                name for selection in self.selections for name in selection.imports
            )
        )

    def list_targets(self) -> list:
        """List every target selected, in the order it was selected."""
        return list(
            dict.fromkeys(
                name for selection in self.selections for name in selection.targets
            )
        )

    def covers(self, other: "ExportSelectionRecord") -> bool:
        """Whether this record holds what the other contains, the defaults too."""
        if other.holds_an_empty_one() and not self.holds_an_empty_one():
            return False

        return set(other.list_imports()) <= set(self.list_imports()) and set(
            other.list_targets()
        ) <= set(self.list_targets())

    def holds_an_empty_one(self) -> bool:
        """Whether one of the selections is empty."""
        return any(selection.is_empty for selection in self.selections)

    def write(self, path: str) -> None:
        """Write the record, replacing what may exist."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fileout:
            json.dump(
                {"selections": [held.to_dict() for held in self.selections]},
                fileout,
                indent=2,
            )
            fileout.write("\n")

    @classmethod
    def read(cls, path: str) -> "ExportSelectionRecord":
        """Read the record at path. A path naming no file reads as an empty one."""
        if not path or not os.path.isfile(path):
            return cls()

        with open(path, "r", encoding="utf-8") as filein:
            recorded = json.load(filein)

        return cls(
            selections=tuple(
                ExportSelection.from_dict(data)
                for data in recorded.get("selections", ())
            )
        )
