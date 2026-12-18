#include <logger.hpp>
#include <metrics.hpp>

int main()
{
    sources::logger::log("hello from the logger");
    sources::metrics::count("requests", 42);

    return 0;
}
