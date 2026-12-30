import optparse
import os
from contextlib import contextmanager

import pytest
from types import SimpleNamespace
import json

from waflib.Tools import msvc

from golemcpp.golem.resource_manager import ResourceManager
from golemcpp.golem import export_selection
from golemcpp.golem import export_selection_record
from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.dependency_resolution import DependencyResolution
from golemcpp.golem.directory_fetcher import DirectoryFetcher
from golemcpp.golem.fetch_policy import FetchPolicy
from golemcpp.golem.fetched import Fetched
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem import safe_part
from golemcpp.golem import (
    context as golem_context,
    helpers,
    network,
    qt_discovery,
    target_platform,
)
from golemcpp.golem.settings import get_settings
from golemcpp.golem.cache_configuration import (
    CacheConfiguration,
    DEPENDENCIES_SUBDIR,
    COOKBOOKS_SUBDIR,
)
from golemcpp.golem.cache_resolution_policy import CacheResolutionPolicy
from golemcpp.golem.cache_directory import CacheDirectory
from golemcpp.golem.context import Context
from golemcpp.golem.context import Phase
from golemcpp.golem.definition import Definition
from golemcpp.golem import lockfile
from golemcpp.golem.dependency import Dependency
from golemcpp.golem.dependency_arrow import DependencyArrow
from golemcpp.golem.export_manifest import ExportManifest
from golemcpp.golem.lockfile import Lock
from golemcpp.golem.lockfile import LockEntry
from golemcpp.golem.lockfile import Lockfile
from golemcpp.golem.overrides_record import OverrideEffect
from golemcpp.golem.overrides_record import OverridesRecord
from golemcpp.golem import build_manifest
from golemcpp.golem import overrides
from golemcpp.golem import overrides_record
from golemcpp.golem.build_profile import BuildProfile
from golemcpp.golem.requested_build import RequestedBuild
from golemcpp.golem.source_id import SourceId
from golemcpp.golem.project import Project
from golemcpp.golem.dependency_manager import get_dependency_manager
from golemcpp.golem.cookbook_manager import get_cookbook_manager
from golemcpp.golem.requested_source import RequestedSource
from golemcpp.golem.source_location import detect_kind
from golemcpp.golem.locator import Locator, generate_id
from golemcpp.golem.source import Source
from golemcpp.golem.resource_manager import make_revision_part
from golemcpp.golem.dependency_manager import DependencyManager
from golemcpp.golem.version import Version
from golemcpp.golem.resource_manifest import ResourceKind
from golemcpp.golem.resource_manifest import ResourceManifest
from waflib.ConfigSet import ConfigSet
from support import resolved_dependency
from support import absolute_path, make_cache_configuration


class AttrDict(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name, value):
        self[name] = value


def make_env(**fields):
    """Make the env waf hands a configure, holding the fields given."""
    env = ConfigSet()
    for name, value in fields.items():
        env[name] = value
    return env


def make_configure_context(project_qt=True, project_qtdir=""):
    context = Context.__new__(Context)
    context.project = SimpleNamespace(
        qt=project_qt,
        qtdir=project_qtdir,
        enable_qt=lambda: None,
    )
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            qtdir="",
            runtime_link="shared",
            runtime_variant=None,
            variant="debug",
            link="shared",
            arch=None,  # unset, as it now is unless asked for
            # The declared defaults: a root configure, told nothing.
            resolved_arch=None,
            resolved_compiler=None,
            project_dir=os.getcwd(),
            compile_commands=False,
            vscode=False,
            clangd=False,
        ),
        want_qt6=False,
        # The compiler load is stubbed out, so nothing can be run for a
        # triple. waf's own record of what its detection found stands in,
        # which is how the MSVC path answers for real. A ConfigSet rather than a
        # namespace, since a field waf never wrote reads empty there and raises
        # here.
        env=make_env(CXX_NAME="msvc", DEST_CPU="x64"),
        setenv=lambda _: None,
        load=lambda _: None,
        msg=lambda label, value: None,
    )
    context.version = SimpleNamespace(use_reference_hint=lambda _: None)
    context.make_cache_configuration = lambda: None
    context.load_recipe = lambda: None
    context.get_tasks_and_targets_to_process = lambda: []
    context.ensures_qt_is_installed = lambda: None
    context.configure_compiler = lambda: None
    context.save_options = lambda: None
    context.is_windows = lambda: False
    return context


def make_task_config(*, features=None, wfeatures=None, source=None):
    config = golem_context.Configuration(
        features=features or [],
        wfeatures=wfeatures or [],
        source=source or [],
    )
    config.type = []
    return config


def test_configure_settles_the_target_before_it_selects_tasks():
    # Selecting tasks evaluates conditions, and a condition can name an
    # architecture, an operating system or a compiler. All three are answers
    # only the chosen toolchain gives, so asking before finding it raised on
    # every golemfile carrying a when() block.
    context = make_configure_context()
    seen = {}

    def select():
        seen["arch"] = context.context.options.resolved_arch
        seen["compiler"] = context.context.env.CXX_NAME
        return []

    context.get_tasks_and_targets_to_process = select

    context.configure()

    assert seen["arch"] == "x86_64"
    # The compiler is known by then too, which it was not before: a
    # when(compiler=...) block could never match at configure time.
    assert seen["compiler"] == "msvc"


def test_configure_autodiscovers_qtdir_when_qt_is_enabled_and_other_sources_are_missing(
    monkeypatch,
):
    context = make_configure_context()
    context.get_tasks_and_targets_to_process = lambda: [
        (
            make_task_config(features=["QT6CORE"]),
            None,
        )
    ]

    monkeypatch.delenv("QT5_ROOT", raising=False)
    monkeypatch.delenv("QT6_ROOT", raising=False)
    monkeypatch.setattr(
        context, "is_qmake_available_on_path", lambda wants_qt6=False: False
    )
    monkeypatch.setattr(
        qt_discovery,
        "search_for_qt_root_in_default_dirs",
        lambda _, wants_qt6=False: (
            "/opt/Qt/6.7.2/gcc_64" if wants_qt6 else "/opt/Qt/5.15.2/gcc_64"
        ),
    )

    context.configure()

    assert context.context.options.qtdir == "/opt/Qt/6.7.2/gcc_64"


def test_configure_skips_qtdir_autodiscovery_when_qmake_or_qt_roots_are_available(
    monkeypatch,
):
    test_cases = [
        {
            "env": {"QT5_ROOT": "/opt/Qt/5.15.2/gcc_64"},
            "qmake": False,
            "wants_qt6": False,
        },
        {
            "env": {"QT6_ROOT": "/opt/Qt/6.7.2/gcc_64"},
            "qmake": False,
            "wants_qt6": True,
        },
        {"env": {}, "qmake": True, "wants_qt6": False},
    ]

    for test_case in test_cases:
        context = make_configure_context()
        called = {"search": False}
        context.get_tasks_and_targets_to_process = lambda: [
            (
                make_task_config(
                    features=["QT6CORE"] if test_case["wants_qt6"] else ["QT5CORE"],
                    wfeatures=["qt6"] if test_case["wants_qt6"] else [],
                ),
                None,
            )
        ]

        monkeypatch.delenv("QT5_ROOT", raising=False)
        monkeypatch.delenv("QT6_ROOT", raising=False)
        for name, value in test_case["env"].items():
            monkeypatch.setenv(name, value)

        monkeypatch.setattr(
            context,
            "is_qmake_available_on_path",
            lambda wants_qt6=False: test_case["qmake"],
        )

        def fake_search(_, wants_qt6=False):
            called["search"] = True
            return "/opt/Qt/6.7.2/gcc_64" if wants_qt6 else "/opt/Qt/5.15.2/gcc_64"

        monkeypatch.setattr(
            qt_discovery, "search_for_qt_root_in_default_dirs", fake_search
        )

        context.configure()

        assert called["search"] is False
        assert context.context.options.qtdir == ""


def test_configure_autodiscovers_qtdir_when_only_other_qt_major_root_is_set(
    monkeypatch,
):
    context = make_configure_context()

    monkeypatch.delenv("QT5_ROOT", raising=False)
    monkeypatch.delenv("QT6_ROOT", raising=False)
    monkeypatch.setenv("QT6_ROOT", "/opt/Qt/6.7.2/gcc_64")
    monkeypatch.setattr(
        context, "is_qmake_available_on_path", lambda wants_qt6=False: False
    )

    called = {"search": False}

    def fake_search(_, wants_qt6=False):
        called["search"] = True
        assert wants_qt6 is False
        return "/opt/Qt/5.15.2/gcc_64"

    monkeypatch.setattr(qt_discovery, "search_for_qt_root_in_default_dirs", fake_search)

    context.configure()

    assert called["search"] is True
    assert context.context.options.qtdir == "/opt/Qt/5.15.2/gcc_64"


UNSET = object()


def make_runtime_context(
    *,
    variant="debug",
    runtime_link="shared",
    runtime_variant=None,
    link="shared",
    arch="x86_64",
    requested=UNSET,
):
    """
    A context for a build that has already been configured.

    `arch` is the resolved identity, i.e. what the compiler turned out to build
    for. `requested` is what was asked on the command line, which defaults to
    the same thing; pass None for a build where nothing was asked, since that
    is a different case and only a request may emit selecting flags.
    """
    context = Context.__new__(Context)
    # All of these are set by Context.__init__, which building through __new__
    # skips. A build resolves nothing, so no cookbook is ever consulted.
    context.project = None
    context.settings = None
    context.deps_resolve = False
    context.deps_built = {}
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            variant=variant,
            runtime_link=runtime_link,
            runtime_variant=runtime_variant,
            link=link,
            arch=arch if requested is UNSET else requested,
            resolved_arch=arch,
            nounicode=False,
            compile_commands=False,
            vscode=False,
            clangd=False,
            exports="",
        ),
        # What a configure leaves behind, so the compiler is composed by the
        # code under test rather than stubbed.
        env=make_env(CXX_NAME="msvc", GOLEM_CC_VERSION=("14", "4"), CXX=["g++"]),
    )
    context.is_windows = lambda: True
    # get_arch is deliberately not stubbed: it reads options.arch through the
    # target, which is the path under test. osname still is, because the target
    # takes its OS from the host and these cases are about Windows.
    context.osname = lambda: "windows"
    context.is_msvc_like = lambda: True
    return context


def test_runtime_uses_runtime_link_option_and_runtime_variant_defaults_to_variant():
    context = make_runtime_context(variant="release", runtime_link="static")

    assert context.runtime_link() == "static"
    assert context.runtime_variant() == "release"


def test_runtime_link_requires_normalized_dependency():
    context = make_runtime_context()

    with pytest.raises(AttributeError):
        context.runtime_link(SimpleNamespace(runtime_variant=None))


def test_restore_options_env_upgrades_legacy_runtime_option():
    context = make_runtime_context()
    context.context.env = SimpleNamespace(
        GOLEM_OPTIONS=json.dumps(
            {
                "runtime": "static",
                "targets": "",
                "only_update_dependencies_regex": "",
                "output_file": "",
            }
        )
    )
    context.context.options.targets = ""
    context.context.options.output_file = ""
    context.context.options.only_update_dependencies_regex = ""

    restored = context.restore_options_env(context.context.env)

    assert restored["runtime_link"] == "static"
    assert "runtime_variant" in restored


def test_a_configure_that_persisted_no_options_is_refused_by_name():
    # A build directory configured by an earlier golem, which wrote the field
    # under another name. Diagnosed rather than left to fail inside json.loads.
    context = make_runtime_context()
    stale = make_env(OPTIONS=json.dumps({"variant": "debug"}))

    with pytest.raises(RuntimeError, match="golem configure"):
        context.restore_options_env(stale)


def test_the_build_profile_carries_runtime_variant_on_every_platform():
    # It used to appear on Windows alone. Dropping it elsewhere would let two
    # artifacts built against different CRTs share a directory.
    windows = make_runtime_context(runtime_variant="release")
    assert str(windows.make_build_profile()) == "windows~x86_64~msvc-14.4~sh~r~sh~d"

    linux = make_runtime_context(runtime_variant="release")
    linux.osname = lambda: "linux"
    linux.context.env.CXX_NAME = "gcc"
    linux.context.env.GOLEM_CC_VERSION = ("13", "4", "0")
    assert str(linux.make_build_profile()) == "linux~x86_64~gcc-13.4.0~sh~r~sh~d"


def test_the_build_profile_names_the_architecture_rather_than_a_word_size():
    # The Windows branch read '64' if x86_64 else '32', so aarch64 and i686
    # produced one directory for two incompatible builds.
    arm = make_runtime_context(arch="aarch64")
    x86 = make_runtime_context(arch="i686")

    assert arm.make_build_profile() != x86.make_build_profile()
    assert arm.make_build_profile().arch == "aarch64"
    assert x86.make_build_profile().arch == "i686"


def test_a_dependency_gets_its_own_build_profile():
    # Every field but the toolchain's may differ per dependency, which is what
    # the dep argument threads through.
    context = make_runtime_context(variant="debug")
    dep = SimpleNamespace(
        link=["static"],
        runtime_link=["static"],
        runtime_variant=["release"],
        variant=["release"],
    )

    assert str(context.make_build_profile(dep)) == "windows~x86_64~msvc-14.4~st~r~st~r"


# The remote a project is exported under, which names the `conf` subtree its
# configuration files sit in. Its id is read rather than written out, so the
# shape of an id is not restated here.
EXPORTED_FROM = "https://github.com/nlohmann/json.git"


def make_artifact_context(remote=""):
    """A context answering only what an artifact subpath is composed of."""
    context = Context.__new__(Context)
    context.load_git_remote_origin_url = lambda: remote
    return context


def test_a_target_artifact_sits_under_the_dependency_it_belongs_to():
    # `resolve_subtrees` writes one file per target of a task, so the
    # dependency contains its exports and an export contains its targets.
    context = make_artifact_context()
    identity = generate_id(EXPORTED_FROM)

    one_target = context.make_dep_artifact_subpath(
        "json", target_name="parser", source_location=EXPORTED_FROM
    )

    assert one_target == os.path.join(identity, "json", "parser.json")


def test_a_name_holding_an_at_sign_stays_in_its_own_component():
    # The filename used to be `<target>@<dep>@<id>.json`, which nothing could
    # read back: an id holds `@` as structure, and both names are golemfile
    # input. One component each leaves nothing to read back.
    context = make_artifact_context()

    subpath = context.make_dep_artifact_subpath(
        "a@b", target_name="c@d", source_location=EXPORTED_FROM
    )

    assert subpath == os.path.join(generate_id(EXPORTED_FROM), "a@b", "c@d.json")


def test_an_artifact_subpath_falls_back_to_the_project_it_is_written_from():
    # The writer names the project being exported and the reader names the
    # dependency's own source. They meet because those are the same project.
    context = make_artifact_context(remote=EXPORTED_FROM)

    assert context.make_dep_artifact_subpath(
        "json", target_name="parser"
    ) == context.make_dep_artifact_subpath(
        "json", target_name="parser", source_location=EXPORTED_FROM
    )


def test_configure_debug_keeps_debug_flags_with_release_runtime_variant():
    context = make_runtime_context(runtime_variant="release")

    flags = context.make_default_build_flags(variant="debug")

    assert "/MD" in flags["cxxflags"]
    assert "/MDd" not in flags["cxxflags"]
    assert "/Od" in flags["cxxflags"]
    assert "/RTC1" in flags["cxxflags"]


def test_make_default_build_flags_enables_utf8_for_msvc():
    context = make_runtime_context()

    flags = context.make_default_build_flags(variant="debug")

    assert "/utf-8" in flags["cflags"]
    assert "/utf-8" in flags["cxxflags"]


@pytest.mark.parametrize(
    "arch, expected",
    [("x86_64", "-m64"), ("i686", "-m32"), ("amd64", "-m64"), ("x86", "-m32")],
)
def test_gnu_word_size_flag_reaches_the_linker_too(arch, expected):
    # waf's link rule expands LINKFLAGS and never CXXFLAGS, so a word-size flag
    # given only to the compiler produces objects the link step cannot use.
    # The aliases are here too: how the flag was spelled must not change what
    # is emitted.
    context = make_runtime_context(arch=arch)
    context.is_msvc_like = lambda: False

    flags = context.make_default_build_flags(variant="release")

    assert expected in flags["cflags"]
    assert expected in flags["cxxflags"]
    assert expected in flags["linkflags"]


def test_gnu_word_size_flag_is_omitted_for_an_arch_with_no_capability():
    context = make_runtime_context(arch="aarch64")
    context.is_msvc_like = lambda: False

    flags = context.make_default_build_flags(variant="release")

    assert not [f for f in flags["linkflags"] if f.startswith("-m")]


def test_msvc_machine_flag_comes_from_the_capability_table():
    context = make_runtime_context(arch="i686")

    flags = context.make_default_build_flags(variant="release")

    assert "/MACHINE:X86" in flags["linkflags"]
    assert "/MACHINE:X86" in flags["arflags"]


def test_arch_aliases_resolve_to_one_canonical_name():
    assert make_runtime_context(arch="amd64").get_arch() == "x86_64"
    assert make_runtime_context(arch="x64").get_arch() == "x86_64"
    assert make_runtime_context(arch="X86_64").get_arch() == "x86_64"
    assert make_runtime_context(arch="arm64").get_arch() == "aarch64"
    # A family name, not an alias: 'x86' names a family and resolves to its
    # conventional member rather than being a spelling of it.
    assert make_runtime_context(arch="x86").get_arch() == "i686"


def test_unknown_arch_keeps_an_identity_and_gains_no_flags():
    context = make_runtime_context(arch="sparc64")
    context.is_msvc_like = lambda: False

    assert context.get_arch() == "sparc64"
    assert context.make_default_build_flags(variant="release")["linkflags"] == []


@pytest.mark.parametrize(
    "arch, expected",
    [
        ("x86_64", "x64"),
        ("amd64", "x64"),
        # The whole point: neither MSBuild nor CMake accepts 'x86', which is what
        # both were handed before.
        ("i686", "Win32"),
        ("x86", "Win32"),
        ("aarch64", "ARM64"),
        ("arm64", "ARM64"),
    ],
)
def test_vs_platform_uses_visual_studios_own_names(arch, expected):
    assert make_runtime_context(arch=arch).vs_platform() == expected


@pytest.mark.parametrize(
    "arch, msvc_target, vcvars",
    [
        # waf's all_msvc_platforms pairs these, and they differ for x86_64.
        ("x86_64", "x64", "amd64"),
        ("i686", "x86", "x86"),
        ("aarch64", "arm64", "arm64"),
    ],
)
def test_the_two_msvc_vocabularies_stay_apart(arch, msvc_target, vcvars):
    context = make_runtime_context(arch=arch)

    assert context.arch_capability().msvc_target == msvc_target
    assert context.vcvars_arg() == vcvars


def test_vcvars_arg_refuses_an_arch_msvc_cannot_build():
    context = make_runtime_context(arch="armv7-eabihf")

    with pytest.raises(RuntimeError, match=r"No vcvarsall argument"):
        context.vcvars_arg()


def test_configure_default_leaves_msvc_targets_to_waf():
    context = make_runtime_context(arch="x86_64")
    context.context.env.MSVC_TARGETS = ["x64"]

    context.configure_default()

    # The configure-time value survives: overwriting it here with the
    # vcvarsall spelling is what used to leave waf a value it would not match.
    assert context.context.env.MSVC_TARGETS == ["x64"]


def test_vs_platform_takes_an_explicit_arch_over_the_target():
    context = make_runtime_context(arch="x86_64")

    assert context.vs_platform("i686") == "Win32"


@pytest.mark.parametrize("arch", ["i486", "armv7-eabihf", "sparc64"])
def test_vs_platform_refuses_an_arch_visual_studio_cannot_build(arch):
    context = make_runtime_context(arch=arch)

    with pytest.raises(RuntimeError, match=r"No Visual Studio platform"):
        context.vs_platform()


def test_the_target_is_unavailable_until_the_architecture_is_resolved():
    context = make_runtime_context()
    # The option's declared default: present, and holding nothing yet.
    context.context.options.resolved_arch = None

    with pytest.raises(RuntimeError, match=r"not resolved yet"):
        context.target_platform()


def test_selecting_flags_do_not_need_a_resolved_target():
    # The one thing that runs before resolution is the MSVC_TARGETS write, and
    # it asks what was *requested*, never what the build turned out to be. If
    # this ever needed the target it would be reading a provisional value.
    context = make_runtime_context(arch="i686")
    del context.context.options.resolved_arch

    assert context.selecting_capability().msvc_target == "x86"


def test_an_absent_request_emits_no_selecting_flags():
    # The identity is still x86_64 and still names the artifact; what is absent
    # is any flag instructing the compiler, because nothing was asked for.
    context = make_runtime_context(arch="x86_64", requested=None)
    context.is_msvc_like = lambda: False

    flags = context.make_default_build_flags(variant="release")

    assert context.get_arch() == "x86_64"
    assert "-m64" not in flags["cxxflags"]
    assert "-m64" not in flags["linkflags"]


def test_an_explicit_request_emits_them():
    context = make_runtime_context(arch="x86_64")
    context.is_msvc_like = lambda: False

    flags = context.make_default_build_flags(variant="release")

    assert "-m64" in flags["cxxflags"]
    assert "-m64" in flags["linkflags"]


@pytest.mark.parametrize(
    "arch, expected",
    [
        ("i686", "x86"),
        ("x86", "x86"),
        ("x86_64", "x64"),
        ("aarch64", "arm64"),
    ],
)
def test_an_explicit_arch_narrows_the_msvc_search(arch, expected):
    # configure() writes this into MSVC_TARGETS before context.load(), which
    # is how a request reaches waf's msvc detection rather than only the
    # flags. waf itself fails when no installation carries those tools.
    context = make_runtime_context(arch=arch)

    assert context.selecting_capability().msvc_target == expected


def test_an_absent_arch_leaves_the_msvc_search_alone():
    # Nothing was asked, so waf tries every platform it knows and reports what
    # it found. Naming one here would turn an observation into an instruction.
    context = make_runtime_context(arch="x86_64", requested=None)

    assert context.selecting_capability().msvc_target == ""


def test_restore_normalizes_both_the_request_and_the_resolved_identity():
    context = make_runtime_context()
    context.context.env = SimpleNamespace(
        GOLEM_OPTIONS=json.dumps(
            {
                "arch": "x64",
                "resolved_arch": "amd64",
                "targets": "",
                "only_update_dependencies_regex": "",
                "output_file": "",
            }
        )
    )
    context.context.options.targets = ""
    context.context.options.output_file = ""
    context.context.options.only_update_dependencies_regex = ""

    restored = context.restore_options_env(context.context.env)

    assert restored["arch"] == "x86_64"
    assert restored["resolved_arch"] == "x86_64"


def test_an_env_with_no_resolved_identity_is_not_given_one():
    # An env saved before resolution existed gets no invented value: reading
    # the target raises and asks for a reconfigure, rather than a guessed
    # architecture reaching a build profile.
    context = make_runtime_context()
    context.context.env = SimpleNamespace(
        GOLEM_OPTIONS=json.dumps(
            {
                "arch": "x64",
                "targets": "",
                "only_update_dependencies_regex": "",
                "output_file": "",
            }
        )
    )
    context.context.options.targets = ""
    context.context.options.output_file = ""
    context.context.options.only_update_dependencies_regex = ""

    restored = context.restore_options_env(context.context.env)

    assert "resolved_arch" not in restored


def test_debian_arch_comes_from_the_capability_table():
    assert make_runtime_context(arch="x86_64").get_arch_for_linux() == "amd64"
    assert make_runtime_context(arch="aarch64").get_arch_for_linux() == "arm64"
    assert make_runtime_context(arch="sparc64").get_arch_for_linux() is None


def make_build_target_context(*, variant="release", no_defaults=False):
    context = Context.__new__(Context)
    context.project = SimpleNamespace(deps=[])
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            nounicode=False,
            variant=variant,
            runtime_link="shared",
            runtime_variant="release",
            link="shared",
            arch="x86_64",
            compile_commands=False,
            vscode=False,
            clangd=False,
        ),
        env=AttrDict(
            DEFINES=["FROM_ENV"],
            CXXFLAGS=["/env-cxx"],
            CFLAGS=["/env-c"],
            LINKFLAGS=["/env-link"],
            ARFLAGS=[],
            ISYSTEMS=[],
            DEST_CPU="",
            CXX=["g++"],
        ),
        root=SimpleNamespace(
            find_or_declare=lambda path: path,
            find_node=lambda path: path,
        ),
        add_group=lambda: None,
    )
    context.context_tasks = []
    context.make_decorated_target_list_from_context = (
        lambda config, target_names: target_names
    )
    context.make_decorated_target_from_context = lambda config, target_name: target_name
    context.is_qt5_used = lambda config: False
    context.is_qt6_used = lambda config: False
    context.is_qt_enabled = lambda config: False
    context.is_debug = lambda: variant == "debug"
    context.is_windows = lambda: True
    context.is_linux = lambda: False
    context.is_darwin = lambda: False
    context.is_msvc_like = lambda: True
    context.is_runtime_static = lambda: False
    context.is_runtime_shared = lambda: True
    context.is_runtime_variant_debug = lambda: False
    context.list_include = lambda includes, project_dir: list(includes)
    context.list_qt_qrc = lambda source: []
    context.list_source = lambda source: list(source)
    context.list_qt_ui = lambda source: []
    context.list_moc = lambda moc: []
    context.list_template = lambda source: []
    context.get_project_dir = lambda: "/tmp/project"
    context.get_build_number = lambda default=None: 0
    context.version = SimpleNamespace(semver_short="1.2.3")
    context.osname = lambda: "windows"
    context.get_arch = lambda: "x64"
    context.compiler_name = lambda: "msvc"
    context.make_c_standard_flag = lambda standard, compiler_name: None
    context.make_cxx_standard_flag = lambda standard, compiler_name: None
    context.strip_language_standard_flags = Context.strip_language_standard_flags
    context.make_out_path = lambda: "/tmp/out"
    context.make_target_out = lambda: "/tmp/out"
    context.patch_linux_binary_artifacts = lambda **kwargs: []
    context.make_artifacts_list = lambda config, decorated_target: []

    task = SimpleNamespace(
        name="demo",
        version_template=None,
        templates=None,
        type_unique="program",
    )
    config = golem_context.Configuration(type="program", no_defaults=no_defaults)
    config.type = "program"

    return context, task, config


def make_static_library_build_target_context(*, variant="release", no_defaults=False):
    context, task, config = make_build_target_context(
        variant=variant, no_defaults=no_defaults
    )
    context.is_shared = lambda: False
    context.is_static = lambda: True
    task.type_unique = "library"
    task.link = ["static"]
    task.link_unique = "static"
    config.type = ["library"]

    return context, task, config


def test_gather_build_arguments_applies_default_flags_per_target(monkeypatch):
    context, task, config = make_build_target_context(no_defaults=False)

    build_arguments = context.gather_build_arguments(
        task=task, targets_to_process=["demo"], config=config
    )

    assert "UNICODE" in build_arguments.defines
    assert "NDEBUG" in build_arguments.defines
    assert "/MACHINE:X64" in build_arguments.linkflags
    assert "/INCREMENTAL:NO" in build_arguments.linkflags
    assert "/MD" in build_arguments.cxxflags
    assert "/O2" in build_arguments.cxxflags
    assert build_arguments.env_defines == ["FROM_ENV"]
    assert build_arguments.env_cxxflags == ["/env-cxx"]


def test_gather_build_arguments_skips_default_flags_when_no_defaults_is_enabled(
    monkeypatch,
):
    context, task, config = make_build_target_context(no_defaults=True)

    build_arguments = context.gather_build_arguments(
        task=task, targets_to_process=["demo"], config=config
    )

    assert "UNICODE" not in build_arguments.defines
    assert "NDEBUG" not in build_arguments.defines
    assert "/MACHINE:X64" not in build_arguments.linkflags
    assert "/INCREMENTAL:NO" not in build_arguments.linkflags
    assert "/MD" not in build_arguments.cxxflags
    assert "/O2" not in build_arguments.cxxflags
    assert build_arguments.env_defines == ["FROM_ENV"]
    assert build_arguments.env_cxxflags == ["/env-cxx"]


def test_gather_build_arguments_applies_default_arflags_per_target(monkeypatch):
    context, task, config = make_static_library_build_target_context(no_defaults=False)

    build_arguments = context.gather_build_arguments(
        task=task, targets_to_process=["demo"], config=config
    )

    assert "/MACHINE:X64" in build_arguments.arflags
    assert "/INCREMENTAL:NO" in build_arguments.arflags


def test_gather_build_arguments_merges_config_arflags(monkeypatch):
    context, task, config = make_static_library_build_target_context(no_defaults=False)
    config.arflags = ["/custom-arflag"]

    build_arguments = context.gather_build_arguments(
        task=task, targets_to_process=["demo"], config=config
    )

    assert "/MACHINE:X64" in build_arguments.arflags
    assert "/INCREMENTAL:NO" in build_arguments.arflags
    assert "/custom-arflag" in build_arguments.arflags


def test_gather_build_arguments_skips_default_arflags_when_no_defaults_is_enabled(
    monkeypatch,
):
    context, task, config = make_static_library_build_target_context(no_defaults=True)
    config.arflags = ["/custom-arflag"]

    build_arguments = context.gather_build_arguments(
        task=task, targets_to_process=["demo"], config=config
    )

    assert "/MACHINE:X64" not in build_arguments.arflags
    assert "/INCREMENTAL:NO" not in build_arguments.arflags
    assert build_arguments.arflags == ["/custom-arflag"]


def stub_dependency_manager(
    monkeypatch,
    context,
    *,
    is_read_only=False,
    cache_root="/tmp/cache",
    source_path="/tmp/repo",
    installs=None,
):
    """Stands in for the real manager, so a fake dep needs no cache to resolve in."""
    context.cache_configuration = None
    cached_dep = SimpleNamespace(is_read_only=is_read_only, cache_root=cache_root)

    def install(dep, refresh=True, cached_resource=None):
        if installs is not None:
            installs.append(refresh)
        return SimpleNamespace(source_path=source_path)

    @contextmanager
    def lock_resource(cached_resource):
        """Held for the whole sub-invocation, which a stub has nothing to do about."""
        yield cache_root

    monkeypatch.setattr(
        golem_context,
        "get_dependency_manager",
        lambda cache_configuration: SimpleNamespace(
            get_cached_resource=lambda dep: cached_dep,
            install=install,
            lock_resource=lock_resource,
            read_fetched=lambda cached_resource: Fetched(),
        ),
    )


def test_run_dep_command_forwards_runtime_link_and_runtime_variant(monkeypatch):
    context = make_runtime_context(runtime_variant="release")
    context.resolved_overrides = "/tmp/overrides.json"
    context.get_dep_location = lambda dep: "/tmp/dep-export"
    context.get_dep_build_location = lambda dep: "/tmp/repo/build"
    context.make_requested_build_for = lambda dep: SimpleNamespace(id="deadbeef")
    context.get_resolve_directory = lambda: "/tmp/build/golem/resolve"
    context.context.options.previous_lock = ""
    context.get_only_update_dependencies_regex = lambda: "json"
    # Where this project wrote what its consumers selected out of the dependency.
    context.write_dep_selections = (
        lambda dep: "/tmp/build/golem/selections/deadbeef.json"
    )
    # The cache options forwarded to the dependency sub-build are the flags the
    # settings spell, so the sub-build reaches the same caches with the same layout.
    project_dir = absolute_path("tmp", "project")
    cache_dir = absolute_path("tmp", "cache")
    context.settings = get_settings(
        project_dir=project_dir,
        options=SimpleNamespace(
            cache_directory=cache_dir,
            cache_minimization_enabled="off",
            cache_minimization_length=12,
            additional_cache_directory=["shared=github"],
        ),
    )

    dep = SimpleNamespace(
        name="demo",
        get_display_name=lambda: "demo",
        version="1.0.0",
        runtime_link=None,
        runtime_variant=None,
        link=None,
        variant=None,
        shallow=False,
        resolved=DependencyResolution(
            locator="https://host/demo.git",
            version=ResolvedVersion(reference="1.0.0", revision="cafebabe"),
        ),
        imports=["demo"],
        targets=[],
    )

    calls = []

    monkeypatch.setattr(golem_context.Logs, "info", lambda *args, **kwargs: None)
    monkeypatch.setattr(helpers, "make_golem_command", lambda command: [command])
    monkeypatch.setattr(
        helpers, "run_task", lambda args, cwd=None, stdout=None: calls.append(args)
    )
    stub_dependency_manager(monkeypatch, context)

    context.run_dep_command(dep=dep, command="resolve")

    assert "--runtime-link=shared" in calls[0]
    assert "--runtime-variant=release" in calls[0]
    assert "--runtime=shared" not in calls[0]
    # Every dependency gets it, whether shallow or not.
    assert "--resolved-reference=1.0.0" in calls[0]
    # A resolve stands in a scratch of the root's, named by the ask's id, reads
    # what this project hands down there, and exports nothing: --export is a
    # switch for the build, carried along with the options configure persists.
    # Joined the way the code joins it, since the separator is the platform's.
    assert (
        "--build-dir={}".format(os.path.join("/tmp/build/golem/resolve", "deadbeef"))
        in calls[0]
    )
    pending_lock_path = os.path.join(
        "/tmp/build/golem/resolve",
        "deadbeef",
        "golem",
        "resolution",
        "golemfile.lock.pending",
    )
    assert "--pending-lock={}".format(pending_lock_path) in calls[0]
    # What to keep from the previous lock is worked out by every resolve of the tree.
    previous_lock_path = os.path.join(
        "/tmp/build/golem/resolve", "golemfile.lock.previous"
    )
    assert "--only-update-dependencies-regex=json" in calls[0]
    assert "--previous-lock={}".format(previous_lock_path) in calls[0]
    assert "--selections=/tmp/build/golem/selections/deadbeef.json" in calls[0]
    assert "--export" in calls[0]
    assert not any(arg.startswith("--export=") for arg in calls[0])
    assert not any(arg.startswith("--resolved-dependencies") for arg in calls[0])
    assert not any(arg.startswith("--global-dependencies") for arg in calls[0])
    # Path minimization settings are forwarded to the dependency sub-build so it
    # resolves cache paths with the same layout as the parent.
    assert "--cache-directory={}".format(cache_dir) in calls[0]
    assert "--cache-minimization-enabled=off" in calls[0]
    assert "--cache-minimization-length=12" in calls[0]
    # A relative cache directory is forwarded absolute: the sub-build runs
    # elsewhere and would otherwise resolve it against its own directory.
    assert (
        "--additional-cache-directory={}=github".format(
            os.path.join(project_dir, "shared")
        )
        in calls[0]
    )


def test_a_miss_refuses_a_read_only_cache_location(monkeypatch):
    # A build writes into the dependency's cache root, so a miss on a location
    # that forbids writing is refused before anything runs. A resolve writes
    # nothing there and is not refused.
    context = make_runtime_context(runtime_variant="release")
    context.deps_resolve = False
    context.get_dep_cached_resource = lambda dep: SimpleNamespace(
        is_read_only=True, cache_root="/shared/cache"
    )
    context.read_dep_export_manifest = lambda dep: None
    context.find_what_the_manifest_is_missing = lambda dep, manifest: "everything"
    context.get_dep_include_location = lambda dep: "/nowhere/include"
    monkeypatch.setattr(golem_context.Logs, "warn", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        helpers,
        "run_task",
        lambda *args, **kwargs: pytest.fail("ran a command from a read-only cache"),
    )
    dep = SimpleNamespace(
        name="demo",
        get_display_name=lambda: "demo",
        resolve=lambda: None,
        resolved=DependencyResolution(kind="git"),
        imports=[],
        targets=[],
        link=[],
        runtime_link=[],
        runtime_variant=[],
        variant=[],
        version_regex="",
        requested_location=lambda: "git+https://github.com/example/demo.git#^1.0.0",
    )

    with pytest.raises(RuntimeError, match="read-only cache location /shared/cache"):
        context.dep_command(config=None, dep=dep, command="build")


def make_dep_for_a_build():
    """Make the least a dependency needs to reach dep_command's build branch."""
    dep = SimpleNamespace(
        name="demo",
        get_display_name=lambda: "demo",
        resolve=lambda: None,
        resolved=DependencyResolution(kind="git"),
        imports=[],
        targets=[],
        link=[],
        runtime_link=[],
        runtime_variant=[],
        variant=[],
        version_regex="",
        requested_location=lambda: "git+https://github.com/example/demo.git#^1.0.0",
    )
    # The selection Dependency.list_selections makes for a declaration, one of
    # what it imports and the targets it names.
    dep.list_selections = lambda: export_selection_record.ExportSelectionRecord(
        selections=(
            export_selection.ExportSelection(
                imports=tuple(dep.imports), targets=tuple(dep.targets)
            ),
        )
    )
    return dep


def run_dep_command_for_a_build(monkeypatch, answers):
    """Run dep_command over the gaps given, and return what it built."""
    context = make_runtime_context(runtime_variant="release")
    stub_dependency_manager(monkeypatch, context)
    monkeypatch.setattr(golem_context.Logs, "warn", lambda *args, **kwargs: None)

    remaining = list(answers)
    context.read_build_readiness = lambda dep, command: remaining.pop(0)
    context.get_dep_build_location = lambda dep: "/tmp/built"
    context.write_resolution_record = lambda dep, path: None
    context.use_dep = lambda config, dep: None

    built = []
    context.run_dep_command = lambda dep, command: built.append(command)

    context.dep_command(config=None, dep=make_dep_for_a_build(), command="build")

    return built, remaining


@pytest.mark.parametrize("missing", [None, "/tmp/built/exports/demo.json"])
def test_using_a_dependency_never_builds_it(monkeypatch, missing):
    context = make_runtime_context(runtime_variant="release")
    stub_dependency_manager(monkeypatch, context)
    context.read_build_readiness = lambda dep, command: golem_context.BuildReadiness(
        missing=missing, needs_building=command == "build"
    )
    used, built = [], []
    context.use_dep = lambda config, dep: used.append(dep.name)
    context.run_dep_command = lambda dep, command: built.append(command)
    # A real dependency, because its options could hide the method.
    dep = declare_clock()

    if missing is None:
        dep.use_export(context, None)
        assert used == [dep.name]
    else:
        with pytest.raises(RuntimeError, match="Can't find"):
            dep.use_export(context, None)
        assert used == []
    assert built == []


def test_walking_one_dependency_three_times_builds_it_once(monkeypatch):
    # A build command walks its dependencies once per configuration it holds, so
    # a second invocation under the walk would write the same files.
    context = make_runtime_context(runtime_variant="release")
    stub_dependency_manager(monkeypatch, context)
    monkeypatch.setattr(golem_context.Logs, "warn", lambda *args, **kwargs: None)
    context.read_build_readiness = lambda dep, command: golem_context.BuildReadiness(
        needs_building=True, missing_artifacts=["libdemo.a"]
    )
    context.get_dep_build_location = lambda dep: "/tmp/built"
    context.write_resolution_record = lambda dep, path: None
    context.use_dep = lambda config, dep: None
    built = []
    context.run_dep_command = lambda dep, command: built.append(command)

    for _ in range(3):
        context.dep_command(config=None, dep=make_dep_for_a_build(), command="build")

    assert built == ["build"]


def test_a_build_runs_again_for_a_selection_it_did_not_cover(monkeypatch):
    # The walk alone, with no root-driven pass to build the union first. The root's
    # golemfile can name an import the lock was resolved without, therefore the walk
    # selects what no build covered.
    context = make_runtime_context(runtime_variant="release")
    stub_dependency_manager(monkeypatch, context)
    monkeypatch.setattr(golem_context.Logs, "warn", lambda *args, **kwargs: None)
    context.read_build_readiness = lambda dep, command: golem_context.BuildReadiness(
        needs_building=True
    )
    context.get_dep_build_location = lambda dep: "/tmp/built"
    context.write_resolution_record = lambda dep, path: None
    context.use_dep = lambda config, dep: None
    built = []
    context.run_dep_command = lambda dep, command: built.append(command)

    for targets in (["tools"], ["samples"], ["tools"]):
        dep = make_dep_for_a_build()
        dep.targets = targets
        context.dep_command(config=None, dep=dep, command="build")

    # The third repeats the first, which the first build covered.
    assert built == ["build", "build"]


def test_a_build_already_done_once_the_root_is_locked_is_not_run(monkeypatch):
    # Another golem built what this one waited for. The gap that sent it to wait
    # is filled by the time it gets the lock, so there is nothing left to run.
    built, remaining = run_dep_command_for_a_build(
        monkeypatch,
        [
            golem_context.BuildReadiness(
                needs_building=True, missing_artifacts=["libdemo.a"]
            ),
            golem_context.BuildReadiness(needs_building=False),
        ],
    )

    assert built == []
    assert remaining == []


def test_a_build_still_missing_once_the_root_is_locked_is_run(monkeypatch):
    built, remaining = run_dep_command_for_a_build(
        monkeypatch,
        [
            golem_context.BuildReadiness(needs_building=True),
            golem_context.BuildReadiness(needs_building=True),
        ],
    )

    assert built == ["build"]
    assert remaining == []


def test_run_dep_command_refreshes_the_repository_only_when_building(monkeypatch):
    # Building dirties the dependency's working tree, so its source is cleaned and
    # reset first; resolving reads what is already there.
    monkeypatch.setattr(golem_context.Logs, "info", lambda *args, **kwargs: None)
    monkeypatch.setattr(helpers, "make_golem_command", lambda command: [command])
    monkeypatch.setattr(helpers, "run_task", lambda args, cwd=None, stdout=None: None)

    refreshed = []
    for command in ("resolve", "build"):
        context = make_runtime_context(runtime_variant="release")
        context.resolved_overrides = "/tmp/overrides.json"
        context.get_dep_location = lambda dep: "/tmp/dep-export"
        context.get_dep_build_location = lambda dep: "/tmp/repo/build"
        context.make_requested_build_for = lambda dep: SimpleNamespace(id="deadbeef")
        context.get_resolve_directory = lambda: "/tmp/resolve"
        context.get_only_update_dependencies_regex = lambda: ""
        context.write_dep_selections = lambda dep: "/tmp/selections/deadbeef.json"
        context.settings = get_settings(
            project_dir=absolute_path("tmp", "project"),
            options=SimpleNamespace(cache_directory=absolute_path("tmp", "cache")),
        )
        stub_dependency_manager(monkeypatch, context, installs=refreshed)

        context.run_dep_command(
            dep=SimpleNamespace(
                name="demo",
                get_display_name=lambda: "demo",
                version="1.0.0",
                runtime_link=None,
                runtime_variant=None,
                link=None,
                variant=None,
                shallow=False,
                resolved=DependencyResolution(
                    version=ResolvedVersion(reference="1.0.0", revision="cafebabe")
                ),
                imports=["demo"],
                targets=[],
            ),
            command=command,
        )

    assert refreshed == [False, True]


def make_repository_context(
    project_dir, *, deps_resolve=True, no_cookbooks_fetch=False
):
    context = Context.__new__(Context)
    context.project = SimpleNamespace()
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            project_dir=str(project_dir),
            no_cookbooks_fetch=no_cookbooks_fetch,
            cache_resolution_policy="strict",
            cache_minimization_enabled="",
            cache_minimization_length=0,
        )
    )
    context.deps_resolve = deps_resolve
    # Built lazily by Context.get_settings(), which __init__ would have reset.
    context.settings = None
    # Cache settings now live on the CacheConfiguration the CacheManager is built from
    # (default: path-minimization enabled). Tests that need a different layout or
    # specific cache locations override context.cache_configuration explicitly.
    context.cache_configuration = make_cache_configuration()
    return context


def test_directory_dependency_is_detected_as_non_git(tmp_path):
    directory = tmp_path / "recipes"
    directory.mkdir()

    dependency = Dependency(directory=directory.resolve().as_uri())

    dependency.update_source(str(tmp_path))

    assert dependency.resolved.kind == "directory"
    assert detect_kind(Locator(dependency.directory)) == "directory"


def test_detect_ignores_local_git_directory(tmp_path):
    repository_dir = tmp_path / "recipes"
    git_dir = repository_dir / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    dependency = Dependency(repository=repository_dir.resolve().as_uri())

    assert detect_kind(Locator(dependency.repository)) == "git"
    assert Locator(dependency.repository).get_local_path() == str(repository_dir)


def test_a_dependency_location_resolves_to_the_kind_it_spells(tmp_path):
    lib_dir = tmp_path / "mylib"
    lib_dir.mkdir()

    detected = Dependency(location="mylib")
    detected.update_source(str(tmp_path))
    assert detected.resolved.locator == lib_dir.resolve().as_uri()
    assert detected.resolved.kind == "directory"
    # Kept as it was written; reading it settled what it means.
    assert detected.location == "mylib"

    # The override that changes an answer is the other way round: a checkout git
    # would clone, asked for as a directory to copy instead. `git+` cannot turn
    # `mylib` into a repository, so it refuses it rather than mislabelling it.
    checkout = tmp_path / "myrepo"
    (checkout / ".git").mkdir(parents=True)
    (checkout / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    copied = Dependency(location="directory+myrepo")
    copied.update_source(str(tmp_path))
    assert copied.resolved.locator == checkout.resolve().as_uri()
    assert copied.resolved.kind == "directory"

    cloned = Dependency(location="git+myrepo")
    cloned.update_source(str(tmp_path))
    assert cloned.resolved.locator == checkout.resolve().as_uri()
    assert cloned.resolved.kind == "git"
    assert cloned.directory == ""


@pytest.mark.parametrize(
    "sources",
    [
        {"location": "./mylib", "repository": "https://host/r.git"},
        {"location": "./mylib", "directory": "./mylib"},
        {"repository": "https://host/r.git", "directory": "./mylib"},
        {
            "location": "./mylib",
            "repository": "https://host/r.git",
            "directory": "./mylib",
        },
    ],
)
def test_a_dependency_declares_exactly_one_source(sources):
    with pytest.raises(ValueError, match="declares several sources"):
        Dependency(name="mylib", **sources)


def test_a_dependency_may_declare_no_source_yet():
    # unserialize_from_json builds an empty one before filling it in.
    assert Dependency().get_source_location() == ""


def test_several_sources_are_refused_when_read_from_a_configuration(tmp_path):
    # read_json writes the members straight in, so __init__ never sees them.
    override = Dependency.unserialize_from_json(
        {"repository": "https://host/r.git", "directory": "./mylib"}
    )

    with pytest.raises(ValueError, match="declares several sources"):
        override.update_source(str(tmp_path))


def test_get_cookbook_locations_normalizes_local_paths(monkeypatch, tmp_path):
    context = make_repository_context(project_dir=tmp_path)
    recipes_dir = tmp_path / "recipes"
    recipes_dir.mkdir()

    monkeypatch.setenv("GOLEM_COOKBOOKS_LOCATIONS", "recipes")

    cookbooks = context.get_settings().get("GOLEM_COOKBOOKS_LOCATIONS")

    assert [cookbook.locator for cookbook in cookbooks] == [
        Locator(recipes_dir.resolve().as_uri())
    ]


def test_get_overlay_locations_normalizes_local_paths(monkeypatch, tmp_path):
    context = make_repository_context(project_dir=tmp_path)
    overrides_dir = tmp_path / "overrides"
    overrides_dir.mkdir()

    monkeypatch.setenv("GOLEM_OVERLAYS_LOCATIONS", "overrides")

    overlays = context.get_settings().get("GOLEM_OVERLAYS_LOCATIONS")

    assert [overlay.locator for overlay in overlays] == [
        Locator(overrides_dir.resolve().as_uri())
    ]


def test_normalize_repository_url_percent_encodes_local_paths(tmp_path):
    project_dir = tmp_path / "project dir"
    recipes_dir = project_dir / "recipes #1"
    recipes_dir.mkdir(parents=True)

    repository = RequestedSource.parse("recipes #1", str(project_dir)).locator

    assert repository == Locator(recipes_dir.resolve().as_uri())
    assert repository.get_local_path() == str(recipes_dir.resolve())


def test_run_command_uses_subprocess_without_shell_on_windows(monkeypatch):
    context = make_runtime_context()
    captured = {}

    def fake_call(command, cwd=None, shell=False, env=None):
        captured["command"] = command
        captured["cwd"] = cwd
        captured["shell"] = shell
        captured["env"] = env
        return 0

    monkeypatch.setattr(golem_context.subprocess, "call", fake_call)

    result = context.run_command(
        ["git", "status"], cwd="C:/tmp/project", env={"GOLEM_FLAG": "1"}
    )

    assert result is None
    assert captured["command"] == ["git", "status"]
    assert captured["cwd"] == "C:/tmp/project"
    assert captured["shell"] is False
    assert captured["env"]["GOLEM_FLAG"] == "1"


def test_run_command_with_msvisualcpp_uses_cmd_wrapper_without_shell(monkeypatch):
    context = make_runtime_context()
    captured = {}

    monkeypatch.setattr(context, "vswhere_get_installation_path", lambda: "C:\\VS Path")

    def fake_call(command, cwd=None, shell=False, env=None):
        captured["command"] = command
        captured["cwd"] = cwd
        captured["shell"] = shell
        return 0

    monkeypatch.setattr(golem_context.subprocess, "call", fake_call)

    result = context.run_command_with_msvisualcpp(
        ["cl.exe", "/nologo"], cwd="C:/tmp/project"
    )

    assert result is None
    assert captured["command"][:4] == ["cmd", "/d", "/s", "/c"]
    assert captured["cwd"] == "C:/tmp/project"
    assert captured["shell"] is False
    # amd64, not x64: vcvarsall takes the second member of waf's pair.
    assert captured["command"][4].startswith(
        'call "C:\\VS Path\\VC\\Auxiliary\\Build\\vcvarsall.bat" amd64'
    )
    assert "&& cl.exe /nologo" in captured["command"][4]


# -- overrides: the precedence and the memo Context still owns ---------------


def make_overrides_context(tmp_path, monkeypatch, is_root=True):
    project_dir = tmp_path / "project"
    project_dir.mkdir(exist_ok=True)
    context = make_repository_context(project_dir=project_dir, deps_resolve=False)
    context.resolved_overrides = ""
    context.is_root_project = lambda: is_root
    monkeypatch.setattr(
        context, "make_build_path", lambda path: str(tmp_path / "build" / path)
    )
    return context, project_dir


def test_an_explicit_configuration_stands_in_for_the_overlays(monkeypatch, tmp_path):
    context, project_dir = make_overrides_context(tmp_path, monkeypatch)
    (project_dir / "explicit.json").write_text(
        json.dumps([{"repository": "https://host/fmt.git", "version": "^10.0.0"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("GOLEM_OVERRIDES_CONFIGURATION", "explicit.json")
    # Never consulted: the explicit file wins outright.
    monkeypatch.setenv(
        "GOLEM_OVERLAYS_LOCATIONS", "directory+{}".format(tmp_path / "unused")
    )

    overrides = context.load_overrides_configuration()

    assert [override.repository for override in overrides] == ["https://host/fmt.git"]


def test_a_relative_override_starts_from_the_root_project(monkeypatch, tmp_path):
    # The file is not in the project, and a dependency reads what the root hands down.
    root, project_dir = make_overrides_context(tmp_path, monkeypatch)
    (project_dir / "mylib").mkdir()
    path = tmp_path / "shared" / "overrides.json"
    path.parent.mkdir()
    path.write_text(json.dumps([{"location": "mylib"}]), encoding="utf-8")
    monkeypatch.setenv("GOLEM_OVERRIDES_CONFIGURATION", str(path))

    (in_root,) = root.load_overrides_configuration()

    dependency, _ = make_overrides_context(tmp_path, monkeypatch, is_root=False)
    dependency.get_project_dir = lambda: str(tmp_path / "elsewhere")
    monkeypatch.setenv("GOLEM_OVERRIDES_CONFIGURATION", root.resolved_overrides)
    (in_dependency,) = dependency.load_overrides_configuration()

    expected = (project_dir / "mylib").resolve().as_uri()
    assert in_root.get_source_location() == expected
    assert in_dependency.get_source_location() == expected
    assert dependency.resolved_overrides == root.resolved_overrides


def test_the_resolved_overrides_path_is_worked_out_once(monkeypatch, tmp_path):
    # Sub-builds are handed this memo, so it must survive being read again.
    context, project_dir = make_overrides_context(tmp_path, monkeypatch)
    (project_dir / "explicit.json").write_text("[]", encoding="utf-8")
    monkeypatch.setenv("GOLEM_OVERRIDES_CONFIGURATION", "explicit.json")

    context.load_overrides_configuration()
    resolved = context.resolved_overrides
    assert resolved == str(tmp_path / "build" / "overrides.json")

    monkeypatch.delenv("GOLEM_OVERRIDES_CONFIGURATION")
    context.load_overrides_configuration()

    assert context.resolved_overrides == resolved


def test_no_overrides_configured_at_all_resolves_to_nothing(monkeypatch, tmp_path):
    context, _ = make_overrides_context(tmp_path, monkeypatch)
    monkeypatch.delenv("GOLEM_OVERRIDES_CONFIGURATION", raising=False)
    monkeypatch.delenv("GOLEM_OVERLAYS_LOCATIONS", raising=False)

    assert context.load_overrides_configuration() is None


def test_make_basic_dependency_repo_path_uses_the_cache_key_with_branch(tmp_path):
    context = make_repository_context(project_dir=tmp_path)
    context.cache_configuration = make_cache_configuration(
        CacheDirectory("/cache", is_read_only=False), minimization_enabled=False
    )

    requested = RequestedSource.for_repository(
        "https://github.com/GolemCpp/recipes.git", version="main"
    )

    manager = get_cookbook_manager(context.cache_configuration)
    repo_path = manager.resolve_cached_resource(manager.get_cookbook(requested)).path

    assert repo_path == os.path.join(
        "/cache",
        COOKBOOKS_SUBDIR,
        get_cookbook_manager(context.cache_configuration).cache_key_for(
            manager.get_cookbook(requested)
        ),
    )


def test_cache_minimization_length_and_toggle_resolution(tmp_path):
    options = SimpleNamespace(
        cache_minimization_enabled="", cache_minimization_length=0
    )
    settings = get_settings(options=options, project_dir=str(tmp_path))

    # Defaults: enabled, length 8.
    assert settings.get("GOLEM_CACHE_MINIMIZATION_ENABLED") is True
    assert settings.get("GOLEM_CACHE_MINIMIZATION_LENGTH") == 8

    options.cache_minimization_length = 16
    assert settings.get("GOLEM_CACHE_MINIMIZATION_LENGTH") == 16

    options.cache_minimization_enabled = "off"
    assert settings.get("GOLEM_CACHE_MINIMIZATION_ENABLED") is False


def test_make_dependency_path_uses_shared_resource_location(tmp_path):
    context = make_repository_context(project_dir=tmp_path)
    cache_dir = CacheDirectory(str(tmp_path / "cache"), is_read_only=False)
    context.cache_configuration = make_cache_configuration(cache_dir)

    dep = Dependency(
        repository="https://github.com/nlohmann/json.git", version="^3.0.0"
    )
    resolved_dependency(dep, revision="1234567890abcdef")
    # Primed the way configure does, so the path comes from that resolution.
    get_dependency_manager(context.cache_configuration).update_cached_resource(dep)

    assert context.make_dependency_path(dep, "artifact") == os.path.join(
        get_dependency_manager(context.cache_configuration)
        .resolve_cached_resource(dep)
        .path,
        "artifact",
    )


def test_dependency_resolves_its_cached_resource_on_first_use(tmp_path):
    # A dependency restored from a dependencies.json comes back without a cached
    # resource: it resolves its own on first use rather than needing a caller to
    # prime it.
    context = make_repository_context(project_dir=tmp_path)
    cache_dir = CacheDirectory(str(tmp_path / "cache"), is_read_only=False)
    context.cache_configuration = make_cache_configuration(cache_dir)

    dep = Dependency.unserialize_from_json(
        {
            "name": "json",
            "repository": "https://github.com/nlohmann/json.git",
            "resolved": {
                "locator": "https://host/json.git",
                "kind": "git",
                "version": {"reference": "3.11.3", "revision": "1234567890abcdef"},
            },
        }
    )
    assert dep.cached_resource is None

    location = context.get_dep_location(dep)

    assert (
        location
        == get_dependency_manager(context.cache_configuration)
        .resolve_cached_resource(dep)
        .path
    )
    # Resolved once and kept: the same cached resource answers every later path.
    assert dep.cached_resource.path == location
    assert context.get_dep_cached_resource(dep) is dep.cached_resource


def test_a_dependency_source_prefers_the_commit_whole():
    # Whole, not abbreviated: git is handed this as it is, and cutting it down to
    # fit a directory name is resource_manager.make_revision_part's job.
    dep = Dependency(repository="https://host/json.git")
    resolved_dependency(dep, reference="3.11.3", revision="1234567890abcdef")
    assert ResourceManager.source_for(dep).resolved.revision == "1234567890abcdef"

    # Keyed on the commit, which is what the kind's Pinning names -- not the
    # Source's rule.
    assert DependencyManager.cache_key_for(dep).endswith(
        safe_part.VERSION_SEPARATOR + make_revision_part("1234567890abcdef")
    )


def test_create_artifact_records_the_resolved_reference_hint():
    context = Context.__new__(Context)
    context.context = SimpleNamespace(
        options=SimpleNamespace(resolved_reference="v1.3.2")
    )
    context.load_git_remote_origin_url = lambda: "https://host/zlib.git"
    context.version = Version()
    context.version.gitlong = "v1.3.2-4-gda607da-d"
    context.version.githash = "da607da"

    artifact = context.create_artifact(path="libz.a", location="", type="library")

    assert artifact.resolved == ResolvedVersion(reference="v1.3.2", revision="da607da")


def test_create_artifact_records_the_git_description_without_a_hint():
    context = Context.__new__(Context)
    context.context = SimpleNamespace(options=SimpleNamespace())
    context.load_git_remote_origin_url = lambda: "https://host/zlib.git"
    context.version = Version()
    context.version.gitlong = "v1.3.2-4-gda607da-d"
    context.version.githash = "da607da"

    artifact = context.create_artifact(path="libz.a", location="", type="library")

    assert artifact.resolved.reference == "v1.3.2-4-gda607da-d"


def test_a_build_script_may_reach_a_remote(tmp_path):
    # What a project runs for itself is not golem fetching a resource, so a
    # script may use git the way it likes even during a build.
    context = Context.__new__(Context)
    context.make_out_path = lambda: str(tmp_path / "bin")
    observed = []

    context.run_build_script(lambda ctx: observed.append((ctx, network.is_allowed())))

    assert observed == [(context, True)]
    assert network.is_allowed() is False


def test_a_build_script_copies_its_artifacts_into_the_out_directory(tmp_path):
    out_path = tmp_path / "bin"
    artifact = tmp_path / "libz.a"
    artifact.write_text("library", encoding="utf-8")

    context = Context.__new__(Context)
    context.make_out_path = lambda: str(out_path)

    context.run_build_script(
        lambda ctx: helpers.copy_file(str(artifact), ctx.make_out_path())
    )

    assert (out_path / "libz.a").read_text(encoding="utf-8") == "library"


def test_a_build_script_keeps_what_the_out_directory_contains(tmp_path):
    # A project can declare several scripts, and they share the directory.
    out_path = tmp_path / "bin"
    out_path.mkdir()
    (out_path / "libfirst.a").write_text("first", encoding="utf-8")

    context = Context.__new__(Context)
    context.make_out_path = lambda: str(out_path)

    context.run_build_script(lambda ctx: None)

    assert (out_path / "libfirst.a").read_text(encoding="utf-8") == "first"


# --- Which Visual Studio toolchain waf reaches for first -----------------


def test_a_request_narrows_the_search_to_that_architecture(monkeypatch):
    # An architecture Visual Studio cannot supply is an error, not something
    # to quietly fall back from. Every name kept builds i686.
    context = make_runtime_context(arch="i686")
    monkeypatch.setattr(target_platform, "host_arch", lambda: "x86_64")

    assert context.msvc_target_preference() == ["amd64_x86", "x86", "arm64_x86"]


def test_a_request_prefers_the_toolchain_hosted_on_this_machine(monkeypatch):
    # `arm64` is the ARM64-hosted toolchain and an x64 machine cannot run it.
    # Narrowing to it alone would refuse a cross build that Visual Studio ships
    # the tools for, so `amd64_arm64` leads.
    context = make_runtime_context(arch="aarch64")
    monkeypatch.setattr(target_platform, "host_arch", lambda: "x86_64")

    assert context.msvc_target_preference()[0] == "amd64_arm64"


def test_a_native_request_leads_with_wafs_bare_name(monkeypatch):
    # waf spells a native toolchain without a host half, so there is no
    # `amd64_amd64` to prefer over `x64`.
    context = make_runtime_context(arch="x86_64")
    monkeypatch.setattr(target_platform, "host_arch", lambda: "x86_64")

    assert context.msvc_target_preference()[0] == "x64"


def test_a_request_keeps_only_names_waf_lists_for_that_target():
    # The pairs are waf's, so a name is never composed that its detection does
    # not know how to run.
    context = make_runtime_context(arch="aarch64")

    assert set(context.msvc_target_preference()) <= set(
        name for name, _ in msvc.all_msvc_platforms
    )


def test_a_request_msvc_cannot_name_leaves_wafs_order_alone():
    # i386 has no Visual Studio toolchain at all. Nothing is narrowed here and
    # the compiler's own answer is what refuses the request later.
    context = make_runtime_context(arch="i386")

    assert set(name for name, _ in msvc.all_msvc_platforms) <= set(
        context.msvc_target_preference()
    )


def test_with_no_request_the_host_toolchain_comes_first(monkeypatch):
    # One installation ships several cross toolchains, and waf's own order is
    # fixed and begins at x64. An ARM64 machine with the x64 cross tools would
    # otherwise build x86_64 and truthfully report it.
    context = make_runtime_context(arch=None)
    monkeypatch.setattr(target_platform, "host_arch", lambda: "aarch64")

    assert context.msvc_target_preference()[0] == "arm64"


def test_with_no_request_nothing_is_dropped_from_wafs_order(monkeypatch):
    # A machine without its own toolchain installed still has to find one, so
    # the host is a preference and never a filter.
    context = make_runtime_context(arch=None)
    monkeypatch.setattr(target_platform, "host_arch", lambda: "aarch64")

    preference = context.msvc_target_preference()

    assert set(name for name, _ in msvc.all_msvc_platforms) <= set(preference)


def test_a_host_with_no_toolchain_name_leaves_wafs_order_alone(monkeypatch):
    context = make_runtime_context(arch=None)
    monkeypatch.setattr(target_platform, "host_arch", lambda: "riscv64-lp64d")

    assert context.msvc_target_preference() == [
        name for name, _ in msvc.all_msvc_platforms
    ]


def make_loading_context(project_dir):
    """A context that can load a project file, and nothing else."""
    context = Context.__new__(Context)
    context.project = None
    context.module = None
    context.context = SimpleNamespace(
        options=SimpleNamespace(project_dir=str(project_dir))
    )
    return context


def test_a_project_file_read_out_of_a_recipe_anchors_on_the_project(tmp_path):
    # A recipe's project file describes how to build the project directory, so
    # a relative source in it hangs off the project rather than off the cookbook
    # the file was read out of — which under inheritance is not even the
    # cookbook the recipe was found in.
    recipe = tmp_path / "cookbook" / "@json"
    recipe.mkdir(parents=True)
    (recipe / "golemfile.json").write_text(
        json.dumps({"dependencies": [{"name": "vendored", "directory": "third-party"}]})
    )

    project_dir = tmp_path / "source"
    project_dir.mkdir()

    context = make_loading_context(project_dir)
    context.load_project(str(recipe))

    # Compared as identities, since a locator is spelled as a URL and a path is
    # spelled differently on Windows.
    resolved = context.project.deps[0].resolved

    assert str(resolved.identity) == generate_id(str(project_dir / "third-party"))
    assert str(resolved.identity) != generate_id(str(recipe / "third-party"))


def make_defaults_context(*, declared, selects_nothing):
    """A context that can resolve its project's default exports."""
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    # Each export publishes a library of its own name, which is what an export
    # with no library and no headers is refused for.
    project.library(name="mylib")
    project.export(name="mylib")
    project.library(name="internal")
    project.export(name="internal")
    if declared is not None:
        project.default(exports=declared)
    context.project = project
    # A consumer selecting nothing is what the defaults answer, where a plain build
    # reaches the same functions with nobody selecting.
    context.selections = export_selection_record.ExportSelectionRecord(
        selections=((export_selection.ExportSelection(),) if selects_nothing else ())
    )
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            exports="", targets="", selections="", resolved_compiler=None
        )
    )
    return context


def test_the_defaults_are_every_export_when_the_project_declares_nothing():
    context = make_defaults_context(declared=None, selects_nothing=True)

    assert context.resolve_selected_exports() == ["mylib", "internal"]


def test_nothing_narrows_when_no_selection_is_empty():
    # A plain `golem build` is untouched by a declaration.
    context = make_defaults_context(declared=["mylib"], selects_nothing=False)

    assert context.resolve_selected_exports() == ["mylib", "internal"]


def test_an_empty_selection_resolves_to_the_declared_set():
    context = make_defaults_context(declared=["mylib"], selects_nothing=True)

    assert context.resolve_selected_exports() == ["mylib"]


def test_an_empty_selection_adds_the_defaults_to_what_another_selected():
    # Two consumers are one build, therefore the defaults answering one of them
    # are added to the export the other selected instead of standing in for it.
    context = make_defaults_context(declared=["mylib"], selects_nothing=True)
    context.selections = export_selection_record.ExportSelectionRecord(
        selections=(
            export_selection.ExportSelection(),
            export_selection.ExportSelection(imports=("internal",)),
        )
    )

    assert context.resolve_selected_exports() == ["mylib", "internal"]
    assert context.resolve_selected_targets() == ["mylib", "internal"]


def test_a_selected_import_alone_leaves_the_defaults_out():
    context = make_defaults_context(declared=["mylib"], selects_nothing=False)
    context.selections = export_selection_record.ExportSelectionRecord(
        selections=(export_selection.ExportSelection(imports=("internal",)),)
    )

    assert context.resolve_selected_exports() == ["internal"]


def test_both_passes_narrow_through_the_same_filter():
    # An export takes its targets from the definition of the same name, so a
    # selection the two passes disagreed on would publish what nobody built.
    context = make_defaults_context(declared=["mylib"], selects_nothing=True)

    assert context.resolve_selected_exports() == ["mylib"]
    assert context.resolve_selected_targets() == ["mylib"]


def make_manifest_context(*, declared=None):
    """A context whose project holds every shape an export comes in."""
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")

    # A definition with targets of its own, one without, and an export with no
    # definition at all -- the three the conf tree lays out differently.
    project.library(name="multi", targets=["alpha", "beta"])
    project.export(name="multi")
    project.library(name="plain")
    project.export(name="plain")
    project.export(name="headers", header_only=True)

    if declared is not None:
        project.default(exports=declared)

    project.normalize()
    context.project = project
    # The manifest is written on the export pass alone, which is when an export
    # borrows the targets of the library building it.
    context.context = SimpleNamespace(options=SimpleNamespace(export="/out"))
    return context


def test_an_export_is_named_against_the_targets_of_the_definition_building_it():
    manifest = make_manifest_context().make_export_manifest()

    assert manifest.exports["multi"] == ["alpha", "beta"]


def test_a_definition_declaring_no_target_is_named_against_itself():
    # What the conf tree does: `conf/<id>/plain/plain.json` is written for a
    # definition that declares no target of its own.
    manifest = make_manifest_context().make_export_manifest()

    assert manifest.exports["plain"] == ["plain"]


def test_an_export_no_library_builds_is_named_after_itself():
    # Its header-only library is implicit, and so is the one target that library
    # builds, which the export pass writes a configuration for.
    manifest = make_manifest_context().make_export_manifest()

    assert manifest.exports["headers"] == ["headers"]


def test_the_manifest_carries_the_declared_default_set():
    manifest = make_manifest_context(declared=["plain"]).make_export_manifest()

    assert manifest.default == ["plain"]


def test_the_default_set_is_empty_where_the_project_declares_none():
    # A transcript of the project file: every export answers, and the reader is
    # what knows that empty means all.
    manifest = make_manifest_context().make_export_manifest()

    assert manifest.default == []


BLOB_MANIFEST = ExportManifest(
    exports={
        "alpha": ["alpha"],
        "extra": ["extra"],
        # Its library is implicit and header-only, and normalisation is what
        # gives it the one target it is named after.
        "headers": ["headers"],
        "multi": ["one", "two"],
    },
    default=["alpha"],
)


def make_request_context():
    return Context.__new__(Context)


def test_an_import_resolves_to_the_targets_of_the_export_it_names():
    dep = Dependency(name="blob", imports="extra")

    assert make_request_context().make_target_requests(dep, BLOB_MANIFEST) == [
        ("extra", "extra")
    ]


def test_an_import_resolves_to_every_target_the_export_publishes():
    # An export is a group, so naming it is naming its members; a request holds
    # targets alone, and never a name standing for a group of them.
    dep = Dependency(name="blob", imports="multi")

    assert make_request_context().make_target_requests(dep, BLOB_MANIFEST) == [
        ("multi", "one"),
        ("multi", "two"),
    ]


def test_a_target_resolves_to_the_export_publishing_it():
    # The consumer names no import, so the export comes from the manifest --
    # which is what lets `name` be a label the dependency has never heard of.
    dep = Dependency(name="blob", targets=["extra"])

    assert make_request_context().make_target_requests(dep, BLOB_MANIFEST) == [
        ("extra", "extra")
    ]


def test_an_import_and_a_target_are_added_rather_than_one_narrowing_the_other():
    # Each means the same thing whether or not the other is written. An import
    # covers every target of its export, and a target covers itself.
    dep = Dependency(name="blob", imports="alpha", targets=["extra"])

    assert make_request_context().make_target_requests(dep, BLOB_MANIFEST) == [
        ("alpha", "alpha"),
        ("extra", "extra"),
    ]


def test_naming_neither_resolves_to_the_declared_defaults():
    dep = Dependency(name="blob")

    assert make_request_context().make_target_requests(dep, BLOB_MANIFEST) == [
        ("alpha", "alpha")
    ]


def test_naming_neither_resolves_to_every_export_where_none_are_declared():
    manifest = ExportManifest(exports={"alpha": ["alpha"], "extra": ["extra"]})

    assert make_request_context().make_target_requests(
        Dependency(name="blob"), manifest
    ) == [("alpha", "alpha"), ("extra", "extra")]


def refuse_the_request(dep, manifest):
    """Find what a manifest is missing of a declaration, and refuse it."""
    context = make_request_context()

    context.refuse_what_the_manifest_is_missing(
        dep, manifest, context.find_what_the_manifest_is_missing(dep, manifest)
    )


def test_an_import_the_dependency_does_not_export_is_refused_by_name():
    dep = Dependency(name="blob", imports="nope")

    with pytest.raises(RuntimeError) as refusal:
        refuse_the_request(dep, BLOB_MANIFEST)

    assert "blob" in str(refusal.value)
    assert "nope" in str(refusal.value)
    assert "alpha, extra, headers" in str(refusal.value)


def test_a_target_no_export_builds_is_refused_by_name():
    dep = Dependency(name="blob", targets=["nosuch"])

    with pytest.raises(RuntimeError) as refusal:
        refuse_the_request(dep, BLOB_MANIFEST)

    assert "nosuch" in str(refusal.value)
    assert "alpha, extra, headers" in str(refusal.value)


def test_no_manifest_sends_the_reader_to_a_resolve():
    with pytest.raises(RuntimeError) as refusal:
        refuse_the_request(Dependency(name="blob"), None)

    assert "golem resolve" in str(refusal.value)


def test_what_the_manifest_is_missing_is_found_without_refusing():
    # The caller running ahead of the sub-invocation reads the fault as nothing
    # being available: a directory dependency whose golemfile has gained an
    # export must not be refused by the manifest of its last build.
    context = make_request_context()

    assert context.find_what_the_manifest_is_missing(Dependency(name="blob"), None) == (
        "manifest",
        "blob",
    )
    assert context.find_what_the_manifest_is_missing(
        Dependency(name="blob", imports="nope"), BLOB_MANIFEST
    ) == ("import", "nope")
    assert context.find_what_the_manifest_is_missing(
        Dependency(name="blob", targets=["nosuch"]), BLOB_MANIFEST
    ) == ("target", "nosuch")


def test_a_manifest_holding_the_whole_request_is_missing_nothing():
    context = make_request_context()

    assert (
        context.find_what_the_manifest_is_missing(
            Dependency(name="blob", imports="alpha", targets=["extra"]), BLOB_MANIFEST
        )
        is None
    )


def test_the_selections_of_every_consumer_are_written_under_the_project(tmp_path):
    # One file per entry invoked, under the parent's own golem directory, since
    # the arrows are the parent's and two parents share the build they invoke.
    context = Context.__new__(Context)
    context.make_golem_path = lambda path: str(tmp_path / path)
    context.make_requested_build_for = lambda dep: SimpleNamespace(id="deadbeef")
    dep = Dependency(name="blob")
    dep.selections = export_selection_record.ExportSelectionRecord(
        selections=(
            export_selection.ExportSelection(imports=("alpha",)),
            export_selection.ExportSelection(),
        )
    )

    path = context.write_dep_selections(dep)

    assert path == str(tmp_path / "selections" / "deadbeef.json")
    assert export_selection_record.ExportSelectionRecord.read(path) == dep.selections


def test_no_module_index_is_promised_where_the_build_wrote_none(tmp_path):
    # Waf writes one from the modmap task of a target holding module interfaces
    # and deletes it where there is none, so a target declaring no module would
    # promise a file a consumer then waits for on every pass.
    context = Context.__new__(Context)

    assert context.find_module_index_artifacts(str(tmp_path / "bin" / "demo")) == []


def test_the_module_index_a_build_wrote_is_promised(tmp_path):
    context = Context.__new__(Context)
    (tmp_path / "bin").mkdir()
    written = tmp_path / "bin" / "demo.modules.json"
    written.write_text("{}", encoding="utf-8")

    assert context.find_module_index_artifacts(str(tmp_path / "bin" / "demo")) == [
        str(written)
    ]


def make_build_arguments(*, name, targets):
    """Assembled waf arguments for a definition declaring targets."""
    return SimpleNamespace(
        name=name,
        target=[os.path.join("out", target) for target in targets],
        config=SimpleNamespace(targets=targets, scripts=[]),
    )


def test_a_definition_building_several_targets_without_a_script_is_refused():
    # Waf takes one target per task generator, so the rest would be names golem
    # records and never builds, and a consumer would read a configuration
    # naming an artifact nobody made.
    context = Context.__new__(Context)
    build_arguments = make_build_arguments(name="multi", targets=["alpha", "beta"])

    with pytest.raises(RuntimeError) as refusal:
        context.refuse_several_targets_without_a_script(build_arguments)

    assert "multi" in str(refusal.value)
    assert "alpha, beta" in str(refusal.value)


def test_a_definition_building_one_target_is_handed_to_waf():
    context = Context.__new__(Context)

    assert (
        context.refuse_several_targets_without_a_script(
            make_build_arguments(name="one", targets=["alpha"])
        )
        is None
    )


def test_a_target_of_an_imported_export_is_requested_once():
    # The import expands to the same pair the target names, so the overlap
    # collapses rather than reading one configuration twice.
    dep = Dependency(name="blob", imports="alpha", targets=["alpha"])

    assert make_request_context().make_target_requests(dep, BLOB_MANIFEST) == [
        ("alpha", "alpha")
    ]


def test_one_target_of_an_imported_export_does_not_narrow_the_import():
    # The two halves are a union: what the import asks for is not reduced by a
    # target of it being named beside it.
    dep = Dependency(name="blob", imports="multi", targets=["one"])

    assert make_request_context().make_target_requests(dep, BLOB_MANIFEST) == [
        ("multi", "one"),
        ("multi", "two"),
    ]


def make_declared_dependency(name, locator, **kwargs):
    """A dependency resolved far enough to be told from another source."""
    dependency = Dependency(name=name, **kwargs)
    dependency.resolved = dependency.resolved.settle_locator(
        locator=locator, kind="directory"
    )
    return dependency


def make_project_context(*dependencies):
    """A context answering only what a project's dependencies are."""
    context = Context.__new__(Context)
    context.project = Project(project_dir="")
    context.project.deps = list(dependencies)
    return context


def test_a_transitive_dependency_of_a_source_nobody_declared_is_added():
    # The ordinary case: the project names a dependency, the dependency names
    # one of its own, and the project has to fetch and link it too.
    context = make_project_context(make_declared_dependency("a", "file:///a"))

    context.fold_transitive_dependencies(
        [make_declared_dependency("b", "file:///b", targets=["one"])]
    )

    added = context.project.deps[1]
    assert [dep.name for dep in context.project.deps] == ["a", "b"]
    assert added.targets == ["one"] and added.dynamically_added


def test_a_transitive_dependency_of_a_declared_source_is_folded_into_it():
    # The diamond: one entry, so one fetch, asking for what both wanted.
    declared = make_declared_dependency("a", "file:///a", targets=["one"])
    context = make_project_context(declared)

    context.fold_transitive_dependencies(
        [make_declared_dependency("their-a", "file:///a", targets=["two"])]
    )

    assert context.project.deps == [declared]
    assert declared.targets == ["one", "two"]


def test_two_declarations_naming_one_source_both_survive_a_fold():
    # What tells them apart is the local name each was given, so neither is a
    # duplicate of the other and a fold may not drop one.
    first = make_declared_dependency("lib", "file:///a", imports=["mylib"])
    second = make_declared_dependency("hdr", "file:///a", imports=["onlyheaders"])
    context = make_project_context(first, second)

    context.fold_transitive_dependencies(
        [make_declared_dependency("their-a", "file:///a", targets=["one"])]
    )

    assert context.project.deps == [first, second]
    assert second.imports == ["onlyheaders"] and second.targets == []


def test_a_fold_keeps_what_both_declarations_selected():
    kept = make_declared_dependency("a", "file:///a", imports=["x"], targets=["one"])

    Context.merge_dependency_requests(
        kept, make_declared_dependency("b", "file:///a", imports=["y"], targets=["two"])
    )

    assert kept.imports == ["x", "y"]
    assert kept.targets == ["one", "two"]


def test_folding_an_entry_selecting_nothing_keeps_what_the_other_selected():
    # A declaration naming nothing asks for the defaults, which add to what the
    # other named instead of clearing it: both consumers are served by one build.
    kept = make_declared_dependency("a", "file:///a", imports=["x"], targets=["one"])

    Context.merge_dependency_requests(kept, make_declared_dependency("b", "file:///a"))

    assert kept.imports == ["x"]
    assert kept.targets == ["one"]
    assert kept.has_an_empty_selection()


def test_a_fold_keeps_a_full_clone_over_a_shallow_one():
    kept = make_declared_dependency("a", "file:///a", shallow=True)

    Context.merge_dependency_requests(
        kept, make_declared_dependency("b", "file:///a", shallow=False)
    )

    assert kept.shallow is False


def test_a_target_declared_by_two_exports_is_refused():
    # `find_owning_export` answers the first export declaring a target, so two
    # of them make the parent pick by the order they were written in.
    with pytest.raises(RuntimeError) as refusal:
        Context.refuse_duplicates_among_targets(
            {"alpha": ["shared"], "extra": ["shared"]}
        )

    assert "shared" in str(refusal.value)


def test_a_target_declared_twice_by_one_export_is_refused():
    with pytest.raises(RuntimeError) as refusal:
        Context.refuse_duplicates_among_targets({"alpha": ["one", "one"]})

    assert "one" in str(refusal.value)


def test_a_target_named_after_its_own_task_is_not_a_duplicate():
    # A task naming no target is given one named after it, and the two live in
    # namespaces of their own.
    Context.refuse_duplicates_among_targets({"plain": ["plain"], "extra": ["extra"]})


def test_a_task_named_after_another_task_target_is_not_a_duplicate():
    # A task is a group of targets, so the two are asked for through options of
    # their own and a shared name means two things reached two ways.
    Context.refuse_duplicates_among_targets({"multi": ["alpha"], "other": ["multi"]})


def test_a_target_is_looked_up_among_targets_and_never_among_task_names():
    # Which option a name arrived in says where to look it up, and a search
    # reading task names first would answer the task and narrow nothing.
    context = make_selection_context(targets="multi")
    context.project.library(name="other", targets=["multi"])

    task = context.get_task_from_target("multi", context.project.definitions)

    assert task.name == "other"


def test_an_export_is_resolved_to_the_targets_it_publishes():
    # An export name never reaches a lookup: the request is resolved to targets
    # against the project, and only targets are looked up afterwards.
    context = make_selection_context(exports="multi")

    assert context.resolve_selected_targets() == ["alpha", "beta"]


def make_selection_context(*, exports="", targets="", selections=None):
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    project.library(name="multi", targets=["alpha", "beta"])
    project.export(name="multi")
    project.export(name="headers", header_only=True)
    project.normalize()
    context.project = project
    if selections is None:
        selections = (
            export_selection.ExportSelection(
                imports=tuple(exports.split(",")) if exports else (),
                targets=tuple(targets.split(",")) if targets else (),
            ),
        )
    context.selections = export_selection_record.ExportSelectionRecord(
        selections=selections
    )
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            exports="", targets="", export="", selections="", resolved_compiler=None
        )
    )
    return context


def test_the_exports_a_user_selected_add_to_what_the_consumers_selected():
    # `--exports` stands beside waf's own `--targets`, both the user's own, where
    # the record holds what the consumers of this build selected.
    context = make_selection_context(
        selections=(export_selection.ExportSelection(imports=("headers",)),)
    )
    context.context.options.exports = "multi"

    assert context.list_selected_exports() == ["multi", "headers"]


def test_the_targets_a_user_selected_add_to_what_the_consumers_selected():
    # `--targets` is the user's own, where the record holds what the consumers of
    # this build selected, and a build covers both.
    context = make_selection_context(
        selections=(export_selection.ExportSelection(targets=("alpha",)),)
    )
    context.context.options.targets = "beta"

    assert context.list_selected_targets() == ["beta", "alpha"]


def test_a_selected_export_resolves_to_itself():
    assert make_selection_context(exports="multi").resolve_selected_exports() == [
        "multi"
    ]


def test_a_selection_of_targets_alone_resolves_to_the_exports_publishing_them():
    assert make_selection_context(targets="beta").resolve_selected_exports() == [
        "multi"
    ]


def targets_to_process_by_task(context):
    """What each task of the build pass is narrowed to, keyed by task name."""
    return {
        task.name: targets
        for task, targets in context.get_tasks_and_targets_to_process(
            available_tasks=context.project.definitions
        )
    }


def test_an_export_carries_all_of_its_targets_to_the_pass():
    # An export asks for all of its targets, so naming a target of another one
    # beside it does not narrow this one.
    context = make_selection_context(exports="multi", targets="headers")

    assert targets_to_process_by_task(context) == {
        "multi": ["alpha", "beta"],
        "headers": ["headers"],
    }


def test_a_named_target_carries_itself_alone():
    context = make_selection_context(targets="alpha")

    assert targets_to_process_by_task(context) == {"multi": ["alpha"]}


def test_a_request_naming_nothing_carries_every_target():
    context = make_selection_context()

    assert targets_to_process_by_task(context) == {
        "multi": ["alpha", "beta"],
        "headers": ["headers"],
    }


def test_a_script_is_told_which_targets_to_build():
    context = make_selection_context(targets="alpha")
    context.script_building_config = SimpleNamespace(targets=["alpha", "beta"])

    assert context.get_targets_to_build() == ["alpha"]


def test_a_script_told_no_target_builds_them_all():
    context = make_selection_context(exports="multi")
    context.script_building_config = SimpleNamespace(targets=["alpha", "beta"])

    assert context.get_targets_to_build() == ["alpha", "beta"]


def test_asking_which_targets_to_build_outside_a_script_is_refused():
    context = make_selection_context()
    context.script_building_config = None

    with pytest.raises(RuntimeError) as refusal:
        context.get_targets_to_build()

    assert "no script is running" in str(refusal.value)


def make_view_context(*, exports, definitions=()):
    """A context whose project declares exports viewing libraries."""
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    for name, targets in definitions:
        project.library(name=name, targets=list(targets))
    for name, targets in exports:
        project.export(name=name, targets=list(targets))
    project.normalize()
    context.project = project
    context.context = SimpleNamespace(
        options=SimpleNamespace(exports="", targets="", export="")
    )
    return context


def test_an_export_with_no_library_may_name_its_implicit_target():
    # Its implicit library builds the one target the export is named after, so
    # naming it is a view of that library and not of nothing.
    context = make_view_context(exports=[("hdr", ["hdr"])])

    context.refuse_an_export_target_no_library_builds()


def test_an_export_declaring_a_target_its_library_never_builds_is_refused():
    # The implicit library builds that one target and no other.
    context = make_view_context(exports=[("hdr", ["other"])])

    with pytest.raises(RuntimeError) as refusal:
        context.refuse_an_export_target_no_library_builds()

    assert "hdr" in str(refusal.value)
    assert "other" in str(refusal.value)


def test_an_export_naming_a_target_its_library_does_not_build_is_refused():
    context = make_view_context(
        exports=[("lib", ["bb"])], definitions=[("lib", ["aa"])]
    )

    with pytest.raises(RuntimeError) as refusal:
        context.refuse_an_export_target_no_library_builds()

    assert "bb" in str(refusal.value)
    assert "aa" in str(refusal.value)


def test_an_export_may_narrow_its_library_targets():
    context = make_view_context(
        exports=[("lib", ["aa"])], definitions=[("lib", ["aa", "bb"])]
    )

    context.refuse_an_export_target_no_library_builds()


def test_an_export_naming_no_target_takes_its_library_targets():
    # Not a declaration, therefore nothing to check against the library.
    context = make_view_context(exports=[("lib", [])], definitions=[("lib", ["aa"])])

    context.refuse_an_export_target_no_library_builds()


def test_a_header_only_export_naming_no_target_is_not_refused():
    context = make_view_context(exports=[("hdr", [])])

    context.refuse_an_export_target_no_library_builds()


def test_an_export_with_no_library_and_no_headers_is_refused():
    # An export publishes what a library built, so one naming a library the
    # project does not declare publishes nothing.
    context = make_view_context(exports=[("lib", [])])

    with pytest.raises(RuntimeError) as refusal:
        context.refuse_an_export_with_no_declared_library()

    assert "lib" in str(refusal.value)


def test_a_header_only_export_needs_no_library():
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    project.export(name="hdr", header_only=True)
    context.project = project

    context.refuse_an_export_with_no_declared_library()


def test_an_export_with_a_library_is_kept():
    context = make_view_context(exports=[("lib", [])], definitions=[("lib", ["aa"])])

    context.refuse_an_export_with_no_declared_library()


def test_an_export_naming_a_program_is_refused():
    # `find_related_build_task` answers a definition of any kind, and a program
    # is not something an export can publish.
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    project.program(name="app")
    project.export(name="app")
    context.project = project

    with pytest.raises(RuntimeError) as refusal:
        context.find_exported_library(project.exports[0])

    assert "app" in str(refusal.value)
    assert "program" in str(refusal.value)


def test_an_export_naming_a_library_takes_it():
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    project.library(name="lib")
    project.export(name="lib")
    context.project = project

    assert context.find_exported_library(project.exports[0]).name == "lib"


def test_an_export_naming_no_declared_library_takes_the_implicit_one():
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    project.export(name="hdr", header_only=True)
    project.normalize()
    context.project = project

    library_definition = context.find_exported_library(project.exports[0])

    assert library_definition.implicit
    assert library_definition.header_only


def make_self_named_context(*, targets=""):
    """A context whose definition declares a target named after itself."""
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    project.library(name="multi", targets=["multi", "beta"])
    project.export(name="multi")
    project.normalize()
    context.project = project
    context.context = SimpleNamespace(
        options=SimpleNamespace(exports="", targets=targets, export="")
    )
    return context


def test_a_target_named_after_its_task_narrows_it():
    # Every name reaching here is a target now, so one equal to its task's name
    # is the task's implicit target and narrows like any other.
    context = make_self_named_context(targets="multi")

    assert context.get_tasks_from_targets(
        ["multi"], available_tasks=context.project.definitions
    ) == [(context.project.definitions[0], ["multi"])]


def test_every_target_of_a_task_is_carried_when_all_are_named():
    context = make_self_named_context()
    definitions = context.project.definitions

    assert context.get_tasks_from_targets(
        ["multi", "beta"], available_tasks=definitions
    ) == [(definitions[0], ["multi", "beta"])]


def make_use_context(*, exporting):
    """A context whose library builds a target not named after it."""
    context = Context.__new__(Context)
    project = Project(project_dir="/proj")
    project.library(name="mylib", targets=["renamed"])
    project.export(name="mylib")
    project.normalize()
    context.project = project
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            exports="", targets="", export="/out" if exporting else ""
        )
    )
    return context


def test_an_export_carries_its_library_targets_on_every_pass():
    # `use=` hands an export to the build pass, where borrowing was once gated
    # on --export, so a library whose target is not named after it was built
    # under the wrong name and failed to link.
    exported = make_use_context(exporting=True)
    building = make_use_context(exporting=False)
    export = building.project.exports[0]

    assert building.get_targets_from_task(export) == ["renamed"]
    assert exported.get_targets_from_task(exported.project.exports[0]) == ["renamed"]


def test_an_import_and_a_target_both_publish_their_exports():
    # Publishing only the named export loses the headers of the one a target
    # named, and the consumer fails to compile against it.
    context = make_selection_context(exports="multi", targets="headers")

    assert context.resolve_selected_exports() == ["multi", "headers"]


def make_dependency_context(*dependencies):
    """A context answering only which dependencies a project declares."""
    context = Context.__new__(Context)
    context.project = Project(project_dir="/proj")
    context.project.deps = list(dependencies)
    context.get_project_dir = lambda: "/proj"
    return context


def declare_dependency(**fields):
    dependency = Dependency(**fields)
    dependency.update_source("/proj", identity_allowed=True)
    return dependency


def make_lock_path_context(*, is_root):
    """A context answering only where its lock and its pending lock go."""
    context = Context.__new__(Context)
    context.get_project_dir = lambda: absolute_path("proj")
    context.make_golem_path = lambda path: os.path.join(
        absolute_path("proj", "build", "golem"), path
    )
    context.is_root_project = lambda: is_root
    return context


def test_the_root_lock_sits_at_the_project_root():
    context = make_lock_path_context(is_root=True)

    assert context.get_lock_path() == absolute_path("proj", "golemfile.lock")


def test_a_dependency_reads_the_lock_its_consumer_wrote_under_its_build_directory():
    # The project directory a dependency stands in is a cache resource, which
    # only a fetch writes to.
    context = make_lock_path_context(is_root=False)

    assert context.get_lock_path() == absolute_path(
        "proj", "build", "golem", "resolution", "golemfile.lock"
    )


def make_implying_context(project_dir, *dependencies):
    """A context that can imply a dependency from a reference."""
    context = make_dependency_context(*dependencies)
    context.project.project_dir = str(project_dir)
    context.project.origin_dir = str(project_dir)
    context.get_project_dir = lambda: str(project_dir)
    return context


def define(name, deps):
    definition = Definition(type="program", name=name, deps=deps)
    return definition


def test_a_reference_matching_no_declaration_declares_one(tmp_path):
    (tmp_path / "mylib").mkdir()
    context = make_implying_context(tmp_path)
    context.project.definitions = [define("app", ["./mylib"])]

    context.imply_dependencies_from_references()

    implied = context.project.deps[0]
    assert implied.implicit and implied.name == ""
    assert implied.location == "./mylib"


def test_one_entry_written_twice_is_gathered_once(tmp_path):
    # `gather_dependency_references` collapses identical strings, so the
    # matching below never sees the second one.
    (tmp_path / "mylib").mkdir()
    context = make_implying_context(tmp_path)
    definitions = [define("a", ["./mylib"]), define("b", ["./mylib"])]

    assert context.gather_dependency_references(definitions) == ["./mylib"]


def make_scoped_context(project_dir, *, is_root, selections=()):
    """
    A context whose project uses one dependency per kind of definition.

    - `for-library` is used by an exported library
    - `for-export` is only used by the export of that library
    - `for-program` is used by a program
    - `unused` is used by nothing
    """
    context = Context.__new__(Context)
    project = Project(project_dir=str(project_dir))
    for name, condition in (
        ("for-library", {"variant": "debug"}),
        ("for-export", {}),
        ("for-program", {"link": "static"}),
        ("unused", {"runtime_link": "static"}),
    ):
        project.dependency(name=name, repository="https://host/{}.git".format(name))
        if condition:
            project.deps[-1].when(**condition)
    library = project.library(name="mylib", deps=["for-library"])
    library.when(osystem="windows", defines=["W"])
    project.export(name="mylib", deps=["for-export"])
    program = project.program(name="mytest", deps=["for-program"])
    program.when(compiler="clang", defines=["C"])
    project.normalize()
    context.project = project
    context.is_root_project = lambda: is_root
    context.get_project_dir = lambda: str(project_dir)
    context.osname = lambda: "linux"
    context.compiler = lambda: "gcc"
    context.compiler_name = lambda: "gcc"
    context.get_arch = lambda: "x86_64"
    context.distribution = lambda: ""
    context.release = lambda: ""
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            exports="",
            targets="",
            selections="",
            variant="debug",
            link="shared",
            runtime_link="shared",
            runtime_variant="debug",
        )
    )
    context.selections = export_selection_record.ExportSelectionRecord(
        selections=selections
    )
    return context


def names_in_scope(context):
    return [dep.name for dep in context.list_dependencies_in_scope()]


def test_everything_the_root_declares_is_in_scope(tmp_path):
    context = make_scoped_context(tmp_path, is_root=True)

    assert names_in_scope(context) == [
        "for-library",
        "for-export",
        "for-program",
        "unused",
    ]
    assert context.list_condition_fields_in_scope() == [
        "compiler",
        "link",
        "osystem",
        "runtime_link",
        "variant",
    ]


def test_only_what_a_dependency_exports_is_in_scope(tmp_path):
    context = make_scoped_context(tmp_path, is_root=False)

    assert names_in_scope(context) == ["for-library", "for-export"]
    assert context.list_condition_fields_in_scope() == ["osystem", "variant"]


def test_a_dependency_stays_in_scope_when_its_version_is_overridden(tmp_path):
    # It is only written in `deps=`, with the version that the override replaces.
    context = make_scoped_context(tmp_path, is_root=False)
    url = "https://host/implied.git"
    context.project.library(name="other", deps=[url + "#^1.0.0"])
    context.project.normalize()
    context.imply_dependencies_from_references()
    override = Dependency(repository=url, version="2.0.0")
    override.update_source(str(tmp_path))
    before = context.list_dependencies_in_scope()

    overrides.apply_overrides([override], before)

    assert before[-1].implicit and before[-1].version == "2.0.0"
    assert context.list_dependencies_in_scope() == before


@pytest.mark.parametrize("is_root", [True, False])
def test_a_build_reaches_a_dependency_whose_version_is_overridden(tmp_path, is_root):
    context = make_scoped_context(tmp_path, is_root=is_root)
    url = "https://host/implied.git"
    library = context.project.library(name="other", deps=[url + "#^1.0.0"])
    context.project.normalize()
    context.imply_dependencies_from_references()
    override = Dependency(repository=url, version="2.0.0")
    override.update_source(str(tmp_path))
    overrides.apply_overrides([override], context.project.deps)
    reached = []

    context.recursively_apply_to_deps(library, lambda _, dep: reached.append(dep))

    assert [dep.version for dep in reached] == ["2.0.0"]


@pytest.mark.parametrize("is_root", [True, False])
def test_no_selection_narrows_the_scope(tmp_path, is_root):
    whole = names_in_scope(make_scoped_context(tmp_path, is_root=is_root))
    context = make_scoped_context(
        tmp_path,
        is_root=is_root,
        selections=(export_selection.ExportSelection(imports=("mylib",)),),
    )
    context.context.options.targets = "mylib"

    assert names_in_scope(context) == whole


def make_overridden_identity_context(tmp_path, monkeypatch):
    """
    Make a context whose only dependency is written as an identity, with an override
    written with the URL that the recipe gives.
    """
    url = "https://host/json.git"
    context = make_scoped_context(tmp_path, is_root=True)
    context.project.deps = []
    context.project.dependency(name="json", location="@json", version="^3.0.0")
    context.overrides_changes = []
    context.make_cookbooks_available = lambda: None
    context.cached_cookbooks = []
    recipe = SimpleNamespace(
        require_locators=lambda: None,
        locator_for=lambda identity: url,
        served_by=SimpleNamespace(cookbook=SimpleNamespace(cache_key="cookbook")),
    )
    monkeypatch.setattr(
        golem_context,
        "RecipeResolver",
        lambda cookbooks: SimpleNamespace(resolve=lambda identity, report: recipe),
    )
    monkeypatch.setattr(golem_context.Logs, "info", lambda message: None)
    monkeypatch.setattr(golem_context.Logs, "debug", lambda message: None)
    override = Dependency(repository=url, version="3.10.0")
    override.update_source(str(tmp_path))
    context.load_overrides_configuration = lambda: [override]
    return context


def test_a_resolve_overrides_a_dependency_written_as_an_identity(tmp_path, monkeypatch):
    context = make_overridden_identity_context(tmp_path, monkeypatch)
    context.load_pending_lock = Lock
    context.load_kept_lock = Lock
    context.forget_lock = lambda: None
    context.reuse_or_resolve_version = lambda dependency, kept_lock: None

    context.start_resolve()

    (entry,) = context.working_lock.entries.values()
    assert entry.request.location == "@json#3.10.0"
    assert entry.resolved.locator == "https://host/json.git"


def test_a_lock_is_read_with_the_override_of_an_identity(tmp_path, monkeypatch):
    context = make_overridden_identity_context(tmp_path, monkeypatch)
    lock_path = tmp_path / "golemfile.lock"
    lock_path.touch()
    context.lock = None
    context.get_lock_path = lambda: str(lock_path)
    request = RequestedBuild(
        location="@json#3.10.0",
        link="shared",
        runtime_link="shared",
        runtime_variant="debug",
        variant="debug",
    )
    locked = LockEntry(request=request, resolved=make_adopted_resolution("v3.10.0"))
    context.read_lock_for_this_context = lambda: Lock(entries={locked.id: locked})

    context.load_lock()

    (dependency,) = context.project.deps
    assert dependency.resolved.version.reference == "v3.10.0"


def test_a_resolve_reaches_every_dependency_in_scope_once(tmp_path):
    context = make_scoped_context(tmp_path, is_root=False)
    reached = []
    context.resolve_subtree = lambda dep: reached.append(dep.name)

    context.resolve_subtrees()

    assert reached == ["for-library", "for-export"]


def test_a_program_is_built_by_default_in_the_root_only(tmp_path):
    selections = (export_selection.ExportSelection(),)
    root = make_scoped_context(tmp_path, is_root=True, selections=selections)
    dependency = make_scoped_context(tmp_path, is_root=False, selections=selections)

    assert root.resolve_selected_targets() == ["mylib", "mytest"]
    assert dependency.resolve_selected_targets() == ["mylib"]


def test_a_configuration_file_is_in_scope(tmp_path):
    # Its content is merged into every definition, the libraries included.
    (tmp_path / "extra.json").write_text(
        json.dumps({"deps": ["unused"], "osystem": "linux", "arch": "x86_64"}),
        encoding="utf-8",
    )
    context = make_scoped_context(tmp_path, is_root=False)
    context.project.configuration("extra.json")

    assert names_in_scope(context) == ["for-library", "for-export", "unused"]
    assert "arch" in context.list_condition_fields_in_scope()


def make_resolve_context(tmp_path, resolved_compiler=None, resolved_arch=None):
    """
    A context for a plain waf command, the way `resolve` runs: no `load_envs`,
    no `all_envs`, and an env that is whatever `environment()` assigns.
    """
    context = Context.__new__(Context)
    context.project = None
    context.settings = None
    context.deps_resolve = False
    context.context = SimpleNamespace(
        # waf's own options object, since restoring persisted options replaces
        # its __dict__ and a SimpleNamespace refuses that.
        options=optparse.Values(
            dict(
                resolved_compiler=resolved_compiler,
                # The request, which a told resolve must not read as the result.
                arch="riscv64",
                resolved_arch=resolved_arch,
                targets="",
                exports="",
                output_file="",
                only_update_dependencies_regex="",
            )
        )
    )
    context.get_build_path = lambda: str(tmp_path)
    return context


def test_a_resolve_told_its_compiler_reads_no_c4che(tmp_path):
    context = make_resolve_context(
        tmp_path, resolved_compiler="gcc-15.2.0", resolved_arch="x64"
    )

    context.restore_resolved_environment()

    assert context.compiler() == "gcc-15.2.0"
    assert context.context.options.resolved_arch == "x86_64"
    assert context.target_platform().arch == "x86_64"
    assert not (tmp_path / "c4che").exists()


def make_context_over_an_env(**fields):
    """Make a context reading the env waf's compiler load leaves behind."""
    context = Context.__new__(Context)
    context.context = SimpleNamespace(env=make_env(**fields))
    return context


def test_a_configure_reads_the_compiler_version_msvc_keeps_elsewhere():
    # waf fills CC_VERSION for gcc, clang and icc, and never for msvc, which
    # records its toolset version under MSVC_VERSION. Without the one field
    # Golem reads, Windows reads `msvc-`, every name derived from the compiler
    # loses its version, and a child refuses the toolchain its parent hands down.
    context = make_context_over_an_env(CXX_NAME="msvc", MSVC_VERSION=14.4)

    context.settle_compiler_version()

    assert context.compiler() == "msvc-14.4"
    assert context.compiler_version() == "14.4"
    # waf's field is left as waf left it.
    assert context.context.env.CC_VERSION == []


def test_the_compiler_version_waf_found_itself_is_the_one_read():
    # Both fields are set here, which no toolchain does, to pin which one wins.
    context = make_context_over_an_env(
        CXX_NAME="gcc", CC_VERSION=("15", "2", "0"), MSVC_VERSION=14.4
    )

    context.settle_compiler_version()

    assert context.compiler() == "gcc-15.2.0"


def test_a_resolve_told_nothing_reads_the_c4che_its_configure_wrote(tmp_path):
    configured = ConfigSet()
    configured.CXX_NAME = "clang"
    # Both, as a configure leaves them: waf's own and the one Golem fills from it.
    configured.CC_VERSION = ("17", "0", "1")
    configured.GOLEM_CC_VERSION = ("17", "0", "1")
    configured.GOLEM_OPTIONS = json.dumps(
        {
            "resolved_arch": "aarch64",
            "runtime_link": "shared",
            "targets": "",
            "only_update_dependencies_regex": "",
            "output_file": "",
        }
    )
    (tmp_path / "c4che").mkdir()
    configured.store(str(tmp_path / "c4che" / "main_cache.py"))
    context = make_resolve_context(tmp_path)

    configured = context.load_environment_from_file()
    context.restore_configured_environment(configured)

    assert context.compiler() == "clang-17.0.1"
    assert context.context.options.resolved_arch == "aarch64"


def test_a_resolve_before_any_configure_is_refused_by_name(tmp_path):
    context = make_resolve_context(tmp_path)

    assert context.get_phase() is Phase.CONFIGURE
    with pytest.raises(RuntimeError, match="golem configure"):
        context.environment()


def write_configured_environment(tmp_path):
    (tmp_path / "c4che").mkdir()
    ConfigSet().store(str(tmp_path / "c4che" / "main_cache.py"))


def test_the_phase_is_read_off_the_context_the_disk_and_the_parent(tmp_path):
    # A plain context, nothing told: the root's resolve, at CONFIGURE until its
    # own configure has run.
    root = make_resolve_context(tmp_path)
    assert root.get_phase() is Phase.CONFIGURE
    write_configured_environment(tmp_path)
    assert root.get_phase() is Phase.RESOLVE

    # A build context stands at BUILD once configured, and at CONFIGURE before.
    build = make_resolve_context(tmp_path)
    build.context.load_envs = lambda: None
    assert build.get_phase() is Phase.BUILD
    unconfigured = make_resolve_context(tmp_path / "elsewhere")
    unconfigured.context.load_envs = lambda: None
    assert unconfigured.get_phase() is Phase.CONFIGURE


def test_a_dependency_resolve_is_never_at_configure(tmp_path):
    # Handed its toolchain, a dependency's resolve runs before its configure
    # by design, whether or not an earlier run left a c4che behind.
    child = make_resolve_context(
        tmp_path, resolved_compiler="gcc-15.2.0", resolved_arch="x86_64"
    )
    assert child.get_phase() is Phase.RESOLVE
    write_configured_environment(tmp_path)
    assert child.get_phase() is Phase.RESOLVE


def test_a_child_configure_refuses_a_toolchain_its_parent_did_not_find(tmp_path):
    from golemcpp.golem.resolved_toolchain import ResolvedToolchain

    context = make_resolve_context(tmp_path)
    context.context.options.project_dir = "/cache/@zlib/source"
    told = ResolvedToolchain(compiler="gcc-15.2.0", arch="x86_64")
    found = ResolvedToolchain(compiler="clang-17.0.1", arch="x86_64")

    with pytest.raises(RuntimeError) as refusal:
        context.refuse_a_toolchain_disagreeing_with_the_parent(found, told)

    message = str(refusal.value)
    assert "/cache/@zlib/source" in message
    assert "clang-17.0.1 here, gcc-15.2.0 for the parent" in message


SETTLED_REVISION = "65ee68451d8eb2b5f3a30b410476ab83deb3289b"


def make_settling_context():
    """A context answering only how a dependency is settled on a resolution."""
    return Context.__new__(Context)


def make_adopted_resolution(reference="v3.12.0", revision=SETTLED_REVISION):
    """What an earlier resolve in the tree landed on, as a lock entry holds it."""
    return BuildResolution(
        version=ResolvedVersion(reference=reference, revision=revision)
    )


def make_locked(name, revision=None, state="", dependencies=()):
    locator = "https://host/{}.git".format(name)
    return LockEntry(
        request=RequestedBuild(location="git+{}#^1.0.0".format(locator)),
        resolved=BuildResolution.from_dependency_resolution(
            DependencyResolution()
            .settle_locator(locator, "git")
            .settle_version(
                ResolvedVersion(reference="v1.0.0", revision=revision or name)
            )
        ),
        dependencies=tuple(DependencyArrow(id=held.id) for held in dependencies),
        state=state,
    )


def make_lock(*entries):
    return Lock(entries={entry.id: entry for entry in entries})


def make_resolving_context(monkeypatch, working_lock, looked_up):
    """A context about to choose the version of its dependencies."""
    context = make_settling_context()
    context.working_lock = working_lock
    context.make_requested_build_for = lambda dep: RequestedBuild(
        location=dep.requested_location(), version_regex=dep.version_regex
    )
    monkeypatch.setattr(Dependency, "resolve", lambda self: looked_up.append(self.name))
    return context


def declare_clock():
    return declare_dependency(
        name="clock", repository="https://host/clock.git", version="^1.0.0"
    )


@pytest.mark.parametrize("state", ["", lockfile.PENDING])
def test_a_version_chosen_in_the_tree_is_not_looked_up_again(monkeypatch, state):
    looked_up = []
    pending = make_lock(make_locked("clock", "aaaa", state=state))
    kept = make_lock(make_locked("clock", "bbbb"))
    clock = declare_clock()

    make_resolving_context(monkeypatch, pending, looked_up).reuse_or_resolve_version(
        clock, kept
    )

    assert looked_up == []
    assert clock.resolved.version.revision == "aaaa"


def test_a_kept_version_is_used_when_none_is_chosen_in_the_tree(monkeypatch):
    looked_up = []
    kept = make_lock(make_locked("clock", "bbbb"))
    clock = declare_clock()

    make_resolving_context(monkeypatch, Lock(), looked_up).reuse_or_resolve_version(
        clock, kept
    )

    assert looked_up == []
    assert clock.resolved.version.revision == "bbbb"


def test_a_version_nobody_chose_is_looked_up(monkeypatch):
    looked_up = []
    clock = declare_clock()

    make_resolving_context(monkeypatch, Lock(), looked_up).reuse_or_resolve_version(
        clock, Lock()
    )

    assert looked_up == ["clock"]


def make_kept_context(tmp_path, regex, lock=None, previous_lock=""):
    context = Context.__new__(Context)
    context.context = SimpleNamespace(
        options=SimpleNamespace(
            only_update_dependencies_regex=regex, previous_lock=previous_lock
        )
    )
    context.read_lock_for_this_context = lambda: lock
    context.get_resolve_directory = lambda: str(tmp_path)
    return context


def test_every_version_the_regex_does_not_match_is_kept_in_the_whole_tree(tmp_path):
    logger, clock, metrics = map(make_locked, ("logger", "clock", "metrics"))
    root = make_kept_context(tmp_path, ".*metrics", make_lock(logger, clock, metrics))

    assert set(root.load_kept_lock().entries) == {logger.id, clock.id}

    # The root set its lock aside, and a dependency reads it there.
    below = make_kept_context(
        tmp_path, ".*metrics", previous_lock=root.get_previous_lock_path()
    )
    assert below.load_kept_lock() == root.load_kept_lock()


def test_nothing_is_kept_without_a_regex(tmp_path):
    context = make_kept_context(tmp_path, "", make_lock(make_locked("clock")))

    assert context.load_kept_lock() == Lock()
    assert list(tmp_path.iterdir()) == []


def make_walking_context(tmp_path, working_lock, resolved, made=None):
    """
    Make a context resolving its dependencies, whose resolves are only recorded.

    Each one leaves the lock `made`, or none.
    """
    context = Context.__new__(Context)
    context.working_lock = working_lock
    context.overrides_record = OverridesRecord()
    context.make_requested_build_for = lambda dep: RequestedBuild(
        location=dep.requested_location()
    )
    context.get_resolve_directory = lambda: str(tmp_path)

    def run_dep_command(dep, command):
        resolved.append(dep.name)
        if made is not None:
            Lockfile(locks=[made]).write(context.get_dependency_lock_path(dep))

    context.run_dep_command = run_dep_command
    return context


def declare_settled_clock():
    clock = declare_clock()
    clock.resolved = clock.resolved.settle_version(
        ResolvedVersion(reference="v1.0.0", revision="clock")
    )
    return clock


def test_a_dependency_is_handed_the_lock_of_the_tree_to_resolve(tmp_path):
    resolved = []
    clock, logger = (make_locked(name, state="pending") for name in ("clock", "logger"))
    pending = make_lock(clock, logger)
    context = make_walking_context(tmp_path, pending, resolved, made=Lock())

    context.resolve_subtree(declare_settled_clock())

    assert resolved == ["clock"]
    path = context.get_dependency_pending_lock_path(declare_clock())
    (handed,) = Lockfile.read(path, is_pending=True).locks
    assert handed.find_resolving_entry().id == clock.id
    assert set(handed.entries) == {clock.id, logger.id}


def test_a_dependency_is_completed_by_the_lock_it_made(tmp_path):
    clock, letters = make_locked("clock", state="pending"), make_locked("letters")
    made = make_lock(letters)
    made.dependencies = (DependencyArrow(id=letters.id),)
    made.resolved_for = {"osystem": "linux"}
    context = make_walking_context(tmp_path, make_lock(clock), [], made=made)

    context.resolve_subtree(declare_settled_clock())

    completed = context.working_lock.entry(clock.id)
    assert completed.state == ""
    assert completed.dependencies == made.dependencies
    assert completed.resolved.conditioned_on == ("osystem",)
    assert context.working_lock.entry(letters.id) == letters


def test_a_dependency_leaving_no_lock_is_refused(tmp_path):
    pending = make_lock(make_locked("clock", state="pending"))
    context = make_walking_context(tmp_path, pending, [])

    with pytest.raises(RuntimeError, match="left no lock"):
        context.resolve_subtree(declare_settled_clock())


def test_a_dependency_complete_in_the_tree_is_not_resolved_again(tmp_path):
    resolved = []
    context = make_walking_context(tmp_path, make_lock(make_locked("clock")), resolved)

    context.resolve_subtree(declare_clock())

    assert resolved == []


def test_a_request_the_lock_does_not_hold_stays_unresolved(monkeypatch):
    # What a build does with a declaration its lock never saw: nothing, so
    # `get_dep_build_location` is the one refusing it.
    dependency = declare_dependency(
        name="json", repository="https://host/json.git", version="^3.0.0"
    )
    queried = []
    monkeypatch.setattr(Dependency, "resolve", lambda self: queried.append(self.name))
    # The miss goes to Logs.info whatever the caller reports with, since a build
    # has to see it.
    reported = []
    monkeypatch.setattr(
        golem_context.Logs, "info", lambda message: reported.append(message)
    )

    make_settling_context().reuse_locked_resolution(dependency, None)

    assert queried == []
    assert not dependency.resolved.version
    assert reported == ["json: not in the lock"]


def make_overrides_record_context(tmp_path, lock=None):
    """A context answering only what the overrides changed, and where it goes."""
    context = Context.__new__(Context)
    context.overrides_changes = []
    context.overrides_record = None
    context.lock = lock
    context.make_golem_path = lambda path: os.path.join(str(tmp_path), "golem", path)
    return context


def test_the_overrides_record_sits_in_the_resolution_beside_the_lock(tmp_path):
    context = make_overrides_record_context(tmp_path)

    assert context.get_overrides_record_path() == os.path.join(
        str(tmp_path), "golem", "resolution", "overrides.json"
    )


def test_an_overridden_dependency_is_recorded_against_its_lock_entry(tmp_path):
    # The id pairs the effect with the request and the resolution, and the
    # identity names the source without that pairing.
    request = RequestedBuild(location="git+https://host/json.git#^4.0.0", link="shared")
    lock = Lock()
    lock.add(
        LockEntry(
            request=request,
            resolved=BuildResolution(identity=SourceId.parse("@json@@host")),
        )
    )
    context = make_overrides_record_context(tmp_path, lock=lock)
    context.make_requested_build_for = lambda dep: request
    dependency = declare_dependency(repository="https://host/json.git")
    context.overrides_changes = [(dependency, {"version": ("^3.0.0", "^4.0.0")})]

    context.settle_overrides_record()

    assert context.get_overrides_record().effects == {
        request.id: OverrideEffect(
            id=request.id,
            identity="@json@@host",
            changed={"version": {"from": "^3.0.0", "to": "^4.0.0"}},
        )
    }


def test_a_command_that_resolves_nothing_reads_what_the_resolve_left(tmp_path):
    context = make_overrides_record_context(tmp_path)
    written = OverridesRecord()
    written.add(
        OverrideEffect(
            id="aaaa1111",
            identity="@json@@host",
            changed={"link": {"from": "static", "to": "shared"}},
        )
    )
    written.write(context.get_overrides_record_path())

    assert context.get_overrides_record() == written


# -- what each level of the cache records about itself -------------------------


def make_lock_entry():
    """Make one lock entry, as a resolve settles it."""
    return LockEntry(
        request=RequestedBuild(
            location="git+https://github.com/example/d.git#^3.0.0", link="shared"
        ),
        resolved=BuildResolution(
            locator="https://github.com/example/d.git",
            kind="git",
            identity=SourceId.parse("@d@example@github.com"),
            version=ResolvedVersion(reference="v3.2.0", revision="d9f0" * 10),
        ),
        built="c02d5f88",
    )


def make_dep_of_a_build():
    """Make a dependency asking for nothing, so its build profile is the build's own."""
    return SimpleNamespace(
        runtime_link=None, runtime_variant=None, link=None, variant=None
    )


def make_cached_resource_of_a_build(resource_root, is_read_only=False):
    """Make a resolved dependency, with the manifest a touch needs at its root."""
    ResourceManifest.create(
        kind=ResourceKind.DEPENDENCY,
        cache_key="d",
        source={
            "type": "git",
            "locator": "https://github.com/example/d.git",
            "resolved": {"reference": "v3.2.0", "revision": "d9f0" * 10},
        },
    ).write_to_root(str(resource_root))

    return SimpleNamespace(path=str(resource_root), is_read_only=is_read_only)


def make_context_over_a_build(tmp_path, entry, is_read_only=False):
    """Make a context whose lock holds one dependency, built under tmp_path."""
    context = make_runtime_context(runtime_variant="release")
    context.lock = Lock(entries={entry.id: entry})
    context.make_requested_build_for = lambda dep: entry.request
    context.get_dep_build_profile_location = lambda dep: str(tmp_path / "build_profile")
    context.get_dep_build_location = lambda dep: str(
        tmp_path / "build_profile" / entry.built
    )
    context.get_overrides_record = lambda: overrides_record.OverridesRecord()
    return context


def test_a_build_directory_and_the_build_profile_over_it_each_get_a_manifest(tmp_path):
    # Golem reads each level by opening one well-known file at its root, never by
    # looking at what sits inside it.
    entry = make_lock_entry()
    context = make_context_over_a_build(tmp_path, entry)
    build_location = str(tmp_path / "build_profile" / entry.built)

    context.write_resolution_record(
        dep=make_dep_of_a_build(), build_location=build_location
    )

    profile_manifest = build_manifest.BuildProfileManifest.read_from_root(
        str(tmp_path / "build_profile")
    )
    built = build_manifest.BuildManifest.read_from_root(build_location)
    assert BuildProfile.from_dict(
        profile_manifest.build_profile
    ) == context.make_build_profile(None)
    assert (built.id, built.built) == (entry.id, entry.built)
    assert built.request == entry.request.to_dict()
    assert built.resolved == entry.resolved.to_dict()
    # The third part of the record stays the file beside it, uncopied.
    assert os.path.isfile(os.path.join(build_location, built.lock))


def test_a_level_is_never_stamped_older_than_what_sits_under_it(tmp_path):
    # A container is never older than what it contains, so a stale build profile means
    # every build under it is stale too. The build is written and touched first
    # for that, each timestamp being taken as it is written.
    entry = make_lock_entry()
    context = make_context_over_a_build(tmp_path, entry)
    cached_resource = make_cached_resource_of_a_build(tmp_path)
    build_location = str(tmp_path / "build_profile" / entry.built)

    context.write_resolution_record(
        dep=make_dep_of_a_build(), build_location=build_location
    )

    build_profile = build_manifest.BuildProfileManifest.read_from_root(
        str(tmp_path / "build_profile")
    )
    built = build_manifest.BuildManifest.read_from_root(build_location)
    assert build_profile.last_used_at >= built.last_used_at

    for root, cls in (
        (build_location, build_manifest.BuildManifest),
        (str(tmp_path / "build_profile"), build_manifest.BuildProfileManifest),
        (str(tmp_path), ResourceManifest),
    ):
        written = cls.read_from_root(root)
        written.last_used_at = "2020-01-01T00:00:00+00:00"
        written.write_to_root(root)

    context.touch_what_a_dependency_uses(make_dep_of_a_build(), cached_resource)

    resource = ResourceManifest.read_from_root(str(tmp_path))
    build_profile = build_manifest.BuildProfileManifest.read_from_root(
        str(tmp_path / "build_profile")
    )
    built = build_manifest.BuildManifest.read_from_root(build_location)
    assert resource.last_used_at >= build_profile.last_used_at >= built.last_used_at


def test_a_build_profile_that_already_has_a_manifest_is_left_alone(tmp_path):
    # The first project needing the directory writes it, and nobody writes it
    # twice.
    entry = make_lock_entry()
    context = make_context_over_a_build(tmp_path, entry)
    context.write_build_profile_manifest(dep=make_dep_of_a_build())
    written = build_manifest.BuildProfileManifest.read_from_root(
        str(tmp_path / "build_profile")
    )

    context.write_build_profile_manifest(dep=make_dep_of_a_build())

    assert (
        build_manifest.BuildProfileManifest.read_from_root(
            str(tmp_path / "build_profile")
        ).created_at
        == written.created_at
    )


def test_using_a_dependency_is_recorded_at_every_level_naming_it(tmp_path):
    # The three levels are touched in the same call, so a resource is never older
    # than its build profiles and a build profile never older than its builds.
    entry = make_lock_entry()
    context = make_context_over_a_build(tmp_path, entry)
    cached_resource = make_cached_resource_of_a_build(tmp_path)
    context.write_resolution_record(
        dep=make_dep_of_a_build(),
        build_location=str(tmp_path / "build_profile" / entry.built),
    )
    long_ago = "2020-01-01T00:00:00+00:00"
    for cls, root in (
        (ResourceManifest, str(tmp_path)),
        (build_manifest.BuildProfileManifest, str(tmp_path / "build_profile")),
        (build_manifest.BuildManifest, str(tmp_path / "build_profile" / entry.built)),
    ):
        written = cls.read_from_root(root)
        written.last_used_at = long_ago
        written.write_to_root(root)

    context.touch_what_a_dependency_uses(make_dep_of_a_build(), cached_resource)

    assert ResourceManifest.read_from_root(str(tmp_path)).last_used_at > long_ago
    assert (
        build_manifest.BuildProfileManifest.read_from_root(
            str(tmp_path / "build_profile")
        ).last_used_at
        > long_ago
    )
    assert (
        build_manifest.BuildManifest.read_from_root(
            str(tmp_path / "build_profile" / entry.built)
        ).last_used_at
        > long_ago
    )


def test_nothing_is_recorded_in_a_read_only_cache(tmp_path):
    entry = make_lock_entry()
    context = make_context_over_a_build(tmp_path, entry)
    cached_resource = make_cached_resource_of_a_build(tmp_path, is_read_only=True)
    context.write_resolution_record(
        dep=make_dep_of_a_build(),
        build_location=str(tmp_path / "build_profile" / entry.built),
    )
    long_ago = "2020-01-01T00:00:00+00:00"
    for cls, root in (
        (ResourceManifest, str(tmp_path)),
        (build_manifest.BuildProfileManifest, str(tmp_path / "build_profile")),
    ):
        written = cls.read_from_root(root)
        written.last_used_at = long_ago
        written.write_to_root(root)

    context.touch_what_a_dependency_uses(make_dep_of_a_build(), cached_resource)

    assert ResourceManifest.read_from_root(str(tmp_path)).last_used_at == long_ago
    assert (
        build_manifest.BuildProfileManifest.read_from_root(
            str(tmp_path / "build_profile")
        ).last_used_at
        == long_ago
    )


def test_a_build_refuses_a_dirty_copied_source(tmp_path):
    # Restoring it means copying the origin again, which only a resolve does.
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("copied\n", encoding="utf-8")
    copy = tmp_path / "cache" / "mylib" / "source"
    DirectoryFetcher(
        str(copy), Source.for_directory(origin.resolve().as_uri()), FetchPolicy()
    ).populate()
    (copy / "left-by-a-build.txt").write_text("stale\n", encoding="utf-8")

    context = make_runtime_context()
    dep = SimpleNamespace(
        get_display_name=lambda: "mylib",
        resolved=DependencyResolution(kind="directory"),
    )

    with pytest.raises(RuntimeError, match="golem resolve"):
        context.refuse_a_dirty_source(dep, SimpleNamespace(source_path=str(copy)))


def test_a_build_takes_a_clean_copied_source(tmp_path):
    origin = tmp_path / "mylib"
    origin.mkdir()
    (origin / "marker.txt").write_text("copied\n", encoding="utf-8")
    copy = tmp_path / "cache" / "mylib" / "source"
    DirectoryFetcher(
        str(copy), Source.for_directory(origin.resolve().as_uri()), FetchPolicy()
    ).populate()

    context = make_runtime_context()
    dep = SimpleNamespace(
        get_display_name=lambda: "mylib",
        resolved=DependencyResolution(kind="directory"),
    )

    context.refuse_a_dirty_source(dep, SimpleNamespace(source_path=str(copy)))


def test_a_build_the_lock_does_not_name_records_nothing(tmp_path):
    entry = make_lock_entry()
    context = make_context_over_a_build(tmp_path, entry)
    context.lock = Lock(entries={})

    # Nothing to read and nothing written, the level not being there yet.
    context.touch_what_a_dependency_uses(
        make_dep_of_a_build(), make_cached_resource_of_a_build(tmp_path)
    )

    assert (
        build_manifest.BuildProfileManifest.read_from_root(
            str(tmp_path / "build_profile")
        )
        is None
    )
