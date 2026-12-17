// KiCad's escaped names, as people see them. KiCad stores a net or label name with some characters replaced
// by a word in braces ("SDA{slash}20" for "SDA/20"), and the IPC API and so the snapshot carry that stored
// form; KiCad's own windows show the characters. The token list was read from KiCad 10.0.7's libkicommon (the
// strings in it, 2026-12-16), not from KiCad's source: amp, backslash, bar, colon, comma, dblquote, gt, lt,
// return, slash, space, tab.
#pragma once

#include <array>
#include <string>
#include <string_view>
#include <utility>

namespace board {

// `text` with each KiCad escape token replaced by its character ("{slash}" to "/"), for display only: a name
// keeps its stored form everywhere it identifies a net (the snapshot, the sidecar selections, --nets),
// because two stored names can read the same once shown ("/A{slash}B" and the hierarchical "/A/B").
// "{return}" and "{tab}" become a space so a name stays on one line. An unknown or unclosed brace is kept.
inline std::string kicadDisplayText(std::string_view text) {
  static constexpr std::array<std::pair<std::string_view, std::string_view>, 12> tokens{{
      {"{amp}", "&"},
      {"{backslash}", "\\"},
      {"{bar}", "|"},
      {"{colon}", ":"},
      {"{comma}", ","},
      {"{dblquote}", "\""},
      {"{gt}", ">"},
      {"{lt}", "<"},
      {"{return}", " "},
      {"{slash}", "/"},
      {"{space}", " "},
      {"{tab}", " "},
  }};
  std::string out;
  out.reserve(text.size());
  for (std::size_t i = 0; i < text.size();) {
    bool replaced = false;
    if (text[i] == '{')
      for (const auto& [token, character] : tokens)
        if (text.substr(i).starts_with(token)) {
          out += character;
          i += token.size();
          replaced = true;
          break;
        }
    if (!replaced)
      out += text[i++];
  }
  return out;
}

} // namespace board
