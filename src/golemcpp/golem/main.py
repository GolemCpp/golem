from golemcpp.golem import helpers
from golemcpp.golem import cli_arguments
from golemcpp.golem import command_help
from golemcpp.golem import command_init
from golemcpp.golem import command_config
from golemcpp.golem import command_tools
from golemcpp.golem import command_cache
from golemcpp.golem import command_version
from string import Template
import shutil
import os
import sys
from waflib import Scripting
from waflib import Context
import inspect
from pathlib import Path


def main() -> int:
    print("=== Golem C++ Build System ===")
    sys.stdout.flush()

    golem_path = helpers.get_golemcpp_golem_dir()
    golemcpp_data_path = Path(golem_path).parent.joinpath("data")

    global_args, command, command_args = cli_arguments.parse_cli_arguments(
        sys.argv, os.getcwd()
    )

    if "--version" in global_args:
        command_version.handle_version_command()
        return 0

    if command is None:
        command_help.handle_help_command()
        return 0

    project_dir, build_dir = cli_arguments.parse_directories_from_arguments(
        command_args
    )

    if command in ("init", "initialize"):
        return command_init.handle_init_command(
            project_dir=project_dir, data_dir=golemcpp_data_path, args=command_args
        )

    if command == "config":
        return command_config.handle_config_command(
            project_dir=project_dir, args=command_args
        )

    if command == "tools":
        return command_tools.handle_tools_command(
            project_dir=project_dir, args=command_args
        )

    if command == "cache":
        return command_cache.handle_cache_command(
            project_dir=project_dir, args=command_args
        )

    golem_out = build_dir
    build_dir = os.path.join(golem_out, "golem")

    # Not all the commands run with the same build directory when building a project.
    #
    # For example, when building a dependency the resolve command runs with a build
    # directory within the root project's build directory. Other commands get a build
    # directory inside the cache.
    #
    # Without --top, the resolve command searches for waf's lock file by climbing the
    # parent directories and finds the root's lock file. This makes the resolve
    # command use the root project's directories instead of its own, and writes its
    # results in the wrong location.
    #
    # On the other hand, using --top guarantees that any command can customize the build
    # directory, keeping waf running where it should, so it never climbs for a lock file.
    top_dir_args = ["--top=" + build_dir]

    # For other commands, we only keep the arguments that are relevant for waf, which are
    # the ones after the command.
    sys.argv = [sys.argv[0], command] + top_dir_args + command_args

    filein = open(os.path.join(golemcpp_data_path, "wscript"), encoding="utf-8")
    src = Template(filein.read())
    filein.close()
    out = src.substitute(builder_path=repr(os.path.join(golem_path, "builder.py")))

    if not os.path.exists(build_dir):
        os.makedirs(build_dir)

    fileout = open(os.path.join(build_dir, "wscript"), "w+", encoding="utf-8")
    fileout.write(out)
    fileout.close()

    wafdir = os.path.abspath(inspect.getfile(inspect.getmodule(Scripting)))
    wafdir = str(Path(wafdir).parent.parent.absolute())

    if command == "distclean":
        path = golem_out
        helpers.remove_tree(path)
        return 0

    Scripting.waf_entry_point(build_dir, Context.WAFVERSION, wafdir)

    return 0
