"""
Generate the Git repositories that the examples depend on, in `generated/`.

The layout of a repository is as follow:

    <repository>/<version>/

Where each version becomes a commit, tagged `v<version>`.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GENERATED = ROOT / "generated"

AUTHOR = "Golem examples"
EMAIL = "examples@example.invalid"
DATE = "2026-01-01T00:00:00+00:00"


def make_git_environment():
    """Make a neutral environment for the commits."""
    environment = {
        name: value for name, value in os.environ.items() if not name.startswith("GIT_")
    }
    environment.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME=AUTHOR,
        GIT_AUTHOR_EMAIL=EMAIL,
        GIT_AUTHOR_DATE=DATE,
        GIT_COMMITTER_NAME=AUTHOR,
        GIT_COMMITTER_EMAIL=EMAIL,
        GIT_COMMITTER_DATE=DATE,
    )
    return environment


def run_git(repository, *arguments):
    # Windows can check the files out with other line endings and modes, which would
    # change the revisions.
    options = ["-c", "core.autocrlf=input", "-c", "core.fileMode=false"]
    subprocess.run(
        ["git", *options, *arguments],
        cwd=repository,
        env=make_git_environment(),
        check=True,
    )


def remove_directory(path):
    """Remove a directory, even with the read-only files Git writes."""
    if not path.exists():
        return

    for file in path.rglob("*"):
        if file.is_file():
            file.chmod(stat.S_IREAD | stat.S_IWRITE)

    shutil.rmtree(path)


def list_versions(source):
    """List the directories of the versions, oldest first."""
    return sorted(
        (path for path in source.iterdir() if path.is_dir()),
        key=lambda path: [int(part) for part in path.name.split(".")],
    )


def generate(source):
    """Generate the repository of a source, with a tagged commit per version."""
    repository = GENERATED / source.name
    repository.mkdir(parents=True)
    run_git(repository, "init", "--quiet", "--initial-branch=main")

    for version in list_versions(source):
        tag = "v" + version.name

        # A version replaces everything the previous one held.
        run_git(repository, "rm", "-r", "--quiet", "--ignore-unmatch", ".")
        shutil.copytree(version, repository, dirs_exist_ok=True)

        run_git(repository, "add", "--all")
        run_git(repository, "commit", "--quiet", "--message", tag)
        run_git(repository, "tag", tag)

    print("Generated {}".format(repository))


def main():
    remove_directory(GENERATED)

    for source in sorted(ROOT.iterdir()):
        if source.is_dir() and not source.name.startswith((".", "__")):
            generate(source)


if __name__ == "__main__":
    main()
