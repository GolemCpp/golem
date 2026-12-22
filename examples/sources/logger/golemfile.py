def configure(project):

    # Asking an import asks the formatter a matching export specifically.
    project.dependency(
        name="formatter",
        directory="../formatter",
        link="static",
        imports="formatter-loud",
    )

    project.library(
        name="logger",
        includes=["include"],
        source=["src"],
        deps=["formatter"],
        cxx_standard=17,
    )

    project.export(name="logger", includes=["include"], deps=["formatter"])
