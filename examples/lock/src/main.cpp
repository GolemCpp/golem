#include <logger.hpp>
#include <metrics.hpp>

int main()
{
    sources::logger::log("hello from the logger");
    sources::metrics::count("requests", 1042);

    return 0;
}
