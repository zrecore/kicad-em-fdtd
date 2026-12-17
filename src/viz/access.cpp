#include "viz/access.hpp"

#include <cstdio>
#include <map>

namespace viz::access {

bool interactive(Role role) {
  switch (role) {
  case Role::Button:
  case Role::CheckBox:
  case Role::TextInput:
  case Role::ComboBox:
  case Role::Slider:
  case Role::Tab:
    return true;
  default:
    return false;
  }
}

const char* roleName(Role role) {
  switch (role) {
  case Role::Group:
    return "group";
  case Role::Label:
    return "text";
  case Role::Status:
    return "status";
  case Role::Button:
    return "button";
  case Role::CheckBox:
    return "checkbox";
  case Role::TextInput:
    return "textinput";
  case Role::ComboBox:
    return "combobox";
  case Role::Slider:
    return "slider";
  case Role::Tab:
    return "tab";
  case Role::ProgressBar:
    return "progressbar";
  case Role::Image:
    return "image";
  case Role::Heading:
    return "heading";
  case Role::TabList:
    return "tablist";
  case Role::TabPanel:
    return "tabpanel";
  case Role::List:
    return "list";
  }
  return "?";
}

void Tree::clear() {
  nodes_.clear();
  open_.clear();
  focus_ = kRootId;
}

void Tree::add(Node node) {
  if (node.id == 0) {
    std::uint64_t h = 1469598103934665603ull; // FNV-1a over role and name
    auto mix = [&](unsigned char c) { h = (h ^ c) * 1099511628211ull; };
    mix(static_cast<unsigned char>(node.role));
    for (const char c : node.slot.empty() ? node.name : node.slot)
      mix(static_cast<unsigned char>(c));
    std::uint64_t id = (h & 0xffffffffull) | (1ull << 40);
    while (find(id)) // the same name twice: the later one gets the next id
      ++id;
    node.id = id;
  }
  if (node.parent == 0 && !open_.empty())
    node.parent = open_.back();
  if (node.focused)
    focus_ = node.id;
  nodes_.push_back(std::move(node));
}

void Tree::beginGroup(Node node) {
  add(std::move(node));
  open_.push_back(nodes_.back().id);
}

// The nodes added next belong to the group around the one just ended.
void Tree::endGroup() {
  if (!open_.empty())
    open_.pop_back();
}

int Tree::depth(const Node& node) const {
  int d = 0;
  for (const Node* n = &node; n->parent != 0 && d < 64; ++d) {
    n = find(n->parent);
    if (!n)
      break;
  }
  return d;
}

const Node* Tree::find(std::uint64_t id) const {
  for (const Node& n : nodes_)
    if (n.id == id)
      return &n;
  return nullptr;
}

std::vector<std::string> Tree::problems() const {
  std::vector<std::string> out;
  for (const Node& n : nodes_)
    if (interactive(n.role) && n.name.empty())
      out.push_back(std::string(roleName(n.role)) + " without a name at " + std::to_string(int(n.x)) + "," +
                    std::to_string(int(n.y)));
  for (std::size_t i = 0; i < nodes_.size(); ++i) {
    const Node& n = nodes_[i];
    if (n.parent == 0)
      continue;
    bool earlier = false;
    for (std::size_t k = 0; k < i && !earlier; ++k)
      earlier = nodes_[k].id == n.parent;
    if (!earlier)
      out.push_back(std::string(roleName(n.role)) + " \"" + n.name +
                    "\" belongs to a group that is not an earlier node");
  }
  for (const std::uint64_t id : open_)
    if (const Node* g = find(id))
      out.push_back(std::string(roleName(g->role)) + " \"" + g->name + "\" was begun and never ended");
  return out;
}

std::string Tree::dump() const {
  std::string out;
  for (const Node& n : nodes_) {
    out += std::string(2 * static_cast<std::size_t>(depth(n)), ' ');
    out += roleName(n.role);
    if (n.role == Role::Heading)
      out += "(" + std::to_string(n.level) + ")";
    out += n.focused ? "*" : "";
    out += n.disabled ? " (unavailable)" : "";
    out += n.expanded == 1 ? " (open)" : n.expanded == 0 ? " (closed)" : "";
    out += n.checkable ? (n.checked ? " [x] " : " [ ] ") : " ";
    out += "\"" + n.name + "\"";
    if (!n.value.empty())
      out += " = \"" + n.value + "\"";
    if (n.numeric) {
      char range[96];
      std::snprintf(range, sizeof range, " [%g to %g, step %g]", n.minimum, n.maximum, n.step);
      out += range;
    }
    if (!n.help.empty())
      out += " (" + n.help + ")";
    out += "\n";
  }
  return out;
}

} // namespace viz::access
