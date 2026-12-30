# Repositories for the examples

Small dummy Git repositories the examples beside them may depend on.

Unlike the directories in [../sources](../sources), they can have versions.

Generate them:

```bash
python generate.py
```

They are written in `generated/`, which Git ignores. Run the script again after changing anything here, it generates them from scratch.

| repository         | what it does              | versions                                                             | used by                                             |
| ------------------ | ------------------------- | -------------------------------------------------------------------- | --------------------------------------------------- |
| [numbers](numbers) | converts a number to text | `1.0.0` writes only the digits, `1.1.0` also separates the thousands | [metrics](../sources/metrics), [../cache](../cache) |

## Why generate repositories?

To keep the examples self-sufficient. Otherwise, they would depend on external repositories, which requires the network.

Certain examples do use external repositories, since it is a use case that needs to be showcased, but the idea is to limit this to just a few examples.