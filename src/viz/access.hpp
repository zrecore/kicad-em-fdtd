// The accessibility tree of the window: what a screen reader is told about each control and piece of text.
// The UI records a node per widget every frame it is wanted; a platform adapter (screen_reader.hpp) hands the
// tree to VoiceOver, Narrator or Orca. Nothing here depends on a platform or on ImGui, so it is tested alone.
#pragma once
#include <cstdint>
#include <string>
#include <vector>

namespace viz::access {

enum class Role {
  Group,
  Label,
  Status,
  Button,
  CheckBox,
  TextInput,
  ComboBox,
  Slider,
  Tab,
  ProgressBar,
  Image,
  // Structure (2026-12-17): new roles go last, because a node's default id hashes its role's number.
  Heading,  // a section title; `level` 1 to 6
  TabList,  // the strip of tabs; its Tab nodes are its children
  TabPanel, // what the selected tab shows
  List      // a list of items (the model's notes), named with its count
};

// Controls the user can operate must have a name; text and images are read as they are.
bool interactive(Role role);
const char* roleName(Role role);

struct Node {
  std::uint64_t id = 0;     // 0: derived from the role and `slot` or name (stable across frames)
  std::uint64_t parent = 0; // the group it is in; 0: the open group (Tree::beginGroup), else the window
  Role role = Role::Label;
  std::string name;                 // what it is called ("Band start")
  std::string value;                // what it holds ("2.4 GHz", "on")
  std::string help;                 // the longer explanation
  std::string key;                  // the setting it edits, when a screen reader may set its value
  std::string slot;                 // a node whose text changes (a status line): its id comes from this
  float x = 0, y = 0, w = 0, h = 0; // window points, top-left origin
  bool focused = false, selected = false, checkable = false, checked = false, live = false;
  bool urgent = false;    // with `live`: read out at once (an error), not when the reader is idle
  bool disabled = false;  // drawn greyed out: announced as unavailable
  bool focusable = false; // an item the keyboard can be on: a screen reader may move the focus to it
  int expanded = -1;      // a section that opens and closes: 1 open, 0 closed; -1 not one
  int level = 0;          // Heading: 1 to 6
  // A number the control holds (a slider), with its range and one step of Increment or Decrement.
  bool numeric = false;
  double number = 0, minimum = 0, maximum = 0, step = 0;
  bool operator==(const Node&) const = default;
};

constexpr std::uint64_t kRootId = 1;

class Tree {
public:
  void clear();
  // Adds a node; one without an id gets a stable hash of role and slot or name (repeats get a counter). Its
  // parent is the innermost open group unless it names one.
  void add(Node node);
  // Adds a node that the following nodes belong to, until endGroup(): a pane, a tab list, a tab panel, a
  // list.
  void beginGroup(Node node);
  // Closes the innermost group begun; the nodes after it belong to the group around it again.
  void endGroup();
  // A node's depth below the window (0: a child of the window).
  int depth(const Node& node) const;
  const std::vector<Node>& nodes() const { return nodes_; }
  std::uint64_t focus() const { return focus_; }
  const Node* find(std::uint64_t id) const;
  Node& mutableBack() { return nodes_.back(); } // adjust the node just added (state known only after it)
  bool operator==(const Tree& o) const { return focus_ == o.focus_ && nodes_ == o.nodes_; }

  // What a screen reader could not use: a control without a name (announced as just "button"), a node whose
  // parent is not an earlier node, a group never closed.
  std::vector<std::string> problems() const;
  // One line per node, indented by depth, for tests and the --ui-a11y-dump option.
  std::string dump() const;

private:
  std::vector<Node> nodes_;
  std::vector<std::uint64_t> open_; // groups begun and not yet ended, innermost last
  std::uint64_t focus_ = kRootId;
};

// A request from the assistive technology.
struct Action {
  enum class Kind { Click, Focus, SetValue, Increment, Decrement } kind = Kind::Click;
  std::uint64_t id = 0;
  std::string text; // SetValue
};

} // namespace viz::access
