#pragma once

#include <string>

namespace sources::formatter
{
    // Prefix a message with the clock's stamp.
    std::string format(const std::string &message);
}
