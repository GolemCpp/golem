from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.dependency_resolution import DependencyResolution
from golemcpp.golem.dependency_resolution import RecipeLink
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId


def make_resolution():
    return BuildResolution(
        identity=SourceId.parse("@d@example@github.com"),
        version=ResolvedVersion(reference="v3.2.0", revision="d9f0"),
        recipe=(RecipeLink(name="@d", cookbook="@recipes@golemcpp@github.com#3c9a"),),
    )


def test_a_resolution_writes_what_is_set_and_nothing_empty():
    assert make_resolution().to_dict() == {
        "identity": "@d@example@github.com",
        "version": {"reference": "v3.2.0", "revision": "d9f0"},
        "recipe": [{"name": "@d", "cookbook": "@recipes@golemcpp@github.com#3c9a"}],
    }
    assert BuildResolution().to_dict() == {}


def test_a_resolution_round_trips():
    resolution = make_resolution()

    assert BuildResolution.from_dict(resolution.to_dict()) == resolution
    assert BuildResolution.from_dict(None) == BuildResolution()


def test_a_resolution_is_the_lock_side_of_what_golem_worked_out():
    # The locator and the kind stay behind: the request's location states them,
    # and repeating them would let the two halves disagree.
    worked_out = DependencyResolution(
        locator="https://github.com/example/d.git",
        kind="git",
        identity=SourceId.parse("@d@example@github.com"),
        version=ResolvedVersion(reference="v3.2.0", revision="d9f0"),
        recipe=(RecipeLink(name="@d", cookbook="@recipes@golemcpp@github.com#3c9a"),),
    )

    assert BuildResolution.from_dependency_resolution(worked_out) == make_resolution()
    assert "locator" not in make_resolution().to_dict()
