#pragma once

#include <string>

namespace sources::journal
{
    // Write a line, with the prefix found in settings.
    void write(const std::string &line);
}
