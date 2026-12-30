#include "formatter_loud.hpp"

#include <clock.hpp>
#include <letters.hpp>

namespace sources::formatter
{
    std::string format_loud(const std::string &message)
    {
        return clock::stamp() + " " + letters::to_upper(message);
    }
}
