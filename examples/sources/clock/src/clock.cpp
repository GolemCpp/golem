#include "clock.hpp"

namespace sources::clock
{
    namespace
    {
        int stamped{};
    }

    std::string stamp()
    {
        return "[" + std::to_string(++stamped) + "]";
    }
}
