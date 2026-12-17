import pytest

from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.dependency_resolution import DependencyResolution
from golemcpp.golem.dependency_resolution import RecipeLink
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId


def make_link():
    return RecipeLink(
        name="@d",
        cookbook="@recipes@golemcpp@github.com#main=0d6e4079",
        digest="7d1f0a3c",
        revision="3c9a1b2",
    )


def make_resolution():
    return BuildResolution(
        locator="https://github.com/example/d.git",
        kind="git",
        identity=SourceId.parse("@d@example@github.com"),
        version=ResolvedVersion(reference="v3.2.0", revision="d9f0"),
        recipe=(make_link(),),
    )


def test_a_resolution_writes_what_is_set_and_nothing_empty():
    assert make_resolution().to_dict() == {
        "locator": "https://github.com/example/d.git",
        "kind": "git",
        "identity": "@d@example@github.com",
        "version": {"reference": "v3.2.0", "revision": "d9f0"},
        "recipe": [
            {
                "name": "@d",
                "cookbook": "@recipes@golemcpp@github.com#main=0d6e4079",
                "digest": "7d1f0a3c",
                "revision": "3c9a1b2",
                "not_in_built": ["cookbook", "revision"],
            }
        ],
        "not_in_built": ["locator"],
    }
    assert BuildResolution().to_dict() == {}


def test_a_resolution_declares_what_naming_a_build_leaves_out():
    # Where the source was read, which one identity at one revision answers for
    # whichever mirror it came from.
    assert make_resolution().to_dict()["not_in_built"] == ["locator"]


def test_a_resolution_round_trips():
    resolution = make_resolution()

    assert BuildResolution.from_dict(resolution.to_dict()) == resolution
    assert BuildResolution.from_dict(None) == BuildResolution()


def test_a_resolution_is_the_lock_side_of_what_golem_worked_out():
    # Where the source was fetched from is a fact of the resolution, because a
    # request written as an identity never says it.
    worked_out = DependencyResolution(
        locator="https://github.com/example/d.git",
        kind="git",
        identity=SourceId.parse("@d@example@github.com"),
        version=ResolvedVersion(reference="v3.2.0", revision="d9f0"),
        recipe=(make_link(),),
    )

    assert BuildResolution.from_dependency_resolution(worked_out) == make_resolution()


def test_a_resolution_naming_a_source_its_locator_does_not_is_refused():
    # The identity is composed from the locator, therefore a recorded resolution
    # holding two sources was written by something else.
    recorded = make_resolution().to_dict()
    recorded["identity"] = "@other@example@github.com"

    with pytest.raises(ValueError) as refused:
        BuildResolution.from_dict(recorded)

    assert "@other@example@github.com" in str(refused.value)
    assert "@d@example@github.com" in str(refused.value)
