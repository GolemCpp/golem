from types import SimpleNamespace

from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.dependency_resolution import DependencyResolution
from golemcpp.golem.dependency_resolution import RecipeLink
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId

STUB_REVISION = "65ee68451d8eb2b5f3a30b410476ab83deb3289b"


def test_a_resolution_that_worked_nothing_out_says_so():
    assert not DependencyResolution()


def test_reading_a_location_is_already_something_worked_out():
    # True before anything is resolved, therefore a caller asking whether a
    # version was found has to ask for the version.
    settled = DependencyResolution(locator="https://host.xz/r.git", kind="git")

    assert settled
    assert not settled.version


def test_settling_where_a_source_is_composes_its_identity():
    # The identity follows from the locator, therefore settling one without the
    # other would leave a resolution disagreeing with itself.
    settled = DependencyResolution().settle_locator(
        "https://github.com/nlohmann/json.git", "git"
    )

    assert settled.identity == SourceId.parse("@json@nlohmann@github.com")


def test_settling_a_field_keeps_what_an_earlier_pass_worked_out():
    # Two passes fill one of these: reading the location, then resolving.
    read = DependencyResolution(locator="https://host.xz/r.git", kind="git")

    resolved = read.settle_version(ResolvedVersion(reference="v1", revision="abc"))

    assert resolved.locator == "https://host.xz/r.git"
    assert resolved.kind == "git"
    assert resolved.version == ResolvedVersion(reference="v1", revision="abc")


def test_a_resolution_survives_a_round_trip():
    settled = DependencyResolution(
        locator="https://github.com/nlohmann/json.git",
        kind="git",
        identity=SourceId.parse("@json@nlohmann@github.com"),
        version=ResolvedVersion(reference="v3.12.0", revision="55f9368"),
    )

    assert DependencyResolution.from_dict(settled.to_dict()) == settled


def test_an_identity_comes_back_as_an_identity():
    # Written out it is text, and everything reading one takes it for an
    # identity rather than a string that looks like one.
    settled = DependencyResolution(identity=SourceId.parse("@boost"))

    assert DependencyResolution.from_dict(settled.to_dict()).identity == SourceId.parse(
        "@boost"
    )


def test_nothing_recorded_is_nothing_worked_out():
    assert not DependencyResolution.from_dict({})
    assert not DependencyResolution.from_dict(None)


def make_declaration(name, cookbook, digest="7d1f0a3c", revision="e8fbcc1"):
    """One link of a chain, as a cookbook declares it."""
    return SimpleNamespace(
        rung=SourceId.parse(name),
        cookbook=SimpleNamespace(cache_key=cookbook),
        make_content_digest=lambda: digest,
        cookbook_revision=revision,
    )


def make_chain(*declarations):
    """A resolved recipe, as the resolver hands one over."""
    return SimpleNamespace(chain=tuple(declarations))


def test_a_resolution_records_the_recipes_that_served_it():
    resolved = DependencyResolution().settle_recipe(
        make_chain(
            make_declaration("@boost", "@recipes@golemcpp@github.com#v2=fb04dcb6")
        )
    )

    assert resolved.recipe == (
        RecipeLink(
            name="@boost",
            cookbook="@recipes@golemcpp@github.com#v2=fb04dcb6",
            digest="7d1f0a3c",
            revision="e8fbcc1",
        ),
    )


def test_a_recipe_declares_what_naming_a_build_leaves_out():
    # The cache key finds the very directory the recipe was read in and the
    # revision says which commit of it, where the digest is what it holds.
    recorded = RecipeLink.from_declaration(
        make_declaration("@boost", "@recipes@golemcpp@github.com#v2=fb04dcb6")
    ).to_dict()

    assert recorded["not_in_built"] == ["cookbook", "revision"]
    assert recorded["digest"] == "7d1f0a3c"


def test_a_cookbook_with_no_revision_declares_none():
    # A cookbook read out of a directory has no revision, therefore the block
    # names the cookbook alone.
    recorded = RecipeLink.from_declaration(
        make_declaration("@mylib", "@mylib@tmp@_local_", revision="")
    ).to_dict()

    assert "revision" not in recorded
    assert recorded["not_in_built"] == ["cookbook"]


def test_a_chain_is_recorded_as_links_rather_than_declarations():
    # A declaration holds a live cookbook and a directory on this machine; a
    # record holds what names the recipe and what it holds.
    recorded = (
        DependencyResolution()
        .settle_recipe(
            make_chain(
                make_declaration("@boost", "acme", digest="aa11", revision="c0ffee1"),
                make_declaration("@boost", "base", digest="bb22", revision="deadbee"),
            )
        )
        .to_dict()
    )

    assert recorded["recipe"] == [
        {
            "name": "@boost",
            "cookbook": "acme",
            "digest": "aa11",
            "revision": "c0ffee1",
            "not_in_built": ["cookbook", "revision"],
        },
        {
            "name": "@boost",
            "cookbook": "base",
            "digest": "bb22",
            "revision": "deadbee",
            "not_in_built": ["cookbook", "revision"],
        },
    ]


def test_a_recorded_chain_round_trips():
    resolved = DependencyResolution().settle_recipe(
        make_chain(make_declaration("@boost", "base"))
    )

    assert DependencyResolution.from_dict(resolved.to_dict()) == resolved


def test_a_resolution_serving_no_recipe_records_none():
    # Absence says a recipe served none of it, or that nothing fetched it to
    # find out; an empty list would claim the first.
    assert (
        "recipe"
        not in DependencyResolution()
        .settle_locator("https://host.xz/x.git", "git")
        .to_dict()
    )


def test_a_resolution_with_no_version_records_none():
    recorded = DependencyResolution().settle_locator("/srv/mylib", "directory")

    assert "version" not in recorded.to_dict()
    assert DependencyResolution.from_dict(recorded.to_dict()) == recorded


def make_adopted_resolution(reference="v3.12.0", revision=STUB_REVISION, recipe=()):
    """What an earlier resolve in the tree landed on, as a lock entry holds it."""
    return BuildResolution(
        version=ResolvedVersion(reference=reference, revision=revision),
        recipe=tuple(recipe),
    )


def test_an_adopted_resolution_keeps_what_reading_the_declaration_settled():
    # The locator and the identity came from the golemfile, where the adopted
    # resolution brings the version and the recipe that served it, and nothing
    # else moves.
    settled = DependencyResolution().settle_locator("https://host/json.git", "git")
    chain = (RecipeLink(name="@json", cookbook="@recipes@golemcpp@github.com#3c9a"),)

    adopted = settled.adopt(make_adopted_resolution(recipe=chain))

    assert adopted.locator == "https://host/json.git"
    assert str(adopted.identity) == "@json@@host"
    assert adopted.version.revision == STUB_REVISION
    assert adopted.recipe == chain


def test_an_adopted_resolution_without_a_recipe_leaves_the_recorded_one():
    # A lock entry recording no recipe says nothing about which one served the
    # dependency, so a chain already worked out stays.
    chain = (RecipeLink(name="@json", cookbook="@recipes@golemcpp@github.com#3c9a"),)
    recorded = DependencyResolution(recipe=chain)

    assert recorded.adopt(make_adopted_resolution()).recipe == chain
