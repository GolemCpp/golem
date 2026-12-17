"""
What one cookbook declares for one recipe name.

A recipe is a directory, therefore what an author declares is everything in it:
the manifest saying where the source is, and the project file saying how to
build it. A Recipe is resolved from these, one per cookbook it was found in.

A **base** is a `DeclaredRecipe` that declares no override, it is self-sufficient.
A **delta** is a `DeclaredRecipe` that declares it overrides another recipe.
"""

import hashlib
import os
from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem import locator as locator_module
from golemcpp.golem import project_file
from golemcpp.golem import recipe_manifest
from golemcpp.golem import safe_part
from golemcpp.golem.recipe_manifest import RecipeManifest

# Pieces that must be ignored when generating the digest of the recipe's content.
# TODO: Make use of .gitignore, to make this a more general mechanism to ignore
# undesired files and directories.
NOT_IN_CONTENT_DIGEST = ("__pycache__",)


@dataclass(frozen=True)
class DeclaredRecipe:
    """One recipe directory, read."""

    # Where the directory is, which cookbook holds it, and the rung it answers
    # at. The rung is a SourceId.
    directory: str = ""
    cookbook: object = None
    rung: object = None
    manifest: RecipeManifest = field(default_factory=RecipeManifest)

    @classmethod
    def read(cls, cookbook, rung):
        """
        Read what a cookbook declares at a rung, or None where it declares
        nothing.

        Answering None is what lets the probe carry on to the next rung, so a
        cookbook holding no such directory costs one stat.
        """
        directory = cls.directory_of(cookbook, rung)

        if not os.path.exists(directory):
            return None

        return cls(
            directory=directory,
            cookbook=cookbook,
            rung=rung,
            manifest=RecipeManifest.read(
                recipe_manifest.recipe_manifest_path(directory),
                origin=cls.describe(cookbook, rung),
            ),
        )

    @staticmethod
    def directory_of(cookbook, rung):
        """Name where a rung would sit in a cookbook."""
        # Recipes sit in the cookbook's content, never at the resource root.
        return os.path.join(cookbook.source_path, str(rung))

    @staticmethod
    def describe(cookbook, rung):
        """Name a recipe the way a message about it does."""
        return "recipe '{}' in cookbook '{}'".format(rung, cookbook.cache_key)

    def __str__(self):
        return self.describe(self.cookbook, self.rung)

    def make_content_digest(self) -> str:
        """
        Make the digest of everything this recipe's directory holds.

        A build in cache that depends on a recipe is uniquely identified by deriving
        its name from the recipe's content.
        """
        return digest_directory(self.directory)

    @property
    def cookbook_revision(self) -> str:
        """
        Which revision of the cookbook was read, empty where it is a directory.
        """
        return self.cookbook.resource.source.resolved.revision

    @property
    def locator(self) -> str:
        """Where this declaration says the source is, empty when it says nothing."""

        return self.anchored(self.manifest.locator)

    @property
    def mirrors(self) -> tuple:
        """The other remotes this declaration says the source is reachable at."""

        return tuple(
            self.anchored(mirror) for mirror in self.manifest.mirrors if mirror
        )

    @property
    def locators(self) -> tuple:
        """
        Every locator this declaration names, the default remote first.

        A declaration may name mirrors and no locator, therefore this can hold
        mirrors alone.
        """

        return tuple(locator for locator in (self.locator,) + self.mirrors if locator)

    def anchored(self, locator: str) -> str:
        """
        A locator resolved against the recipe directory, when it is relative.
        """

        if not locator or not is_relative(locator):
            return locator

        return os.path.realpath(os.path.join(self.directory, locator))

    @property
    def project_directory(self) -> str:
        """Where this declaration's project file is, empty when it holds none."""
        if not project_file.holds_a_project(self.directory):
            return ""

        return self.directory


def digest_directory(directory: str) -> str:
    """
    Digest what a directory holds, each file by its path and by its bytes.

    Walked in sorted order and with paths spelled one way.
    """
    recorded = []

    for root, directories, filenames in os.walk(directory):
        directories[:] = sorted(
            name for name in directories if name not in NOT_IN_CONTENT_DIGEST
        )

        for filename in sorted(filenames):
            path = os.path.join(root, filename)
            with open(path, "rb") as filein:
                content = hashlib.sha256(filein.read()).hexdigest()
            relative = os.path.relpath(path, directory).replace(os.sep, "/")
            recorded.append("{} {}".format(relative, content))

    return safe_part.digest("\n".join(recorded))


def is_relative(locator: str) -> bool:
    """Is a locator a path resolved against something else?"""
    # A URL and an scp-style address are neither, and `is_bare_path` is what
    # tells a path from them, the way git does.
    return locator_module.is_bare_path(locator) and not os.path.isabs(locator)
