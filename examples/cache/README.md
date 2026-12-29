# cache

Start a [clean session](#start-a-clean-session) to run commands, if needed.

## Controlling the locations

First, generate the Git repository of `numbers`, one of the two dependencies:

```bash
python ../repositories/generate.py
```

To showcase how to control where dependencies get cached, we suggest to run the following:

```bash
golem configure --cache-directory=cache-default --additional-cache-directory="cache-cookbook=.*cookbook$" --additional-cache-directory="cache-numbers=.*numbers$"
golem resolve
golem dependencies
golem build
```

This will create 3 cache directories:

- `cache-cookbook` will contain any source matching `.*cookbook$`  
  Such as [../cookbook](../cookbook), the local cookbook this example reads its recipes from
- `cache-numbers` will contain any source matching `.*numbers$`  
  Such as `../repositories/generated/numbers`, the repository generated above
- `cache-default` will contain any dependency not matched by other cache rules  
  Such as [../sources/letters](../sources/letters), a local directory

By default, the cache resolution policy is set on `strict`, which forces dependencies to be stored or found in the the first cache directory matching explicitly the source.

If we set the cache resolution policy to `weak`, a dependency is allowed to be found in other caches matching the source, or the default cache.

To illustrate this behavior, we suggest to run the following:

```bash
golem configure --cache-directory=cache-default --additional-cache-directory="cache-cookbook=.*cookbook$" --additional-cache-directory="cache-numbers=.*numbers$" --additional-cache-directory="cache-letters=.*letters$" --cache-resolution-policy=weak
golem resolve
golem dependencies
golem build
```

`cache-letters` is added and can contain any source matching `.*letters$`, such as [../sources/letters](../sources/letters). But since the cache resolution policy is set on `weak`, `letters` can be found in other cache directories, therefore Golem picks it from `cache-default`.

Switching the cache resolution policy to `strict`, or removing the option (since the default value is `strict`) will impose to find `letters` in `cache-letters`. Therefore, this missing cache directory will be created. The `letters` in `cache-default` is ignored.

To illustrate this behavior, we suggest to run the following:

```bash
golem configure --cache-directory=cache-default --additional-cache-directory="cache-cookbook=.*cookbook$" --additional-cache-directory="cache-numbers=.*numbers$" --additional-cache-directory="cache-letters=.*letters$" --cache-resolution-policy=strict
golem resolve
golem dependencies
golem build
```

## Start a clean session

To run the commands without the Golem environment variables that you may have set on your system:

```bash
# On Windows
clean-session

# On UNIX/Linux
./clean-session
```

## Where the recipes come from

`letters` does not ship a Golem project file, so Golem needs a recipe for it. It reads it from [../cookbook](../cookbook) rather than from the published cookbook, which [.golem/config.json](.golem/config.json) says:

```json
{ "cookbooks.locations": "directory+../cookbook" }
```

If you copy this example somewhere else, Golem will report that it cannot find the cookbook, so either take [../cookbook](../cookbook) with it or delete the setting to fall back on the published one.
