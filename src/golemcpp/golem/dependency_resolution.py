"""
What Golem worked out about a dependency, beside what the golemfile declared.

A declaration says as much as its author knew. E.g. a locator, or an identity.

Everything past that needs something the golemfile does not contain. E.g. the project
directory, a cookbook, a remote. All of it lands here, so a build reads one place and
never consults a declaration.

Filled in two passes. Reading the location settles the locator and the kind. Resolving
settles the rest.
"""

from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace

from golemcpp.golem import lock_built_digest
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId

# Excluded fields from the 'built' digest, which is meant to uniquely identify a build:
# - 'cookbook' and 'revision' are informative, but 'digest' holds something better,
#   all the recipe's content. It's more specific and works with cookbooks without Git.
NOT_IN_BUILT = ("cookbook", "revision")


@dataclass(frozen=True)
class RecipeLink:
    """
    One recipe a dependency was served by, and the cookbook holding it.

    It is a record of a DeclaredRecipe, but for what DependencyResolution needs.
    """

    name: str = ""
    # The cookbook's cache key.
    cookbook: str = ""
    digest: str = ""
    # Note that a directory cookbook has no revision.
    revision: str = ""

    @classmethod
    def from_declaration(cls, declaration) -> "RecipeLink":
        """Record one link of a resolved chain."""
        return cls(
            name=str(declaration.rung),
            cookbook=declaration.cookbook.cache_key,
            digest=declaration.make_content_digest(),
            revision=declaration.cookbook_revision,
        )

    def to_dict(self) -> dict:
        recorded = {
            "name": self.name,
            "cookbook": self.cookbook,
            "digest": self.digest,
        }
        if self.revision:
            recorded["revision"] = self.revision
        return lock_built_digest.declare(recorded, NOT_IN_BUILT)

    @classmethod
    def from_dict(cls, data) -> "RecipeLink":
        return cls(
            name=data.get("name", ""),
            cookbook=data.get("cookbook", ""),
            digest=data.get("digest", ""),
            revision=data.get("revision", ""),
        )


@dataclass(frozen=True)
class DependencyResolution:
    """Where a dependency comes from, and what it turned out to be."""

    # Where Golem fetches it from, and what it does with what it finds.
    locator: str = ""
    kind: str = ""
    # What names it in a cache, composed from the locator.
    identity: SourceId = None
    # Which version the request landed on. A copied directory has none.
    version: ResolvedVersion = field(default_factory=ResolvedVersion)
    # Which recipes served it, most derived first. Empty where a recipe served
    # none of it, and where nothing fetched it to find out.
    recipe: tuple = ()
    # Digest of the source's content, when there is no revision.
    content: str = ""

    def settle_content(self, content: str) -> "DependencyResolution":
        """Modify a copy of this resolution with the digest of the source's content."""
        return replace(self, content=content)

    def __bool__(self) -> bool:
        """
        Has Golem worked anything out yet?

        True as soon as the location has been read, which is before anything is
        resolved. A caller asking whether a version was found asks `version`.
        """
        return bool(
            self.locator
            or self.kind
            or self.identity
            or self.version
            or self.recipe
            or self.content
        )

    def describe(self) -> str:
        """Describe a resolution in one line (source and revision)"""
        parts = [str(self.identity)] if self.identity else []
        if self.version.revision:
            parts.append(self.version.revision)
        return " ".join(parts) or "nothing"

    def settle_locator(self, locator: str, kind: str) -> "DependencyResolution":
        """
        Modify a copy of this resolution with where the source is, and what it is.
        """
        return replace(
            self,
            locator=locator,
            kind=kind,
            identity=SourceId.from_locator(locator),
        )

    def settle_version(self, version: ResolvedVersion) -> "DependencyResolution":
        """
        Modify a copy of this resolution with the version the request landed on.
        """
        return replace(self, version=version)

    def adopt(self, resolution) -> "DependencyResolution":
        """
        Modify a copy of this resolution with the version and recipe from the
        given resolution.
        """
        adopted = replace(self, version=resolution.version)
        if not resolution.recipe:
            return adopted
        return replace(adopted, recipe=tuple(resolution.recipe))

    def settle_recipe(self, recipe) -> "DependencyResolution":
        """
        This resolution with the recipes that served the dependency.
        """
        return replace(
            self,
            recipe=tuple(
                RecipeLink.from_declaration(declaration) for declaration in recipe.chain
            ),
        )

    def to_dict(self) -> dict:
        recorded = {}

        for name in ("locator", "kind"):
            if getattr(self, name):
                recorded[name] = getattr(self, name)

        if self.identity:
            recorded["identity"] = str(self.identity)

        if self.version:
            recorded["version"] = self.version.to_dict()

        if self.recipe:
            recorded["recipe"] = [link.to_dict() for link in self.recipe]

        if self.content:
            recorded["content"] = self.content

        return recorded

    @classmethod
    def from_dict(cls, data) -> "DependencyResolution":
        """What a recorded resolution means. Nothing recorded is nothing known."""
        if not data:
            return cls()

        identity = data.get("identity")

        return cls(
            locator=data.get("locator", ""),
            kind=data.get("kind", ""),
            identity=SourceId.parse(identity) if identity else None,
            version=ResolvedVersion.from_dict(data.get("version")),
            recipe=tuple(RecipeLink.from_dict(link) for link in data.get("recipe", ())),
            content=data.get("content", ""),
        )
