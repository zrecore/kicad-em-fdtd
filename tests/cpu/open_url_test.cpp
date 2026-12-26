// BDD scenarios for the "Support this project" link (docs/ux.md, "Support this project", the user's request
// of 2026-12-26): the one donation URL the window and the usage text share, and the opener that hands a web
// address to the system's browser.
#include <catch2/catch_test_macros.hpp>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "app/open_url.hpp"
#include "app/support.hpp"

namespace {

// Sets an environment variable for this process (MSVC has no setenv: _putenv_s).
void setEnvVar(const char* name, const char* value) {
#if defined(_WIN32)
  _putenv_s(name, value);
#else
  setenv(name, value, 1);
#endif
}

// Removes an environment variable (_putenv_s with an empty value removes it on Windows).
void unsetEnvVar(const char* name) {
#if defined(_WIN32)
  _putenv_s(name, "");
#else
  unsetenv(name);
#endif
}

// The whole contents of a text file ("" when it does not exist).
std::string readAll(const std::filesystem::path& file) {
  std::ifstream in(file, std::ios::binary);
  return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

} // namespace

SCENARIO("The support link is the user's donation page, over https, defined once") {
  GIVEN("the URL the window and the usage text show") {
    const std::string url(app::kSupportUrl);
    THEN("it is the Ko-fi page the README and .github/FUNDING.yml name") {
      REQUIRE(url == "https://ko-fi.com/zrecore");
    }
    AND_THEN("the opener accepts it as a web address") {
      REQUIRE(app::isWebUrl(url));
    }
    AND_THEN("the note beside it is one short line (it must fit a 300-pixel pane in two lines at most)") {
      REQUIRE(!app::kSupportNote.empty());
      REQUIRE(app::kSupportNote.size() <= 80);
    }
  }
}

SCENARIO("Only a plain https address is handed to the system, never something it could read as an option") {
  GIVEN("addresses that are not a plain https link") {
    THEN("each is refused") {
      for (const char* bad :
           {"", "http://ko-fi.com/zrecore", "javascript:alert(1)", "file:///etc/passwd", "-a Calculator",
            "https://", "https://ko-fi.com/a b", "https://ko-fi.com/\"x\"", "https://ko-fi.com/x\ny",
            "https://ko-fi.com/x'y", "https://ko-fi.com/x\\y", "https://ko-fi.com/x`y"})
        REQUIRE_FALSE(app::isWebUrl(bad));
    }
  }
  WHEN("an address longer than 2000 characters is given") {
    const std::string longUrl = "https://ko-fi.com/" + std::string(2001, 'a');
    THEN("it is refused (no browser needs it, and a shell or argv limit could cut it)") {
      REQUIRE_FALSE(app::isWebUrl(longUrl));
    }
  }
  WHEN("a refused address is asked to be opened") {
    const std::string error = app::openUrl("javascript:alert(1)");
    THEN("nothing starts and the error says why") {
      REQUIRE(error.find("not an https address") != std::string::npos);
    }
  }
}

SCENARIO("The opener builds the system's command with the URL as one argument, never through a shell") {
  GIVEN("the support URL") {
    const std::string url(app::kSupportUrl);
    WHEN("the command for this platform is built") {
      const std::vector<std::string> argv = app::openUrlCommand(url);
#if defined(__APPLE__)
      THEN("it is /usr/bin/open with the URL as its only argument (a full path: no PATH lookup)") {
        REQUIRE(argv == std::vector<std::string>{"/usr/bin/open", url});
      }
#elif defined(_WIN32)
      THEN("it is empty: Windows opens it with ShellExecuteW, not a command") {
        REQUIRE(argv.empty());
      }
#else
      THEN("it is xdg-open with the URL as its only argument") {
        REQUIRE(argv == std::vector<std::string>{"xdg-open", url});
      }
#endif
    }
  }
}

SCENARIO("With EMFDTD_OPEN_URL_LOG set, opening a URL records it instead of starting a browser") {
  GIVEN("the log variable pointing at an empty file in the test scratch folder") {
    std::filesystem::create_directories(FDTD_TEST_TMP);
    const std::filesystem::path log = std::filesystem::path(FDTD_TEST_TMP) / "open_url_log.txt";
    std::ofstream(log, std::ios::trunc).close();
    setEnvVar("EMFDTD_OPEN_URL_LOG", log.string().c_str());
    WHEN("the support URL is opened twice") {
      const std::string first = app::openUrl(std::string(app::kSupportUrl));
      const std::string second = app::openUrl(std::string(app::kSupportUrl));
      unsetEnvVar("EMFDTD_OPEN_URL_LOG");
      THEN("both succeed and the log holds the URL once per press, one line each") {
        REQUIRE(first.empty());
        REQUIRE(second.empty());
        REQUIRE(readAll(log) == std::string(app::kSupportUrl) + "\n" + std::string(app::kSupportUrl) + "\n");
      }
    }
    WHEN("a refused address is opened") {
      const std::string error = app::openUrl("http://ko-fi.com/zrecore");
      unsetEnvVar("EMFDTD_OPEN_URL_LOG");
      THEN("it fails and nothing is recorded") {
        REQUIRE(!error.empty());
        REQUIRE(readAll(log).empty());
      }
    }
  }
}
