"""
What a requested build resolved to: which source, which revision, which recipes.

This is the resolution half of a lock entry.

The resource manager composes a cache key from `identity` and the revision. So, an
entry finds its resource through it.

`recipe` records which cookbook served it, most derived first. A lock resolved
under one cookbook set and one resolved under another differ in it.
"""

from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem.dependency_resolution import RecipeLink
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId


@dataclass(frozen=True)
class BuildResolution:
    identity: SourceId = None
    version: ResolvedVersion = field(default_factory=ResolvedVersion)
    recipe: tuple = ()
    # The context fields this resolution is conditioned on, named by the
    # conditions of the project resolved here and of its own dependencies.
    conditioned_on: tuple = ()

    def to_dict(self) -> dict:
        """Record every field that is set, and none that is empty."""
        recorded = {}
        if self.identity:
            recorded["identity"] = str(self.identity)
        if self.version:
            recorded["version"] = self.version.to_dict()
        if self.recipe:
            recorded["recipe"] = [link.to_dict() for link in self.recipe]
        if self.conditioned_on:
            recorded["conditioned_on"] = list(self.conditioned_on)
        return recorded

    @classmethod
    def from_dict(cls, data: dict) -> "BuildResolution":
        if not data:
            return cls()
        identity = data.get("identity")
        return cls(
            identity=SourceId.parse(identity) if identity else None,
            version=ResolvedVersion.from_dict(data.get("version")),
            recipe=tuple(RecipeLink.from_dict(link) for link in data.get("recipe", ())),
            conditioned_on=tuple(data.get("conditioned_on", ())),
        )

    def describe(self) -> str:
        """Describe a resolution in one line (source and revision)"""
        parts = [str(self.identity)] if self.identity else []
        if self.version.revision:
            parts.append(self.version.revision)
        return " ".join(parts) or "nothing"

    @classmethod
    def from_dependency_resolution(cls, resolution) -> "BuildResolution":
        """Project what golem worked out at runtime onto the lock's half."""
        return cls(
            identity=resolution.identity,
            version=resolution.version,
            recipe=tuple(resolution.recipe),
        )
