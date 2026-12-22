"""
What one consumer selected out of a dependency's exports.

`imports` names exports whole and `targets` names what an export publishes. When
none of them are selected, it defaults to the dependency's default exports.
"""

from dataclasses import dataclass
from dataclasses import field

# Excluded fields from the 'built' digest, which is meant to uniquely identify a build:
# - `imports` and `targets` name what is asked of a dependency. It is out of 'built'
#   because a build directory accumlates the targets, no build directory per target.
NOT_IN_BUILT = ("imports", "targets")


@dataclass(frozen=True)
class ExportSelection:
    """What one consumer selected, empty when it selected nothing."""

    imports: tuple = field(default_factory=tuple)
    targets: tuple = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        """Whether it selects nothing."""
        return not self.imports and not self.targets

    def to_dict(self) -> dict:
        """Record every field that is set, and none that is empty."""
        recorded = {}
        if self.imports:
            recorded["imports"] = list(self.imports)
        if self.targets:
            recorded["targets"] = list(self.targets)
        return recorded

    @classmethod
    def from_dict(cls, data: dict) -> "ExportSelection":
        return cls(
            imports=tuple(data.get("imports", ())),
            targets=tuple(data.get("targets", ())),
        )
