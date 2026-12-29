# Sources for the examples

Small dummy projects the examples beside them may depend on.

| source                 | what it does                                       | project file                                     | declared by                                                  |
| ---------------------- | -------------------------------------------------- | ------------------------------------------------ | ------------------------------------------------------------ |
| [checks](checks)       | compares a value with the expected one             | `golemfile.py`                                   | [clock](clock), for its test program                         |
| [clock](clock)         | stamps a line                                      | `golemfile.py`                                   | [formatter](formatter), [metrics](metrics)                   |
| [formatter](formatter) | prefixes a message with a stamp, quietly or loudly | `golemfile.py`                                   | [logger](logger), [metrics](metrics)                         |
| [journal](journal)     | writes a line behind a prefix                      | `golemfile.py`                                   | [settings](settings), [../conflict-cycle](../conflict-cycle) |
| [letters](letters)     | converts letters to upper case                     | none, served by a [recipe](../cookbook/@letters) | [formatter](formatter)                                       |
| [logger](logger)       | writes a formatted line                            | `golemfile.py`                                   | [../lock](../lock)                                           |
| [metrics](metrics)     | writes a formatted count                           | `golemfile.py`                                   | [../lock](../lock)                                           |
| [settings](settings)   | reads a setting                                    | `golemfile.py`                                   | [journal](journal)                                           |

[journal](journal) and [settings](settings) depend on each other on purpose, so they can be neither resolved nor built.

Dependencies between these dummy projects are declared with relative paths:

```python
project.dependency(name="clock", directory="../clock", link="static")
```

For simplicity, they are built static so that none of them needs a macro to export its symbols on Windows.
