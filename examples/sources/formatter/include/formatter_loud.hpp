#pragma once

#include <string>

namespace sources::formatter
{
    // Prefix a message with the clock's stamp, in upper case.
    std::string format_loud(const std::string &message);
}
