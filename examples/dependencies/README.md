# dependencies

Start a [clean session](#start-a-clean-session) to run commands, if needed.

## Controlling dependencies globally

To showcase how `overrides.json` work, we suggest you to build this project without and with it.

And each time, have a look at `golemfile.lock`, the lock `golem resolve` writes at the root of the project. It holds every dependency of the project, what each one asked and what it resolved to. [../lock](../lock) is the example about that file.

The project uses the JSON library and the GSL. Currently, `overrides.json` is forcing the JSON library to `3.10.0`, while the `golemfile.py` is asking for `^3.0.0`. It says nothing about the GSL, which is resolved to the same version in both cases.

### Without overrides.json

```bash
golem configure
golem resolve
golem dependencies
golem build
```

In the lock, the JSON library is resolved to `3.12.0`, latest available version today when resolving `^3.0.0`.

### With overrides.json

```bash
golem configure --overrides-configuration=overrides.json
golem resolve
golem dependencies
golem build
```

In the lock, the JSON library is resolved to `3.10.0`, exactly the version forced by `overrides.json`. `overrides.json` beside the lock records what did it.

## Start a clean session

To run the commands without the Golem environment variables that you may have set on your system:

```bash
# On Windows
clean-session

# On UNIX/Linux
./clean-session
```

## Where the recipes come from

This example depends on libraries that do not ship a Golem project file, so Golem needs a recipe for each. It reads them from [../cookbook](../cookbook) rather than from the published cookbook, which [.golem/config.json](.golem/config.json) says:

```json
{ "cookbooks.locations": "directory+../cookbook" }
```

If you copy this example somewhere else, Golem will report that it cannot find the cookbook, so either take [../cookbook](../cookbook) with it or delete the setting to fall back on the published one.
