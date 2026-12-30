#include "letters.hpp"

#include <algorithm>
#include <cctype>

namespace sources::letters
{
    std::string to_upper(const std::string &message)
    {
        std::string upper = message;
        std::transform(upper.begin(), upper.end(), upper.begin(), [](unsigned char letter) {
            return static_cast<char>(std::toupper(letter));
        });

        return upper;
    }
}
