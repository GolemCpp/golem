def configure(project):

    project.library(
        name="mylib",
        includes=["mylib/include"],
        source=["mylib/src"],
        defines=["FOO_API_EXPORT"],
    )

    project.export(name="mylib", includes=["mylib/include"], defines=["FOO_API_IMPORT"])

    # @json is the identity of a source. Golem looks for a recipe with that name in a
    # cookbook, and the recipe gives the URL of the repository and how to build it.
    #
    # The cookbook is ../cookbook here, as set in .golem/config.json. Without this
    # setting, it is Golem's default one, https://github.com/GolemCpp/recipes, where the
    # equivalent recipe is reachable with @json@nlohmann.
    project.program(name="hello-minimal", source=["src"], use=["mylib"], deps=["@json"])
