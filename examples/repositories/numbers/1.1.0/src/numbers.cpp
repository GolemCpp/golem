#include "numbers.hpp"

namespace repositories::numbers
{
    std::string write(int number)
    {
        std::string written = std::to_string(number);
        const int first_digit = number < 0 ? 1 : 0;

        for (int position = static_cast<int>(written.size()) - 3; position > first_digit; position -= 3)
        {
            written.insert(static_cast<std::size_t>(position), ",");
        }

        return written;
    }
}
