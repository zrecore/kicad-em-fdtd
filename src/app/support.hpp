// The project's donation link, in one place for the window's "Support this project" button and the usage text
// (`emfdtd` with no arguments). The user asked for it on 2026-12-26 ("donations help cover the cost of
// equipment, software development tools, and testing"); the README and .github/FUNDING.yml name the same
// page. Change it here only.
#pragma once
#include <string_view>

namespace app {

// The user's own Ko-fi page, where donations to the plugin's development go.
inline constexpr std::string_view kSupportUrl = "https://ko-fi.com/zrecore";

// The one line shown beside the link: what the donations pay for, in the user's words, shortened to fit a
// narrow pane.
inline constexpr std::string_view kSupportNote =
    "Donations help cover equipment, development tools and testing.";

} // namespace app
