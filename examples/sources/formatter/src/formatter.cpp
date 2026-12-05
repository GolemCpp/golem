#include "formatter.hpp"

#include <clock.hpp>

namespace sources::formatter
{
    std::string format(const std::string &message)
    {
        return clock::stamp() + " " + message;
    }
}
