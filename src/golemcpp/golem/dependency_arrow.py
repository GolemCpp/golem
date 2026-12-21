"""
An arrow in a lock, from a consumer, referring to the dependency it asked for.

Two consumers asking different targets of one dependency still implies one single lock
entry for this dependency. `imports` and `targets` stay on the consumer side (in the
arrow), therefore knowing all of what is asked from a dependency requires a union of
what all the consumers asked.
"""

from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem import lock_built_digest

# Excluded fields from the 'built' digest, which is meant to uniquely identify a build:
# - `imports` and `targets` name what is asked of a dependency. It is out of 'built'
#   because a build directory accumlates the targets, no build directory per target.
NOT_IN_BUILT = ("imports", "targets")


@dataclass(frozen=True)
class DependencyArrow:
    # The entry this arrow points at.
    id: str = ""
    # The exports the consumer links against, empty when it takes the defaults.
    imports: tuple = field(default_factory=tuple)
    # The targets the consumer wants built, empty when it names none.
    targets: tuple = field(default_factory=tuple)

    def __post_init__(self):
        if not self.id:
            raise ValueError("An arrow in a lock needs the id of its entry")

    def to_dict(self) -> dict:
        """Record every field that is set, and none that is empty."""
        recorded = {"id": self.id}
        if self.imports:
            recorded["imports"] = list(self.imports)
        if self.targets:
            recorded["targets"] = list(self.targets)
        return lock_built_digest.declare(recorded, NOT_IN_BUILT)

    @classmethod
    def from_dict(cls, data: dict) -> "DependencyArrow":
        return cls(
            id=data.get("id", ""),
            imports=tuple(data.get("imports", ())),
            targets=tuple(data.get("targets", ())),
        )
