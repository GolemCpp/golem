def configure(project):

    project.dependency(name="letters", directory="../sources/letters", link="static")

    project.dependency(
        name="numbers",
        repository="../repositories/generated/numbers",
        version="^1.0.0",
        link="static",
    )

    project.program(
        name="hello-cache",
        source=["src"],
        deps=["letters", "numbers"],
        cxx_standard=17,
    )
