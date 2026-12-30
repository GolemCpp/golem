# lock

Start a [clean session](#start-a-clean-session) to run commands, if needed.

## Dependency tree

The project has a dependency tree with a diamond.

```text
            ┌── logger ──┐             ┌── clock
hello-lock ─┤            ├─ formatter ─┤
            └── metrics ─┘             └── letters
                   │
                   └── numbers
```

Note that `letters` has no project file, so a recipe of the [local cookbook](../cookbook) serves it. [.golem/config.json](.golem/config.json) names that cookbook.

The sources of these dependencies are in [../sources](../sources), except `numbers`, which is a Git repository generated from [../repositories](../repositories).

## Build instructions

Generate the Git repository of `numbers`:

```bash
python ../repositories/generate.py
```

Build the program:

```bash
golem configure --variant=debug --cache-directory=cache
golem resolve
golem dependencies
golem build
```

## Inspect the lock file

`golem resolve` writes `golemfile.lock` at the root of the project, beside the `golemfile.py` it locks. Open it to inspect it.

### One lock per context

The context of a lock is defined by what it requires, found in `resolved_for`.

This field contains the values of every `when()` encountered in the tree that are relevant to separate build configurations. E.g. the compiler, the operating system, etc.

Here, the lock file holds a single lock.

### The lock's shape

In this lock, we have:

- `resolved_for` holds `osystem`, because the recipe of `letters` has a `when(osystem=...)`. It is the only field named by a condition the lock covers.
- `dependencies` contains the ids of `logger` and `metrics`, what the project declares.
- `entries` contains all the tree, what the project declared.

Each entry holds what was asked, `request`, and what that resolved to, `resolved`. In `resolved`:

- `conditioned_on` names the fields the conditions of the dependency test, and the ones below it. So every entry has `osystem`, except `clock` and `numbers`.
- `recipe` is only on `letters`, the other dependencies have their own project file.
- `version` is only on `numbers`, the only Git repository. It holds the tag that `^1.0.0` resolved to, `v1.1.0`, and its revision.
- `content` is on every other entry, because a copied directory has no revision.

### The diamond works thanks to the entry's id

The diamond is formed with both `logger` and `metrics` entries having for dependency the same **id** pointing to `formatter`.

This **id** is computed from the `request`. Since both `logger` and `metrics` request `formatter` the same way, they depend on the same entry, whatever they import since it's not part of the `request`.

### All the entry's exports are locked

A lock entry covers **everything** the dependency exports, whatever its consumers are importing.

But also, a lock entry **only** covers what the dependency exports. For example, `clock` has a test program, `clock-test`, which uses `checks` and has a `when(variant=...)`. Nothing exports this program, so `checks` isn't in the lock, and `variant` isn't in `resolved_for`.

As a consequence, unlike the dependency tree shown above that describes what the project consumes, the tree found in the lock is slightly different.

```text
            ┌── logger ──┐             ┌── letters
hello-lock ─┤            ├─ formatter ─┤
            └── metrics ─┘             └── clock
                 │ │                         │
                 │ └─────────────────────────┘
                 └── numbers
```

Indeed, `metrics` declares `clock` directly for `metrics-stamped`, but this library isn't imported by `hello-lock`.

### An override changes a version anywhere in the tree

`metrics` asks for `numbers` at `^1.0.0`. The project doesn't know about `numbers`, but its [overrides.json](overrides.json) can force another version, here `1.0.0`:

```bash
golem configure --variant=debug --cache-directory=cache --overrides-configuration=overrides.json
golem resolve
golem dependencies
golem build
```

In the lock, `numbers` is now asked at `1.0.0` and resolved to `v1.0.0`. The program shows the difference too, since only `1.1.0` separates the thousands:

```text
[2] 1,042 requests    without the override
[2] 1042 requests     with the override
```

## Inspect the cache

`built`, found on entries of the lock file, is the name of the sub-directory the dependency was built in cache. It is a digest of what the build was asked, what that resolved to, and the builds it depends on.

Each dependency was built in the cache, under its own key, its own build profile and the `built` name the lock holds for it. You can inspect what it looks like in the `cache` directory at the root of the project:

```text
cache/<resource>/<build-profile>/<built>/
├── golem/
│   └── resolution/
│       └── golemfile.lock     what this build was resolved against
├── manifest.json
├── bin/
├── include/
└── exports/
```

With cache minimization on, as it is by default, `<resource>` and `<build-profile>` are digests. Each level has its own manifest file describing its identity.

## Why this lock is not committed

Here, the dependencies are asked with relative paths, which resolve to an identity composed from where that directory is. So this project's lock is bound to the machine it was resolved on. But a project depending on repositories (e.g. on GitHub) has a lock that holds for every machine, of course.

## Start a clean session

To run the commands without the Golem environment variables that you may have set on your system:

```bash
# On Windows
clean-session

# On UNIX/Linux
./clean-session
```
