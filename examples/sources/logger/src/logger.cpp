#include "logger.hpp"

#include <iostream>

#include <formatter.hpp>

namespace sources::logger
{
    void log(const std::string &message)
    {
        std::cout << formatter::format(message) << std::endl;
    }
}
