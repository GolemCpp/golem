def configure(project):

    project.dependency(name="logger", directory="../sources/logger", link="static")
    project.dependency(name="metrics", directory="../sources/metrics", link="static")

    project.program(
        name="hello-lock",
        source=["src"],
        deps=["logger", "metrics"],
        cxx_standard=17,
    )
