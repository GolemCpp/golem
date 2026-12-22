# Sources for the examples

Small dummy projects the examples beside them may depend on.

Each one is a Golem project of its own:

| source | what it does | declared by |
| --- | --- | --- |
| [clock](clock) | stamps a line | [formatter](formatter) |
| [formatter](formatter) | prefixes a message with a stamp, quietly or loudly | [logger](logger), [metrics](metrics) |
| [logger](logger) | writes a formatted line | [../lock](../lock) |
| [metrics](metrics) | writes a formatted count | [../lock](../lock) |

Dependencies between these dummy projects are declared with relative paths:

```python
project.dependency(name="clock", directory="../clock", link="static")
```

For simplicity, they are built static so that none of them needs a macro to export its symbols on Windows.
