def configure(project):

    # A dependency only has to be declared with `project.dependency()` to customize it.
    # Otherwise, its source and its version are enough.
    #
    # Customization example: To force the release variant of a library, even if the
    # project's variant is on debug, uncomment this and write the dependency's name in
    # `deps=` in `project.program()` below (`deps=["json", ...]`) instead of its URL:
    #
    # project.dependency(
    #     name="json",
    #     repository="https://github.com/nlohmann/json.git",
    #     version="^3.0.0",
    #     variant="release",
    # )

    # Here, neither library (GSL or JSON) has a Golem project file, therefore Golem
    # looks for a recipe in a cookbook, by the identity of the source:
    #
    # - When using a URL: The source's identity is composed, @json@nlohmann@github.com.
    #   Golem looks for a recipe with that name, then with shorter ones, and finds @json.
    # - When using an identity: The matching recipe found in the cookbook gives the URL
    #   where to fetch the source.
    #
    # The cookbook is ../cookbook here, as set in .golem/config.json. Without this
    # setting, it is Golem's default one: https://github.com/GolemCpp/recipes
    project.program(
        name="hello-dependencies",
        source=["src"],
        deps=[
            "https://github.com/nlohmann/json.git#^3.0.0",
            "@gsl@microsoft#^4.2.0",
        ],
    )
