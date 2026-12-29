import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator

import pytest

from golemcpp.golem import cache_directory
from golemcpp.golem import cppfront_tool
from golemcpp.golem import target_platform
from golemcpp.golem import tool_manager
from golemcpp.golem.locator import Locator
from example_project import assert_package_artifact_exists
from example_project import copy_example_project
from example_project import get_examples_tmp_dir
from example_project import prepare_example_project
from example_project import program_path
from example_project import find_build_directory
from example_project import find_lock_entry
from example_project import read_dependency_lock
from example_project import read_locks
from example_project import run_binary
from example_project import run_golem
from example_project import static_library_name
from example_project import REQUESTED_ARCH
from example_project import TARGET_LINE
from host import require_cxx_compiler
from host import require_git_remote_access
from host import require_packaging_tool
from host import require_qt_dir
from support import make_cache_configuration

PROJECT_VARIANTS = ("python", "json")


@pytest.fixture
def example_tmp_path() -> Iterator[Path]:
    examples_tmp_dir = get_examples_tmp_dir()
    examples_tmp_dir.mkdir(exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="example-", dir=examples_tmp_dir))

    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


# --- No further than configure -------------------------------------------
#
# These run the real command line and stop at configure. They are the only
# tests outside the unit suite that run on every pull request, so they are
# what stands between a broken `golem configure` and a green develop.
#
# The target is settled by the end of configure, so the architecture model is
# exercised here too. Stopping here makes CI runners affordable. A runner is
# the only place some of the model can be exercised at all: the splice of a
# compiler's ABI with uname's ISA level needs a real 32-bit ARM userland, and
# every other test of it feeds the machine string in by hand.


def configure_example(example_name: str, destination: Path, *args: str) -> str:
    """Configure an example, build nothing, and return the target it settled on."""
    require_cxx_compiler()

    project_dir = prepare_example_project(example_name, destination)
    result = run_golem(
        project_dir, destination / "cache", "configure", "--variant=release", *args
    )

    reported = TARGET_LINE.search(result.stdout)
    assert reported is not None, result.stdout
    return reported.group(1)


@pytest.mark.configure
def test_configure_settles_a_target_this_host_can_be_asked_for(example_tmp_path):
    # Self-validating, which is what lets it run on a host nobody has named:
    # whatever the compiler was understood to say is handed straight back as a
    # request, and settling refuses a request it disagrees with. A misread
    # triple names something the same compiler then rejects.
    settled = configure_example("hello", example_tmp_path)

    assert target_platform.is_arch_name(settled)
    assert configure_example("hello", example_tmp_path / "again") == settled


@pytest.mark.configure
@pytest.mark.skipif(not REQUESTED_ARCH, reason="no architecture was asked for")
def test_configure_honours_the_architecture_it_was_asked_for(example_tmp_path):
    # Only the legs that ask for something the runner is not: 32-bit Windows on
    # a 64-bit host, and aarch64 from an x64 one. Settling refuses a request the
    # compiler disagrees with, so a green configure is already most of the
    # proof; this names what the leg is there to show.
    settled = configure_example("hello", example_tmp_path)

    assert settled == target_platform.normalize_arch(REQUESTED_ARCH)


@pytest.mark.configure
def test_configure_evaluates_conditions_that_name_a_target(example_tmp_path):
    # A condition can name an architecture, an operating system or a compiler,
    # and all three are answers only the chosen toolchain gives. Selecting
    # tasks before finding it raised on every golemfile carrying a when().
    assert configure_example("conditions", example_tmp_path)


def test_tools_install_cppfront_installs_cppfront_in_tools_cache(example_tmp_path):
    require_cxx_compiler()
    require_git_remote_access(cppfront_tool.CPPFRONT_REPOSITORY)

    project_dir = example_tmp_path / "project"
    project_dir.mkdir()
    cache_dir = example_tmp_path / "cache"

    result = run_golem(
        project_dir,
        cache_dir,
        "tools",
        "install",
        "cppfront",
        "--cache-directory=" + str(cache_dir),
    )

    assert result.returncode == 0

    # Resolve the installed tool the same way the code does: from the base cache
    # root, honoring path minimization (on by default). This finds the tool
    # whether it landed under tools/<name> or a minimized flat path.
    manager = tool_manager.get_tool_manager(
        make_cache_configuration(
            cache_directory.CacheDirectory(location=str(cache_dir))
        )
    )
    cached_tool = manager.resolve_cached_resource(
        manager.get_tool(cppfront_tool.CPPFRONT_NAME)
    )
    cache_info = cppfront_tool.CppFrontCacheInfo.from_tool_root(cached_tool.path)

    assert Path(cache_info.executable_path).is_file()
    assert Path(cache_info.include_path).is_dir()

    source = manager.cache_manager.read_manifest_source(cached_tool)

    assert source.type == "git"
    assert source.resolved.reference == cppfront_tool.DEFAULT_CPPFRONT_VERSION
    # A Locator deliberately does not compare equal to the string spelling it, so
    # this asserts the manifest read the locator back as one rather than as text.
    assert source.locator == Locator(cppfront_tool.CPPFRONT_REPOSITORY)


@pytest.mark.configure
def test_tools_list_available_mentions_supported_tools(example_tmp_path):
    project_dir = example_tmp_path / "project"
    project_dir.mkdir()
    cache_dir = example_tmp_path / "cache"

    result = run_golem(
        project_dir,
        cache_dir,
        "tools",
        "list",
        "--available",
    )

    assert result.returncode == 0
    assert "Supported installable tools:" in result.stdout
    assert "cppfront\n  Description:" in result.stdout
    assert "  Repository: {}".format(cppfront_tool.CPPFRONT_REPOSITORY) in result.stdout
    assert (
        "  Default version: {}".format(cppfront_tool.DEFAULT_CPPFRONT_VERSION)
        in result.stdout
    )


@pytest.mark.parametrize("project_variant", PROJECT_VARIANTS)
def test_cppfront_example_installs_builds_and_runs(example_tmp_path, project_variant):
    require_cxx_compiler()
    require_git_remote_access(cppfront_tool.CPPFRONT_REPOSITORY)

    project_dir = prepare_example_project("cppfront", example_tmp_path, project_variant)
    cache_dir = example_tmp_path / f"cache-{project_variant}"

    run_golem(
        project_dir,
        cache_dir,
        "tools",
        "install",
        "cppfront",
        "--cache-directory=" + str(cache_dir),
    )
    run_golem(
        project_dir,
        cache_dir,
        "configure",
        "--variant=debug",
        "--cache-directory=" + str(cache_dir),
    )
    run_golem(
        project_dir,
        cache_dir,
        "build",
        "--cache-directory=" + str(cache_dir),
    )

    binary = program_path(project_dir, "hello-cppfront-debug")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Hello, Alice!\nHello, Bob!\n"


@pytest.mark.parametrize("project_variant", PROJECT_VARIANTS)
def test_hello_example_builds_and_runs(example_tmp_path, project_variant):
    require_cxx_compiler()

    project_dir = prepare_example_project("hello", example_tmp_path, project_variant)
    cache_dir = example_tmp_path / f"cache-{project_variant}"

    run_golem(project_dir, cache_dir, "configure", "--variant=release")
    run_golem(project_dir, cache_dir, "build")

    binary = program_path(project_dir, "hello")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Hello World!\n"


def test_conditions_example_builds_and_uses_platform_specific_sources(example_tmp_path):
    require_cxx_compiler()

    project_dir = copy_example_project("conditions", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    run_golem(project_dir, cache_dir, "configure", "--variant=release")
    run_golem(project_dir, cache_dir, "build")

    binary = program_path(project_dir, "hello-conditions")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    if sys.platform.startswith("win32"):
        expected_output = "Hello, Windows!\n"
    elif sys.platform.startswith("darwin"):
        expected_output = "Hello, MacOS!\n"
    else:
        expected_output = "Hello, Linux!\n"

    assert result.stdout == expected_output


def test_advanced_example_resolves_dependencies_builds_and_runs(example_tmp_path):
    require_cxx_compiler()

    project_dir = copy_example_project("advanced", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    run_golem(project_dir, cache_dir, "configure", "--variant=release")
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    binary = program_path(project_dir, "hello-advanced")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    output_lines = result.stdout.splitlines()
    if output_lines == [
        "Variant is: Release",
        "Message is: ADVANCED_LIB_MESSAGE",
    ]:
        pytest.xfail(
            "Advanced example still does not apply the dependency define"
            " override for ADVANCED_LIB_MESSAGE"
        )

    assert output_lines == [
        "Variant is: Release",
        "Message is: Hello",
    ]


def arrow_ids(arrows):
    """The entries a lock's arrows point at, in order."""
    return [asked["id"] for asked in arrows]


def test_lock_example_records_a_tree_three_deep_with_one_shared_dependency(
    example_tmp_path,
):
    """Every claim the example's README makes about its lock, and its output."""
    require_cxx_compiler()

    project_dir = copy_example_project("lock", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    locks = read_locks(project_dir)
    assert len(locks) == 1
    lock = locks[0]
    # The recipe of the letters is the only one with a condition.
    assert list(lock["resolved_for"]) == ["osystem"]

    entries = {entry["id"]: entry for entry in lock["entries"]}
    asked = {entry["request"]["location"]: entry["id"] for entry in lock["entries"]}
    assert set(asked) == {
        "directory+../sources/logger",
        "directory+../sources/metrics",
        "directory+../formatter",
        "directory+../clock",
        "directory+../letters",
    }

    # Two declared, five resolved: the others come up through what the logger and the
    # metrics export.
    assert set(arrow_ids(lock["dependencies"])) == {
        asked["directory+../sources/logger"],
        asked["directory+../sources/metrics"],
    }

    # The diamond: one entry asked the same way by two consumers, therefore two
    # arrows onto it and one build of it.
    formatter = asked["directory+../formatter"]
    clock = asked["directory+../clock"]
    logger = entries[asked["directory+../sources/logger"]]
    metrics = entries[asked["directory+../sources/metrics"]]
    assert arrow_ids(logger["dependencies"]) == [formatter]
    assert arrow_ids(metrics["dependencies"]) == [formatter, clock]

    # The two consumers take different exports out of that one entry, which the
    # arrows carry and the request does not: the logger names an import, the
    # metrics names none and is given the formatter's default.
    logger_arrow = entries[asked["directory+../sources/logger"]]["dependencies"][0]
    metrics_arrow = entries[asked["directory+../sources/metrics"]]["dependencies"][0]
    assert logger_arrow["imports"] == ["formatter-loud"]
    assert "imports" not in metrics_arrow

    below_formatter = [clock, asked["directory+../letters"]]
    assert arrow_ids(entries[formatter]["dependencies"]) == below_formatter
    assert entries[asked["directory+../clock"]]["dependencies"] == []

    # A directory is asked as the project file spells it, and resolves to an
    # identity composed from where it is.
    assert entries[formatter]["resolved"]["identity"].startswith("@formatter@")
    assert entries[formatter]["request"]["link"] == "static"

    # What the formatter was built against, as a lock of its own under its
    # build directory: the clock and the letters, as the formatter asked for them.
    formatter_asked = read_dependency_lock(cache_dir, entries[formatter]["built"])
    assert arrow_ids(formatter_asked["dependencies"]) == below_formatter

    # One build of the formatter covers both asks, therefore its build directory
    # holds the library each consumer links against.
    formatter_bin = find_build_directory(cache_dir, entries[formatter]["built"]) / "bin"
    assert {path.name for path in formatter_bin.iterdir()} == {
        static_library_name("formatter-debug"),
        static_library_name("formatter-loud-debug"),
    }

    binary = program_path(project_dir, "hello-lock-debug")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    # The clock counts the lines it stamps and the count lives in the clock, so
    # two lines counted in order is one build of it serving both consumers.
    assert result.stdout.splitlines() == [
        "[1] HELLO FROM THE LOGGER",
        "[2] 42 requests",
    ]


def resolved_by_location(lock):
    """What every entry of a lock resolved to, by the last part of its location."""
    return {
        entry["request"]["location"].rsplit("/", 1)[-1]: entry.get("resolved", {})
        for entry in lock["entries"]
    }


def built_of(lock, name):
    """The name of the build directory of the entry whose location ends in `name`."""
    (built,) = (
        entry["built"]
        for entry in lock["entries"]
        if entry["request"]["location"].endswith("/" + name)
    )
    return built


def read_resolve_locks(project_dir):
    """Read the lock each dependency's own resolve wrote."""
    paths = project_dir.glob("build/golem/resolve/*/golem/resolution/golemfile.lock")
    locks = [json.loads(path.read_text(encoding="utf-8"))["locks"][0] for path in paths]
    assert locks
    return locks


def declare_metrics_first(project_dir):
    """Make the project resolve its metrics before its logger."""
    project_file = project_dir / "golemfile.py"
    lines = project_file.read_text(encoding="utf-8").splitlines(keepends=True)
    logger, metrics = (
        next(i for i, line in enumerate(lines) if f'name="{name}"' in line)
        for name in ("logger", "metrics")
    )
    lines[logger], lines[metrics] = lines[metrics], lines[logger]
    text = "".join(lines)
    swapped = text.replace('["logger", "metrics"]', '["metrics", "logger"]')
    assert swapped != text
    project_file.write_text(swapped, encoding="utf-8")


@pytest.mark.parametrize("metrics_first", [False, True])
def test_lock_example_joins_what_each_consumer_resolved(
    example_tmp_path, metrics_first
):
    # The logger asks for the loud formatter, which uses the letters. The metrics ask
    # for the default one, which does not. But a resolve covers every export, therefore
    # both find the same, in both orders.
    require_cxx_compiler()

    project_dir = copy_example_project("lock", example_tmp_path)
    cache_dir = example_tmp_path / "cache"
    if metrics_first:
        declare_metrics_first(project_dir)

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    result = run_golem(project_dir, cache_dir, "resolve")

    # Each dependency is resolved once, whoever asks for it.
    names = re.findall(r"^Resolving (\w+) \(", result.stdout + result.stderr, re.M)
    assert sorted(names) == ["clock", "formatter", "letters", "logger", "metrics"]

    (lock,) = read_locks(project_dir)
    resolved = resolved_by_location(lock)

    assert {name: found.get("conditioned_on") for name, found in resolved.items()} == {
        "logger": ["osystem"],
        "metrics": ["osystem"],
        "formatter": ["osystem"],
        "clock": None,
        "letters": ["osystem"],
    }
    # Every source is a copied directory, therefore every entry has a content.
    assert all(found.get("content") for found in resolved.values())
    assert [name for name, found in resolved.items() if "recipe" in found] == [
        "letters"
    ]

    # What each dependency resolved for itself says the same of what it shares.
    for below in map(resolved_by_location, read_resolve_locks(project_dir)):
        assert below == {name: resolved[name] for name in below}


def test_lock_example_ignores_what_a_dependency_does_not_export(example_tmp_path):
    # Nothing exports the test program of the clock, therefore no consumer meets its
    # condition or what it uses. So the checks can be missing, and using the formatter,
    # which itself uses the clock, is not a cycle.
    require_cxx_compiler()

    project_dir = copy_example_project("lock", example_tmp_path)
    cache_dir = example_tmp_path / "cache"
    sources = example_tmp_path / "sources"
    shutil.rmtree(sources / "checks")
    project_file = sources / "clock" / "golemfile.py"
    project_file.write_text(
        project_file.read_text(encoding="utf-8") + """
    project.dependency(name="formatter", directory="../formatter", link="static")
    test.when(variant="debug", deps=["formatter"])
""",
        encoding="utf-8",
    )

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    (lock,) = read_locks(project_dir)
    assert list(lock["resolved_for"]) == ["osystem"]
    assert "checks" not in resolved_by_location(lock)
    clock_bin = find_build_directory(cache_dir, built_of(lock, "clock")) / "bin"
    assert [path.name for path in clock_bin.iterdir()] == [
        static_library_name("clock-debug")
    ]


def test_clock_source_builds_its_test_program_as_a_root_project(example_tmp_path):
    # What no consumer meets is still there for the clock itself.
    require_cxx_compiler()

    copy_example_project("lock", example_tmp_path)
    project_dir = example_tmp_path / "sources" / "clock"
    cache_dir = example_tmp_path / "cache"

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    (lock,) = read_locks(project_dir)
    assert list(lock["resolved_for"]) == ["variant"]
    assert list(resolved_by_location(lock)) == ["checks"]

    result = run_binary(program_path(project_dir, "clock-test-debug"), project_dir)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["checked 2 stamps"]


def test_conflict_cycle_example_is_refused_and_leaves_no_lock(example_tmp_path):
    require_cxx_compiler()

    project_dir = copy_example_project("conflict-cycle", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    with pytest.raises(AssertionError) as refusal:
        run_golem(project_dir, cache_dir, "resolve")

    cycle = (
        r"form a cycle: root project -> \S+/journal -> \S+/settings -> \S+/journal\n"
    )
    assert re.search(cycle, str(refusal.value))
    assert not (project_dir / "golemfile.lock").exists()


def test_lock_example_locks_everything_the_root_declares(example_tmp_path):
    # The root declares the letters and uses them nowhere. A selection on the command
    # line changes nothing either.
    require_cxx_compiler()

    project_dir = copy_example_project("lock", example_tmp_path)
    cache_dir = example_tmp_path / "cache"
    project_file = project_dir / "golemfile.py"
    project_file.write_text(
        project_file.read_text(encoding="utf-8")
        + '\n    project.dependency(name="letters", directory="../sources/letters")\n',
        encoding="utf-8",
    )

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    run_golem(project_dir, cache_dir, "resolve")
    (lock,) = read_locks(project_dir)
    (declared,) = (
        entry
        for entry in lock["entries"]
        if entry["request"]["location"] == "directory+../sources/letters"
    )
    assert declared["resolved"]["conditioned_on"] == ["osystem"]
    assert declared["resolved"]["recipe"]
    assert declared["id"] in arrow_ids(lock["dependencies"])

    run_golem(project_dir, cache_dir, "resolve", "--targets=hello-lock")
    assert read_locks(project_dir) == [lock]


def test_lock_example_drops_the_recipe_of_a_kept_version(example_tmp_path):
    # A lock keeps its versions with `--only-update-dependencies-regex`, but not its
    # recipes. Here the letters get a project file of their own between two resolves,
    # therefore no recipe serves them anymore.
    require_cxx_compiler()

    project_dir = copy_example_project("lock", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    run_golem(project_dir, cache_dir, "resolve")
    (lock,) = read_locks(project_dir)
    assert "recipe" in resolved_by_location(lock)["letters"]

    recipe = example_tmp_path / "cookbook" / "@letters" / "golemfile.py"
    shutil.copy(recipe, example_tmp_path / "sources" / "letters")
    run_golem(
        project_dir, cache_dir, "resolve", "--only-update-dependencies-regex=nothing"
    )

    (lock,) = read_locks(project_dir)
    assert "recipe" not in resolved_by_location(lock)["letters"]


def run_git(repository, *args):
    # The configuration of the user is left out, since it may ask to sign what it makes.
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repository,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull},
        check=True,
        capture_output=True,
    )


def make_repository(directory, name, *deps):
    """Make a repository holding a library, released as v1.0.0."""
    repository = directory / name
    (repository / "src").mkdir(parents=True)
    (repository / "src" / "lib.cpp").write_text(f"int {name};\n", encoding="utf-8")
    write_project(repository, directory, deps, f'library(name="{name}", ')
    run_git(repository, "init", "--quiet")
    run_git(repository, "add", "--all")
    release(repository, "v1.0.0")
    return repository


def release(repository, tag):
    run_git(repository, "commit", "--quiet", "--allow-empty", "--message", tag)
    run_git(repository, "tag", tag)


def write_project(project_dir, repositories, deps, definition):
    """Write a project file declaring repositories, and using the first one."""
    lines = ["def configure(project):"]
    for dep in deps:
        url = (repositories / dep).as_uri()
        lines.append(
            f'    project.dependency(name="{dep}", repository="{url}", '
            'version="^1.0.0")'
        )
    lines.append(f'    project.{definition}source=["src"], deps={list(deps[:1])})')
    text = "\n".join(lines) + "\n"
    (project_dir / "golemfile.py").write_text(text, encoding="utf-8")


@pytest.mark.parametrize("declared", [("outer",), ("outer", "clock")])
def test_a_kept_version_reaches_the_whole_tree(example_tmp_path, declared):
    # The outer uses the inner, which uses the clock. The clock is kept, although the
    # outer does not know of it and a newer version of it is out.
    require_cxx_compiler()

    repositories = example_tmp_path / "repositories"
    clock = make_repository(repositories, "clock")
    make_repository(repositories, "inner", "clock")
    make_repository(repositories, "outer", "inner")
    # It names the local cookbook, therefore no remote has to be reached.
    project_dir = copy_example_project("lock", example_tmp_path)
    cache_dir = example_tmp_path / "cache"
    write_project(project_dir, repositories, declared, 'program(name="hello", ')

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    run_golem(project_dir, cache_dir, "resolve")
    first = read_locks(project_dir)
    release(clock, "v1.1.0")

    run_golem(
        project_dir, cache_dir, "resolve", "--only-update-dependencies-regex=nothing"
    )
    assert read_locks(project_dir) == first

    run_golem(
        project_dir, cache_dir, "resolve", "--only-update-dependencies-regex=.*clock"
    )
    versions = {
        name.partition("#")[0]: resolved["version"]["reference"]
        for name, resolved in resolved_by_location(*read_locks(project_dir)).items()
    }
    assert versions == {"outer": "v1.0.0", "inner": "v1.0.0", "clock": "v1.1.0"}


def test_a_reused_dependency_keeps_the_record_of_its_overrides(example_tmp_path):
    # The inner is resolved for the outer, then reused for the other. An override
    # changes the clock below it.
    require_cxx_compiler()

    repositories = example_tmp_path / "repositories"
    clock = make_repository(repositories, "clock")
    release(clock, "v1.1.0")
    make_repository(repositories, "inner", "clock")
    make_repository(repositories, "outer", "inner")
    make_repository(repositories, "other", "inner")
    project_dir = copy_example_project("lock", example_tmp_path)
    cache_dir = example_tmp_path / "cache"
    write_project(
        project_dir, repositories, ("outer", "other"), 'program(name="hello", '
    )
    override = {"name": "clock", "repository": clock.as_uri(), "version": "1.0.0"}
    (project_dir / "overrides.json").write_text(json.dumps([override]), "utf-8")

    run_golem(
        project_dir,
        cache_dir,
        "configure",
        "--variant=debug",
        "--overrides-configuration=overrides.json",
    )
    result = run_golem(project_dir, cache_dir, "resolve")
    assert result.stdout.count("Resolving inner (") == 1

    (lock,) = read_locks(project_dir)
    assert len(lock["entries"]) == 4
    (resolved_clock,) = (
        entry for entry in lock["entries"] if "/clock#" in entry["request"]["location"]
    )
    assert resolved_clock["resolved"]["version"]["reference"] == "v1.0.0"
    record = project_dir / "build" / "golem" / "resolution" / "overrides.json"
    (effect,) = json.loads(record.read_text(encoding="utf-8"))["overridden"]
    assert effect["id"] == resolved_clock["id"]


def test_an_overridden_dependency_only_written_in_deps_is_locked_and_used(
    example_tmp_path,
):
    # The root and the inner both write the timer in `deps=` only, with a version, and
    # an override replaces that version.
    require_cxx_compiler()

    repositories = example_tmp_path / "repositories"
    timer = make_repository(repositories, "timer")
    release(timer, "v1.1.0")
    inner = make_repository(repositories, "inner")
    asked = "git+" + timer.as_uri() + "#^1.0.0"
    (inner / "golemfile.py").write_text(
        "def configure(project):\n"
        f'    project.library(name="inner", source=["src"], deps=["{asked}"])\n',
        encoding="utf-8",
    )
    run_git(inner, "add", "--all")
    release(inner, "v1.1.0")

    project_dir = copy_example_project("lock", example_tmp_path)
    cache_dir = example_tmp_path / "cache"
    used = [f"git+{inner.as_uri()}", asked]
    (project_dir / "golemfile.py").write_text(
        "def configure(project):\n"
        f'    project.program(name="hello", source=["src"], deps={used})\n',
        encoding="utf-8",
    )
    (project_dir / "src" / "main.cpp").write_text(
        "extern int timer;\nint main() { return timer; }\n", encoding="utf-8"
    )
    override = {"repository": timer.as_uri(), "version": "1.0.0"}
    (project_dir / "overrides.json").write_text(json.dumps([override]), "utf-8")

    run_golem(
        project_dir,
        cache_dir,
        "configure",
        "--variant=debug",
        "--link=static",
        "--overrides-configuration=overrides.json",
    )
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    (lock,) = read_locks(project_dir)
    entries = {
        entry["request"]["location"].rsplit("/", 1)[-1]: entry
        for entry in lock["entries"]
    }
    assert set(entries) == {"inner", "timer#1.0.0"}
    locked_timer = entries["timer#1.0.0"]
    assert locked_timer["resolved"]["version"]["reference"] == "v1.0.0"
    assert arrow_ids(entries["inner"]["dependencies"]) == [locked_timer["id"]]


def test_modules_example_resolves_dependencies_builds_and_runs_named_modules(
    example_tmp_path,
):
    require_cxx_compiler()

    project_dir = copy_example_project("modules", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    try:
        run_golem(project_dir, cache_dir, "configure", "--variant=debug")
        run_golem(project_dir, cache_dir, "resolve")
        run_golem(project_dir, cache_dir, "dependencies")
        run_golem(project_dir, cache_dir, "build")
    except AssertionError as failure:
        # `import std;` needs the standard library to ship a module of its own,
        # which is a metadata file beside it.
        #
        # Matched on the symptom rather than on a list of toolchains, so that
        # any other way of failing stays a failure, and so that a toolchain
        # gaining the module needs no edit here.
        if "std modules metadata file not found" not in str(failure):
            raise
        pytest.xfail("This toolchain ships no std module for import std")

    binary = program_path(project_dir, "hello-modules-debug")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr

    if "Caller: mylogger" in result.stdout:
        pytest.xfail(
            'MSVC returns "Caller: mylogger" instead of "Caller: consumer",'
            " see src/main.cpp"
        )

    assert result.stdout == (
        "=> mylogger/MyLogger\n"
        "[INFO] This is an info message\n"
        "Caller: consumer\n"
        "=> myfigures/Figures\n"
        "[INFO] Rectangle::area() called\n"
        "[INFO] Rectangle::width() called\n"
        "[INFO] Rectangle::height() called\n"
        "Rectangle Area: 50\n"
        "[INFO] Rectangle::width() called\n"
        "Rectangle Width: 10\n"
        "=> hello_modules/Greetings\n"
        "Hello\n"
        "=> hello_modules/Media\n"
        "Playing: Test\n"
    )


@pytest.mark.parametrize("project_variant", PROJECT_VARIANTS)
def test_minimal_example_builds_and_runs(example_tmp_path, project_variant):
    require_cxx_compiler()
    require_git_remote_access("https://github.com/nlohmann/json.git")

    project_dir = prepare_example_project("minimal", example_tmp_path, project_variant)
    cache_dir = example_tmp_path / f"cache-{project_variant}"

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    binary = program_path(project_dir, "hello-minimal-debug")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    assert '"x": 1' in result.stdout
    assert "Hello!" in result.stdout
    assert "FOO!" in result.stdout


def test_a_dependency_is_named_by_the_recipe_saying_where_it_is(example_tmp_path):
    require_cxx_compiler()
    require_git_remote_access("https://github.com/nlohmann/json.git")

    project_dir = copy_example_project("dependencies", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    # The same dependency, written as the name the cookbook holds it under.
    # `@json` is one rung: only what the recipe declares says where json is.
    (project_dir / "golemfile.py").write_text(
        "def configure(project):\n"
        "    project.dependency(name='json', location='@json',\n"
        "                       version='^3.0.0', shallow=True)\n"
        "    project.program(name='hello-dependencies', source=['src'],\n"
        "                    deps=['json'])\n",
        encoding="utf-8",
    )

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    resolved = run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    assert "@json -> https://github.com/nlohmann/json.git" in resolved.stdout

    json_dependency = find_lock_entry(project_dir, "@json")

    # What was asked for, kept as written, and what the lookup made of it: the
    # identity the lookup's locator composes, and the recipe that served it.
    assert json_dependency["request"]["location"] == "@json#^3.0.0"
    assert json_dependency["resolved"]["identity"] == "@json@nlohmann@github.com"
    # The rung that served it: the cookbook files the recipe at `@json`.
    assert json_dependency["resolved"]["recipe"][0]["name"] == "@json"
    assert json_dependency["resolved"]["identity"] == "@json@nlohmann@github.com"

    binary = program_path(project_dir, "hello-dependencies-debug")
    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    assert '"x": 1' in result.stdout


def test_a_dependency_is_labelled_by_the_consumer_and_built_by_its_import(
    example_tmp_path,
):
    require_cxx_compiler()
    require_git_remote_access("https://github.com/nlohmann/json.git")

    project_dir = copy_example_project("dependencies", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    # `name` is the consumer's own label, used in `deps=`, and json has never
    # heard of it. The import is the only one spelled in json's vocabulary, so
    # it is what the sub-invocation is asked to build.
    (project_dir / "golemfile.py").write_text(
        "def configure(project):\n"
        "    project.dependency(name='blob', imports='json',\n"
        "                       repository='https://github.com/nlohmann/json.git',\n"
        "                       version='^3.0.0', shallow=True)\n"
        "    project.program(name='hello-dependencies', source=['src'],\n"
        "                    deps=['blob'])\n",
        encoding="utf-8",
    )

    run_golem(project_dir, cache_dir, "configure", "--variant=debug")
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    # The lock keys on what was asked, not on the label the golemfile gave it,
    # and the import is not part of the ask: one entry for the source, however
    # it is called and whatever is imported from it.
    json_dependency = find_lock_entry(project_dir, "nlohmann/json.git")

    assert json_dependency["resolved"]["identity"] == "@json@nlohmann@github.com"

    binary = program_path(project_dir, "hello-dependencies-debug")
    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    assert '"x": 1' in result.stdout


def test_dependencies_example_honors_overrides_configuration(example_tmp_path):
    require_cxx_compiler()
    require_git_remote_access("https://github.com/nlohmann/json.git")

    project_dir = copy_example_project("dependencies", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    run_golem(
        project_dir,
        cache_dir,
        "configure",
        "--variant=debug",
        "--overrides-configuration=overrides.json",
    )
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    json_dependency = find_lock_entry(project_dir, "nlohmann/json.git")
    # The request is recorded as it was effective, after the override rewrote
    # it, and its answer beside it.
    assert json_dependency["request"]["location"].endswith("#3.10.0")
    assert json_dependency["resolved"]["version"]["reference"] == "v3.10.0"

    binary = program_path(project_dir, "hello-dependencies-debug")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    assert '"x": 1' in result.stdout


def test_cache_example_respects_custom_cache_directories(example_tmp_path):
    require_cxx_compiler()
    require_git_remote_access(
        "https://github.com/nlohmann/json.git",
        "https://github.com/microsoft/GSL.git",
    )

    project_dir = copy_example_project("cache", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    run_golem(
        project_dir,
        cache_dir,
        "configure",
        "--cache-directory=cache-default",
        # Matched against the whole locator, so the cookbook's pattern has to
        # hold for the checkout and for the copy this test runs in. Its trailing
        # directory name is the part that is the same in both.
        "--additional-cache-directory=cache-cookbook=.*cookbook$",
        "--additional-cache-directory=cache-json=.*nlohmann.*",
        "--variant=release",
    )
    run_golem(project_dir, cache_dir, "resolve")
    run_golem(project_dir, cache_dir, "dependencies")
    run_golem(project_dir, cache_dir, "build")

    # Non-empty, not merely present: the example gitignores these rather than
    # not having them, so an existence check passes on a machine that has run it
    # in place whether or not this run wrote anything.
    for bucket in ("cache-default", "cache-json", "cache-cookbook"):
        assert any((project_dir / bucket).iterdir()), bucket

    binary = program_path(project_dir, "hello-cache")
    assert binary.exists()

    result = run_binary(binary, project_dir)

    assert result.returncode == 0, result.stderr
    assert '"x": 1' in result.stdout


@pytest.mark.qt
@pytest.mark.parametrize("project_variant", PROJECT_VARIANTS)
def test_qt_example_builds(example_tmp_path, project_variant):
    require_cxx_compiler()
    qt_dir = require_qt_dir()

    project_dir = prepare_example_project("qt", example_tmp_path, project_variant)
    cache_dir = example_tmp_path / f"cache-{project_variant}"

    run_golem(
        project_dir, cache_dir, "configure", "--variant=debug", f"--qtdir={qt_dir}"
    )
    run_golem(project_dir, cache_dir, "build")

    assert program_path(project_dir, "hello-qt-debug").exists()


@pytest.mark.qt
@pytest.mark.parametrize("project_variant", PROJECT_VARIANTS)
def test_qt_qml_example_builds(example_tmp_path, project_variant):
    require_cxx_compiler()
    qt_dir = require_qt_dir()

    project_dir = prepare_example_project("qt-qml", example_tmp_path, project_variant)
    cache_dir = example_tmp_path / f"cache-{project_variant}"

    run_golem(
        project_dir, cache_dir, "configure", "--variant=debug", f"--qtdir={qt_dir}"
    )
    run_golem(project_dir, cache_dir, "build")

    assert program_path(project_dir, "hello-qt-qml-debug").exists()


@pytest.mark.qt
@pytest.mark.packaging
def test_package_example_builds_and_packages(example_tmp_path):
    require_cxx_compiler()
    qt_dir = require_qt_dir()
    require_packaging_tool()

    project_dir = copy_example_project("package", example_tmp_path)
    cache_dir = example_tmp_path / "cache"

    run_golem(
        project_dir, cache_dir, "configure", "--variant=release", f"--qtdir={qt_dir}"
    )
    run_golem(project_dir, cache_dir, "build")
    run_golem(project_dir, cache_dir, "package")

    assert program_path(project_dir, "hello-package").exists()
    assert_package_artifact_exists(project_dir)
