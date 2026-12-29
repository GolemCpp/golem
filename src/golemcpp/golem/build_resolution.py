"""
What a requested build resolved to: which source, which revision, which recipes.

This is the resolution half of a lock entry.

The resource manager composes a cache key from `identity` and the revision. So, an
entry finds its resource through it.

A source directory is located by an absolute path. Therefore, when a lock holds one,
`locator` and `identity` derive from it, and the lock belongs to the machine that wrote
it.

`recipe` records which cookbook served it, what the recipe holds, most derived first.
A lock resolved under one cookbook set and one resolved under another differ in it.
"""

from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem import lock_built_digest
from golemcpp.golem import source_location
from golemcpp.golem.dependency_resolution import DependencyResolution
from golemcpp.golem.dependency_resolution import RecipeLink
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId

# Excluded fields from the 'built' digest, which is meant to uniquely identify a build:
# - 'locator' identifies a source location, but 'identity' does it already, normalized.
NOT_IN_BUILT = ("locator",)


@dataclass(frozen=True)
class BuildResolution:
    locator: str = ""
    kind: str = ""
    identity: SourceId = None
    version: ResolvedVersion = field(default_factory=ResolvedVersion)
    recipe: tuple = ()
    # Digest of the source's content, when there is no revision. (see
    # tree_digest.digest_content). E.g. a copied directory
    content: str = ""
    # The context fields this resolution is conditioned on, named by the
    # conditions of the project resolved here and of its own dependencies.
    conditioned_on: tuple = ()

    def to_dict(self) -> dict:
        """Record every field that is set, and none that is empty."""
        recorded = {}
        if self.locator:
            recorded["locator"] = str(self.locator)
        if self.kind:
            recorded["kind"] = str(self.kind)
        if self.identity:
            recorded["identity"] = str(self.identity)
        if self.version:
            recorded["version"] = self.version.to_dict()
        if self.recipe:
            recorded["recipe"] = [link.to_dict() for link in self.recipe]
        if self.content:
            recorded["content"] = self.content
        if self.conditioned_on:
            recorded["conditioned_on"] = list(self.conditioned_on)
        return lock_built_digest.declare(recorded, NOT_IN_BUILT)

    @classmethod
    def from_dict(cls, data: dict) -> "BuildResolution":
        if not data:
            return cls()
        identity = data.get("identity")
        resolution = cls(
            locator=data.get("locator", ""),
            kind=data.get("kind", ""),
            identity=SourceId.parse(identity) if identity else None,
            version=ResolvedVersion.from_dict(data.get("version")),
            recipe=tuple(RecipeLink.from_dict(link) for link in data.get("recipe", ())),
            content=data.get("content", ""),
            conditioned_on=tuple(data.get("conditioned_on", ())),
        )
        if resolution.locator:
            resolution.require_its_own_identity()
        return resolution

    def require_its_own_identity(self) -> None:
        """
        Refuse a resolution where the locator and the identity disagree.
        """
        composed = SourceId.from_locator(self.locator)
        if composed == self.identity:
            return
        raise ValueError(
            "A resolution of {} names {}, where its locator names {}: the file "
            "was written by another golem, or edited".format(
                self.locator, self.identity, composed
            )
        )

    def has_same_source(self, other: "BuildResolution") -> bool:
        """
        Check whether both resolutions are of the same source and version.

        Useful to sort resolutions per source they address.
        """
        return (self.identity, self.version) == (other.identity, other.version)

    def describe(self) -> str:
        """Describe a resolution in one line (source and revision)"""
        parts = [str(self.identity)] if self.identity else []
        if self.version.revision:
            parts.append(self.version.revision)
        return " ".join(parts) or "nothing"

    def describe_source_location(self) -> str:
        """Describe the source location, with its revision if any."""
        if not self.version.revision:
            return self.locator
        return self.locator + source_location.VERSION_SEPARATOR + self.version.revision

    def to_dependency_resolution(self) -> "DependencyResolution":
        """
        Project the lock's resolved half back onto what golem works out at runtime.
        """
        return DependencyResolution(
            locator=self.locator,
            kind=self.kind,
            identity=self.identity,
            version=self.version,
            recipe=tuple(self.recipe),
            content=self.content,
        )

    @classmethod
    def from_dependency_resolution(cls, resolution) -> "BuildResolution":
        """Project what golem worked out at runtime onto the lock's half."""
        return cls(
            locator=resolution.locator,
            kind=resolution.kind,
            identity=resolution.identity,
            version=resolution.version,
            recipe=tuple(resolution.recipe),
            content=resolution.content,
        )
