"""
The toolchain a build was configured for, as a value rather than a `c4che/`.

When a project (parent) processes its dependencies (child), here is what happens:

1. A parent's configure finds its compiler and settles its arch. Then it hands down
both as `--resolved-compiler` and `--resolved-arch`.

2. A child's resolve uses them. No configure is performed yet.

3. A child's configure, needed before a build, must agree with what the parent handed
down before.

The root project has no parent, so nothing is told and nothing is checked. Its resolve
reads the `c4che/` its own configure wrote.
"""

from dataclasses import dataclass

from waflib.ConfigSet import ConfigSet

from golemcpp.golem import target_platform


def parse_compiler(value):
    """
    Parse the compiler name and version out of `gcc-15.2.0`, as `compiler()` renders it.

    The split is on the last `-`, since `clang-cl-17.0.1` has two.

    The version is returned the way `GOLEM_CC_VERSION` holds it, a tuple of strings.
    """
    name, separator, version = value.rpartition("-")
    if not separator or not name or not version:
        raise ValueError(
            "A resolved compiler is spelled <name>-<version>, got {!r}".format(value)
        )
    return name, tuple(version.split("."))


@dataclass(frozen=True)
class ResolvedToolchain:
    # As `compiler()` renders it: <name>-<version>, the build profile's compiler field.
    compiler: str
    # Canonical, the way `restore_options_env` normalizes one read back from
    # `c4che/`, so nothing downstream parses it again.
    arch: str

    def __post_init__(self):
        parse_compiler(self.compiler)
        if not self.arch:
            raise ValueError(
                "A resolved toolchain needs both its compiler and its arch, "
                "got {!r} and nothing".format(self.compiler)
            )
        object.__setattr__(self, "arch", target_platform.normalize_arch(self.arch))

    @classmethod
    def from_options(cls, options):
        """
        Get the toolchain a parent told this build, None when none did.

        Two options carry it:
        - `--resolved-compiler`, which only a parent ever passes
        - `--resolved-arch`, which a parent passes too, and which a project's own
          configure settles and persists for itself, the root's included

        So the compiler is what names a told pair, and an arch standing alone is a
        project reading back what it settled.

        Not `--arch`, since that one is the request a configure confirms.
        """
        if not options.resolved_compiler:
            # No toolchain, because there is no parent who resolved the compiler for us.
            return None
        if not options.resolved_arch:
            # When there is a resolved compiler, there is a parent, and therefore a
            # resolved arch is expected. Finding none is an error.
            raise ValueError(
                "--resolved-compiler and --resolved-arch travel together: the "
                "parent settles both at configure and hands both down"
            )
        return cls(compiler=options.resolved_compiler, arch=options.resolved_arch)

    @classmethod
    def from_configure(cls, env, arch):
        """
        What this configure found:
        - the compiler waf probed into the env
        - the arch settled against it
        """
        return cls(
            compiler=env.CXX_NAME + "-" + ".".join(env.GOLEM_CC_VERSION), arch=arch
        )

    def environment(self):
        """
        The `ConfigSet` a resolve reads the compiler from.

        `CXX_NAME` and `GOLEM_CC_VERSION` are all what the condition evaluations
        and the build profile read.

        waf's own `CC_VERSION` and `MSVC_VERSION` stay empty, nothing in a resolve
        compiles anything.
        """
        name, version = parse_compiler(self.compiler)
        env = ConfigSet()
        env.CXX_NAME = name
        env.GOLEM_CC_VERSION = version
        return env

    def disagreements(self, other):
        """
        Where this toolchain differs from `other`, as `(name, mine, theirs)` triples,
        empty when they agree.
        """
        found = []
        if self.compiler != other.compiler:
            found.append(("the compiler", self.compiler, other.compiler))
        if self.arch != other.arch:
            found.append(("the architecture", self.arch, other.arch))
        return found
