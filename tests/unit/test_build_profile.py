import pytest

from golemcpp.golem.build_profile import BuildProfile


def make_build_profile(**overrides):
    values = dict(
        osystem="linux",
        arch="x86_64",
        compiler="gcc-13.4.0",
        runtime_link="shared",
        runtime_variant="release",
        link="shared",
        variant="release",
    )
    values.update(overrides)
    return BuildProfile(**values)


def test_a_build_profile_renders_the_name_it_goes_by():
    assert str(make_build_profile()) == "linux~x86_64~gcc-13.4.0~sh~r~sh~r"


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        # An architecture whose ABI is part of its name, so the field itself
        # carries the character `-` would have separated fields with.
        {"arch": "armv7-eabihf"},
        {"arch": "riscv64-lp64d"},
        # clang-cl puts two hyphens in the compiler field, which is why no
        # positional split on `-` could have recovered these.
        {"osystem": "windows", "compiler": "clang-cl-19.0.0"},
        {"osystem": "macos", "compiler": "clang-17.0.0", "arch": "aarch64"},
        {"runtime_link": "static", "link": "static"},
        {"runtime_variant": "debug", "variant": "debug"},
        # The four short fields are two independent pairs, so a build profile
        # has to keep them apart by position.
        {
            "runtime_link": "static",
            "link": "shared",
            "runtime_variant": "release",
            "variant": "debug",
        },
    ],
)
def test_a_build_profile_survives_being_read_back(overrides):
    build_profile = make_build_profile(**overrides)

    assert BuildProfile.parse(str(build_profile)) == build_profile


def test_the_short_fields_stay_in_their_own_pairs():
    build_profile = make_build_profile(
        runtime_link="static", link="shared", runtime_variant="release", variant="debug"
    )

    assert str(build_profile) == "linux~x86_64~gcc-13.4.0~st~r~sh~d"


def test_a_value_that_could_not_be_read_back_is_refused():
    # Parseability is a property of the type rather than one that usually
    # holds, so the name is never written in the first place.
    with pytest.raises(ValueError, match=r"separates a build profile's fields"):
        make_build_profile(compiler="gcc~13.4.0")


def test_a_field_nobody_named_is_refused():
    # An absent field would name two different builds the same.
    with pytest.raises(ValueError, match=r"needs arch"):
        make_build_profile(arch="")


@pytest.mark.parametrize(
    "overrides",
    [
        {"variant": "dev"},
        {"runtime_variant": "profile"},
        {"link": "dynamic"},
        {"runtime_link": ""},
    ],
)
def test_a_word_outside_a_closed_vocabulary_is_refused(overrides):
    # These four axes are enumerated. Passing an unknown word through is how
    # an arbitrary string used to reach the build profile's last field.
    with pytest.raises(ValueError):
        make_build_profile(**overrides)


@pytest.mark.parametrize(
    "name",
    [
        # An older format, which is exactly what has to be recognisable: nothing
        # else tells an orphaned directory from a current build.
        "w64mshrshd",
        "linux-x86_64-gcc-13.4.0-sh-r-sh-r",
        # Right shape, wrong words.
        "linux~x86_64~gcc-13.4.0~sh~r~sh~maybe",
        "linux~x86_64~gcc-13.4.0~shared~r~sh~r",
        # Right words, wrong count.
        "linux~x86_64~gcc-13.4.0~sh~r~sh",
        "linux~x86_64~gcc-13.4.0~sh~r~sh~r~r",
        "",
    ],
)
def test_a_name_this_format_did_not_write_is_not_a_build_profile(name):
    with pytest.raises(ValueError, match=r"is not a build profile"):
        BuildProfile.parse(name)


def test_two_configurations_differing_anywhere_are_named_differently():
    # The contract: the build profile names every input that decides whether one
    # artifact can substitute for another.
    build_profile = make_build_profile()
    elsewhere = [
        make_build_profile(osystem="windows"),
        make_build_profile(arch="i686"),
        make_build_profile(compiler="gcc-13.4.1"),
        make_build_profile(runtime_link="static"),
        make_build_profile(runtime_variant="debug"),
        make_build_profile(link="static"),
        make_build_profile(variant="debug"),
    ]

    names = {str(build_profile)} | {str(other) for other in elsewhere}
    assert len(names) == len(elsewhere) + 1
