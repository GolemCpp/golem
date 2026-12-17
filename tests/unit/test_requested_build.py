import pytest

from golemcpp.golem import requested_build
from golemcpp.golem.requested_build import RequestedBuild


def make_request(**overrides):
    values = dict(
        location="git+https://github.com/example/d.git#^3.0.0",
        link="shared",
        runtime_link="shared",
        runtime_variant="release",
        variant="release",
    )
    values.update(overrides)
    return RequestedBuild(**values)


def test_a_request_writes_what_is_set_and_nothing_empty():
    assert make_request().to_dict() == {
        "location": "git+https://github.com/example/d.git#^3.0.0",
        "link": "shared",
        "runtime_link": "shared",
        "runtime_variant": "release",
        "variant": "release",
        "not_in_built": ["location"],
    }
    assert RequestedBuild(location="@d@example").to_dict() == {
        "location": "@d@example",
        "not_in_built": ["location"],
    }


def test_a_request_declares_what_naming_a_build_leaves_out():
    # How the question is written, which the resolution answers for. A field it
    # does not record is not declared, so the block answers for what is there.
    declared = make_request(version_regex=r"^v(\d+\.\d+\.\d+)$").to_dict()

    assert declared["not_in_built"] == ["location", "version_regex"]


def test_a_request_round_trips():
    request = make_request(
        version_regex=r"^v(\d+\.\d+\.\d+)$",
        configuration={"defines": ["A_TRACING=1"]},
        options={"tracing": "on"},
    )

    assert RequestedBuild.from_dict(request.to_dict()) == request


def test_a_request_names_a_location():
    with pytest.raises(ValueError):
        RequestedBuild(location="")


def test_the_id_follows_every_field_of_the_request():
    # Configuration, options and link settings are requests: two asks of one
    # source that differ in any of them are two entries and two builds.
    base = make_request()
    assert base.id == make_request().id
    assert base.id != make_request(link="static").id
    assert base.id != make_request(configuration={"defines": ["X"]}).id
    assert base.id != make_request(options={"tracing": "on"}).id
    assert base.id != make_request(location="@d@example#^3.0.0").id


def test_the_id_does_not_depend_on_the_order_fields_were_given_in():
    one = RequestedBuild.from_dict(
        {"location": "@d@example", "link": "static", "variant": "debug"}
    )
    other = RequestedBuild.from_dict(
        {"variant": "debug", "link": "static", "location": "@d@example"}
    )

    assert one.id == other.id


def test_the_resolution_key_is_the_source_and_the_version_as_asked():
    # Two asks differing only in how they are to be built land on one revision.
    assert (
        make_request(link="static").resolution_key
        == make_request(link="shared").resolution_key
    )
    assert (
        make_request(
            location="git+https://github.com/example/d.git#^2.0.0"
        ).resolution_key
        != make_request().resolution_key
    )


@pytest.mark.parametrize(
    "kind, locator, version, composed",
    [
        (
            "git",
            "https://github.com/example/d.git",
            "^3.0.0",
            "git+https://github.com/example/d.git#^3.0.0",
        ),
        (
            "git",
            "https://github.com/example/d.git",
            "",
            "git+https://github.com/example/d.git",
        ),
        # A directory is whatever it holds, so it never asks a version; the
        # path stays as typed, which is what ports.
        ("directory", "../mylib", "", "directory+../mylib"),
    ],
)
def test_a_location_is_composed_with_its_kind_always_written(
    kind, locator, version, composed
):
    assert requested_build.compose_location(kind, locator, version) == composed


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        requested_build.compose_location("svn", "https://example/repo", "")


def test_an_identity_is_composed_without_a_kind():
    assert (
        requested_build.compose_identity("@d@example", "^3.0.0") == "@d@example#^3.0.0"
    )
    assert requested_build.compose_identity("@d@example") == "@d@example"
