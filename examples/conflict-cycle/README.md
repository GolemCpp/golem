# conflict-cycle

Start a [clean session](#start-a-clean-session) to run commands, if needed.

This project cannot be resolved, on purpose. It shows how Golem refuses dependencies that form a cycle.

## Dependency tree

```text
hello-cycle ─ journal ─ settings ─ journal (here is the cycle)
```

This project cannot be resolved, on purpose. It shows how Golem refuses dependencies that form a cycle.

The sources of these dependencies are in [../sources](../sources).

## Resolve the project

```bash
golem configure --variant=debug --cache-directory=cache
golem resolve
```

`golem resolve` fails and prints the cycle, with the full location of each source:

```text
RuntimeError: The dependencies form a cycle: root project -> file:///.../sources/journal -> file:///.../sources/settings -> file:///.../sources/journal
Hint: the cycle is formed by the resolved chain of exports and imports between projects.
```

Failure results in getting no `golemfile.lock`.

## Start a clean session

To run the commands without the Golem environment variables that you may have set on your system:

```bash
# On Windows
clean-session

# On UNIX/Linux
./clean-session
```
