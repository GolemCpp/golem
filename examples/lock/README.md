# lock

Start a [clean session](#start-a-clean-session) to run commands, if needed.

## Dependency tree

The project has a dependency tree with a diamond.

```text
            ┌── logger ──┐
hello-lock ─┤            ├─ formatter ── clock
            └── metrics ─┘
```

Since `logger` and `metrics` ask for the exactly the same `formatter`, Golem resolves it once, builds it once, and both of them link that one build.

They do not take the same thing out of it. `logger` declares `imports="formatter-loud"` and `metrics` declares no import at all, which asks the formatter for its default export.

Note that if `formatter` was asked two different ways (e.g. another version, another `link`), then it would be two entries and two builds instead, which is a different scenario.

The sources of these dependencies are in [../sources](../sources).

## Build instructions

Build the program:

```bash
golem configure --variant=debug --cache-directory=cache
golem resolve
golem dependencies
golem build
```

## Inspect the lock file

`golem resolve` writes `golemfile.lock` at the root of the project, beside the `golemfile.py` it locks. Open it to inspect it.

A lock file holds one lock per context.

The context of a lock is defined by what it requires, the values of every `when()` encountered in the tree, with fields relevant to separate build configurations. So, `resolved_for` holds these relevant requirements, when encountered, such as the compiler, the operating system, etc.

Here, the lock file holds a single lock, in it:

- `resolved_for` is empty, because no project here uses `when()`, the context is neutral.
- `dependencies` contains the ids of `logger` and `metrics`, what the project declares.
- `entries` contains all the tree, what the project declared, `formatter` and `clock`.

Each entry holds what was asked, `request`, and what that resolved to, `resolved`.

The diamond is formed with both `logger` and `metrics` entries having for dependency the same **id** pointing to `formatter`. This **id** is computed from the `request`. Since both `logger` and `metrics` ask for `formatter` the same way, they depend on the same entry.

## Inspect the cache

`built`, found on entries of the lock file, is the name of the sub-directory the dependency was built in cache. It is a digest of all the configuration choices the build was asked, that is not already held by the parent directories.

`logger` and `metrics` carry the same `built` here, because neither is given a configuration, an option or an override, and both ask for the same `formatter`. But their parent directories are different.

Each dependency was built in the cache, under its own key, its own build profile and the `built` name the lock holds for it. You can inspect what it looks like in the `cache` directory at the root of the project:

```text
cache/<key>/linux~x86_64~gcc-15.2.0~sh~d~st~d/<built>/
├── golem/
│   └── resolution/
│       └── golemfile.lock     what this build was resolved against, its own subtree of the tree above
├── bin/
├── include/
└── exports/
```

With cache minimization on, as it is by default, `<key>` names the dependency's cache root with a digest. The `resource.json` beside the build profile holds the identity.

The file under a dependency's build directory is the same file in the small: the formatter's lock holds the clock, as the formatter asked for it.

## Why this lock is not committed

Here, the dependencies are declared with relative paths, which resolve to an identity composed from where that directory is. So this project's lock is bound to the machine it was resolved on. But a project depending on repositories has a lock that holds for every machine, of course.

## Start a clean session

To run the commands without the Golem environment variables that you may have set on your system:

```bash
# On Windows
clean-session

# On UNIX/Linux
./clean-session
```
