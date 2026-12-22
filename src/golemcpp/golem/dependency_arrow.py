"""
An arrow in a lock, from a consumer, referring to the dependency it asked for.

Two consumers asking different targets of one dependency still implies one single lock
entry for this dependency. An arrow is the id of that entry and the `ExportSelection`
of one consumer, therefore knowing all of what is asked from a dependency requires
adding together what all the consumers selected.
"""

from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem import export_selection
from golemcpp.golem import lock_built_digest
from golemcpp.golem.export_selection import ExportSelection

# Excluded fields from the 'built' digest, which is meant to uniquely identify a build:
# - see `export_selection`
NOT_IN_BUILT = export_selection.NOT_IN_BUILT


@dataclass(frozen=True)
class DependencyArrow:
    # The entry this arrow points at.
    id: str = ""
    # What the consumer selected out of the entry.
    selection: ExportSelection = field(default_factory=ExportSelection)

    def __post_init__(self):
        if not self.id:
            raise ValueError("An arrow in a lock needs the id of its entry")

    def to_dict(self) -> dict:
        """Record every field that is set, and none that is empty."""
        recorded = {"id": self.id}
        recorded.update(self.selection.to_dict())
        return lock_built_digest.declare(recorded, NOT_IN_BUILT)

    @classmethod
    def from_dict(cls, data: dict) -> "DependencyArrow":
        return cls(
            id=data.get("id", ""),
            selection=ExportSelection.from_dict(data),
        )
