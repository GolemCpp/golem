#include "logger.hpp"

#include <iostream>

#include <formatter_loud.hpp>

namespace sources::logger
{
    void log(const std::string &message)
    {
        std::cout << formatter::format_loud(message) << std::endl;
    }
}
