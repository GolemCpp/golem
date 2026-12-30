#pragma once

#include <string>

namespace sources::settings
{
    // Read a setting. An unknown one is reported in the journal, and reads as empty.
    std::string read(const std::string& name);
}
