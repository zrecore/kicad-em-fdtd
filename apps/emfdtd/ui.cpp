#include "ui.hpp"
#include "imgui_internal.h"

#include <algorithm>
#include <cmath>
#include <complex>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <numbers>
#include <span>
#include <sstream>

#include "app/card_guard.hpp"
#include "app/durable_file.hpp"
#include "app/open_url.hpp"
#include "app/phasor_feed.hpp"
#include "app/results.hpp"
#include "app/selection_store.hpp"
#include "app/support.hpp"
#include "board/kicad_text.hpp"
#include "board/netwalk.hpp"
#include "core/parallel.hpp"
#include "core/resources.hpp"
#include "fdtd/impedance.hpp"
#include "fdtd/sparam.hpp"
#include "imgui.h"
#include "viz/a11y.hpp"
#include "viz/colormap.hpp"
#include "viz/plot_text.hpp"
#include "viz/poynting.hpp"
#include "viz/theme.hpp"
#include "viz/triangulate.hpp"
#include "viz/ui_fonts.hpp"
#include "viz/view_axes.hpp"
#include "viz/vtk_export.hpp"
#include "viz_vk/gpu_volume.hpp"

namespace fs = std::filesystem;

namespace ui {
namespace {

// Layout sizes are written for the default text size; the font is 16 px at 100 %, so this scales them with
// it.
float px(float v) {
  return v * ImGui::GetFontSize() / 16.0f;
}

// A fixed-width control never wider than the room left in its pane, so a narrow window shrinks it instead of
// clipping it.
float fitW(float w) {
  return std::min(w, std::max(px(60), ImGui::GetContentRegionAvail().x));
}

// Is there room left on the current line, after the last item, for something `need` pixels wide?
bool fitsOnLine(float need) {
  const float right = ImGui::GetCursorScreenPos().x + ImGui::GetContentRegionAvail().x;
  return right - ImGui::GetItemRectMax().x - ImGui::GetStyle().ItemSpacing.x >= need;
}

// Width a checkbox with this label needs.
float checkboxWidth(const char* label) {
  return ImGui::GetFrameHeight() + ImGui::GetStyle().ItemInnerSpacing.x +
         ImGui::CalcTextSize(label, nullptr, true).x;
}

// Continue on this line if `need` pixels are left, otherwise start a new row: rows of controls flow like
// text.
void flowSameLine(float need) {
  if (fitsOnLine(need))
    ImGui::SameLine();
}

// Keep the next button on this line only if it fits, otherwise let it start a new row (nothing runs off the
// pane).
void sameLineIfFits(const char* label) {
  if (fitsOnLine(ImGui::CalcTextSize(label, nullptr, true).x + 2 * ImGui::GetStyle().FramePadding.x))
    ImGui::SameLine();
}

// ---- accessibility tree
// ------------------------------------------------------------------------------------ Each widget records
// what it is for a screen reader straight after it is drawn. The tree is only built while an assistive
// technology is attached (gTree is null otherwise), so this costs nothing for other users.
viz::access::Tree* gTree = nullptr;

// A request from a screen reader (Ui::perform), carried out when its control is drawn, so it works on a
// control scrolled out of its pane: Focus moves the keyboard there; Click first scrolls it into view, then
// presses its centre once it is inside the pane's visible area; Increment and Decrement are applied by the
// slider helpers. `frames` drops a request whose control is not drawn any more.
struct AccessRequest {
  std::uint64_t id = 0;
  viz::access::Action::Kind kind = viz::access::Action::Kind::Click;
  int stage = 0, frames = 0;
};
AccessRequest gRequest;
std::optional<ImVec2> gPressAt; // where Ui::frame presses next (a request's control, now visible)

// Carries out gRequest when the item just drawn is its control (called from note()).
void serveRequest(std::uint64_t id) {
  using Kind = viz::access::Action::Kind;
  if (gRequest.id != id || (gRequest.kind != Kind::Click && gRequest.kind != Kind::Focus))
    return;
  ImGuiContext& g = *ImGui::GetCurrentContext();
  ImGuiWindow* window = ImGui::GetCurrentWindow();
  if (gRequest.stage == 0) {
    ImGui::ScrollToItem(ImGuiScrollFlags_KeepVisibleCenterY);
    ImGui::SetFocusID(ImGui::GetItemID(), window);
    g.NavCursorVisible = true; // the focus ring follows the screen reader's cursor
    g.NavHighlightItemUnderNav = true;
    if (gRequest.kind == Kind::Focus) {
      gRequest = {};
      return;
    }
    gRequest.stage = 1; // press on a later frame, once the scroll has moved it into view
    return;
  }
  const ImVec2 a = ImGui::GetItemRectMin(), b = ImGui::GetItemRectMax();
  const ImVec2 centre{(a.x + b.x) / 2, (a.y + b.y) / 2};
  if (window->ClipRect.Contains(centre)) {
    gPressAt = centre;
    gRequest = {};
  }
}

std::string visibleName(const char* label) { // "Run##id" is announced as "Run"
  std::string s = label;
  const auto hash = s.find("##");
  return hash == std::string::npos ? s : s.substr(0, hash);
}

// A control's node id: ImGui's id of it, kept apart from the ids the tree derives for text (bit 40).
std::uint64_t controlId(ImGuiID id) {
  return (std::uint64_t{1} << 32U) | id;
}

// Keys a picture takes while it has the keyboard focus: the arrows (Shift for the 3D pan), + and -, Home.
constexpr ImGuiKey kViewKeys[] = {ImGuiKey_LeftArrow, ImGuiKey_RightArrow,     ImGuiKey_UpArrow,
                                  ImGuiKey_DownArrow, ImGuiKey_Equal,          ImGuiKey_Minus,
                                  ImGuiKey_KeypadAdd, ImGuiKey_KeypadSubtract, ImGuiKey_Home};

// For the item just drawn (a picture or a plot): while it has the keyboard focus it owns `keys`, so the
// arrows move the picture or the plot's cursor instead of moving the focus away; Tab still leaves it. It
// draws a focus ring inside its edge. True while focused.
bool ownKeys(std::span<const ImGuiKey> keys) {
  if (!ImGui::IsItemFocused())
    return false;
  for (const ImGuiKey k : keys)
    ImGui::SetKeyOwner(k, ImGui::GetItemID());
  // Its own ring, inside the edge: the picture is drawn under the UI layer, and ImGui hides its focus ring
  // after a mouse click and while the arrows belong to the view, so without this nothing showed where the
  // keyboard was (2026-12-17, screenshot of the focused slice).
  const float t = std::max(2.0f, ImGui::GetStyle().FrameBorderSize * 2);
  ImGui::GetWindowDrawList()->AddRect({ImGui::GetItemRectMin().x + t, ImGui::GetItemRectMin().y + t},
                                      {ImGui::GetItemRectMax().x - t, ImGui::GetItemRectMax().y - t},
                                      ImGui::GetColorU32(ImGuiCol_NavCursor), 0, 0, t);
  return true;
}

// ownKeys for the slice and the 3D view.
bool viewOwnsKeys() {
  return ownKeys(kViewKeys);
}

// Whether `key` was pressed (or repeats) for the focused view just drawn.
bool viewKey(ImGuiKey key) {
  return ImGui::IsKeyPressed(key, ImGuiInputFlags_Repeat, ImGui::GetItemID());
}

// The arrows pressed this frame as a drag of `step` pixels, the way a mouse drag of the picture shows the
// side the arrow points to (Left shows what is left: a drag to the right).
ImVec2 arrowStep(float step) {
  ImVec2 d{0, 0};
  if (viewKey(ImGuiKey_LeftArrow))
    d.x += step;
  if (viewKey(ImGuiKey_RightArrow))
    d.x -= step;
  if (viewKey(ImGuiKey_UpArrow))
    d.y += step;
  if (viewKey(ImGuiKey_DownArrow))
    d.y -= step;
  return d;
}

// The readout cursor of a plot whose InvisibleButton is the item just drawn, over the points `first` to
// `last` (indices into the plot's sweep): while hovered, the point nearest the mouse, `distance(i)` being
// point i's distance in pixels from the pointer; with the keyboard focus, the arrows move it one point, Page
// Up and Page Down a tenth of the points, Home and End to the ends (the plot keeps those keys; Tab leaves
// it). `cursor` keeps the point between frames (-1: none yet; the keyboard starts at `start`). Returns the
// point to show, or -1 when the plot is neither hovered nor focused.
template <class Distance>
int plotCursorOver(int& cursor, std::size_t start, int first, int last, Distance distance) {
  // The mouse only: ImGui also reports the keyboard-focused item as hovered, which put the cursor where the
  // pointer was (nowhere, so the first point) whatever key was pressed.
  const bool hovered = ImGui::IsItemHovered(ImGuiHoveredFlags_NoNavOverride);
  if (hovered) {
    int nearest = first;
    for (int i = first + 1; i <= last; ++i)
      if (distance(i) < distance(nearest))
        nearest = i;
    cursor = nearest;
  }
  static constexpr ImGuiKey plotKeys[] = {ImGuiKey_LeftArrow, ImGuiKey_RightArrow, ImGuiKey_PageUp,
                                          ImGuiKey_PageDown,  ImGuiKey_Home,       ImGuiKey_End};
  const bool focused = ownKeys(plotKeys);
  if (focused) {
    if (cursor < 0)
      cursor = static_cast<int>(start);
    const int jump = std::max(1, (last - first + 1) / 10);
    if (viewKey(ImGuiKey_LeftArrow))
      --cursor;
    if (viewKey(ImGuiKey_RightArrow))
      ++cursor;
    if (viewKey(ImGuiKey_PageDown))
      cursor -= jump;
    if (viewKey(ImGuiKey_PageUp))
      cursor += jump;
    if (viewKey(ImGuiKey_Home))
      cursor = first;
    if (viewKey(ImGuiKey_End))
      cursor = last;
  }
  if (!focused && !hovered)
    return -1;
  cursor = std::clamp(cursor, first, last);
  return cursor;
}

// plotCursorOver for a plot against frequency, its points at screen x `xs`: only points between `left` and
// `right` (the plot's edges) are reached, since a saved run's sweep can be wider than the axis, and the mouse
// picks by x alone. Returns -1 also when no point is inside.
int plotCursor(const std::vector<float>& xs, int& cursor, std::size_t start, float left, float right) {
  int first = -1, last = -1;
  const int count = static_cast<int>(xs.size());
  for (int i = 0; i < count; ++i)
    if (const float x = xs[static_cast<std::size_t>(i)]; x >= left - 0.5f && x <= right + 0.5f) {
      if (first < 0)
        first = i;
      last = i;
    }
  if (first < 0)
    return -1;
  const float mx = ImGui::GetIO().MousePos.x;
  return plotCursorOver(cursor, start, first, last,
                        [&](int i) { return std::abs(xs[static_cast<std::size_t>(i)] - mx); });
}

// Zoom steps asked for this frame: + (or keypad +) in, - out.
int zoomSteps() {
  return (viewKey(ImGuiKey_Equal) || viewKey(ImGuiKey_KeypadAdd) ? 1 : 0) -
         (viewKey(ImGuiKey_Minus) || viewKey(ImGuiKey_KeypadSubtract) ? 1 : 0);
}

// Records the last item drawn. `id` is ImGui's, so it stays the same while the control exists.
void note(viz::access::Role role, std::string name, std::string value = {}, std::string help = {},
          std::string key = {}) {
  if (!gTree)
    return;
  viz::access::Node n;
  n.id = controlId(ImGui::GetItemID());
  n.role = role;
  n.name = std::move(name);
  n.value = std::move(value);
  n.help = std::move(help);
  n.key = std::move(key);
  const ImVec2 a = ImGui::GetItemRectMin(), b = ImGui::GetItemRectMax();
  n.x = a.x;
  n.y = a.y;
  n.w = b.x - a.x;
  n.h = b.y - a.y;
  n.focused = ImGui::IsItemFocused() || ImGui::IsItemActive();
  n.focusable = true;
  n.disabled =
      (static_cast<unsigned>(ImGui::GetItemFlags()) & static_cast<unsigned>(ImGuiItemFlags_Disabled)) != 0;
  serveRequest(n.id);
  gTree->add(std::move(n));
}

// The test aid EMFDTD_TEST_CARD_ALARM="RULE,stop|warn,WATTS_X10|-,DEGC_X10|-" (e.g. "2,stop,-,880"): a card
// guard alarm the window shows from its start, so scripts/ui_card_guard_check.sh can check the alarm's text
// in the screenshot and the accessibility tree without a card (the window cannot run a TinyGPU card yet; the
// precedent is EMFDTD_TEST_HOST_RAM). It changes only what is shown, never a run. Nothing when unset or
// malformed.
std::optional<sim::DeviceAlarm> testCardAlarm() {
  const char* text = std::getenv("EMFDTD_TEST_CARD_ALARM");
  if (!text || !*text)
    return std::nullopt;
  std::vector<std::string> parts;
  std::string cur;
  for (const char* c = text;; ++c) {
    if (*c == ',' || *c == '\0') {
      parts.push_back(cur);
      cur.clear();
      if (*c == '\0')
        break;
    } else {
      cur += *c;
    }
  }
  if (parts.size() != 4 || (parts[1] != "stop" && parts[1] != "warn"))
    return std::nullopt;
  const auto number = [](const std::string& s) -> std::optional<int> {
    if (s == "-" || s.empty())
      return std::nullopt;
    char* end = nullptr;
    const long v = std::strtol(s.c_str(), &end, 10);
    return end && *end == '\0' ? std::optional<int>(static_cast<int>(v)) : std::nullopt;
  };
  const auto rule = number(parts[0]);
  if (!rule)
    return std::nullopt;
  sim::DeviceAlarm a;
  a.rule = *rule;
  a.stop = parts[1] == "stop";
  a.wattsX10 = number(parts[2]);
  a.degcX10 = number(parts[3]);
  return a;
}

// Clears a flag when the scope ends, however it ends (a solve thread's "CPU solve running" mark).
struct ClearOnExit {
  std::atomic<bool>& flag;
  // Clears the flag.
  ~ClearOnExit() { flag = false; }
};

// Text that is not a control (a status line, a result): read in order, no id of its own.
void noteText(std::string text, viz::access::Role role = viz::access::Role::Label) {
  if (!gTree || text.empty())
    return;
  viz::access::Node n;
  n.role = role;
  n.name = std::move(text);
  n.live = role == viz::access::Role::Status;
  const ImVec2 a = ImGui::GetItemRectMin(), b = ImGui::GetItemRectMax();
  n.x = a.x;
  n.y = a.y;
  n.w = b.x - a.x;
  n.h = b.y - a.y;
  gTree->add(std::move(n));
}

// A status line a screen reader reads out when it changes (a live region), over the item just drawn. `slot`
// keeps its id while its text changes, so the change is announced in place and the reader's cursor stays;
// `urgent` (an error) is read out at once instead of when the reader is idle.
void noteStatus(std::string text, const char* slot, bool urgent = false) {
  if (!gTree || text.empty())
    return;
  viz::access::Node n;
  n.role = viz::access::Role::Status;
  n.name = std::move(text);
  n.slot = slot;
  n.live = true;
  n.urgent = urgent;
  const ImVec2 a = ImGui::GetItemRectMin(), b = ImGui::GetItemRectMax();
  n.x = a.x;
  n.y = a.y;
  n.w = b.x - a.x;
  n.h = b.y - a.y;
  gTree->add(std::move(n));
}

// Starts a group of nodes (a pane, the selected tab's panel, a list) over the region that follows; the
// bounds are the space left in the current window. Ended with endGroup().
void beginGroup(viz::access::Role role, std::string name) {
  if (!gTree)
    return;
  const ImVec2 p = ImGui::GetCursorScreenPos(), room = ImGui::GetContentRegionAvail();
  gTree->beginGroup({.role = role, .name = std::move(name), .x = p.x, .y = p.y, .w = room.x, .h = room.y});
}

void endGroup() {
  if (gTree)
    gTree->endGroup();
}

// A section title over the item just drawn, so a screen reader can jump from one section to the next.
void noteHeading(std::string text, int level) {
  if (!gTree || text.empty())
    return;
  const ImVec2 a = ImGui::GetItemRectMin(), b = ImGui::GetItemRectMax();
  gTree->add({.role = viz::access::Role::Heading,
              .name = std::move(text),
              .x = a.x,
              .y = a.y,
              .w = b.x - a.x,
              .h = b.y - a.y,
              .level = level});
}

// A list row's text with a control after it in a column (the parts lists): the text wraps inside the pane and
// is recorded for a screen reader; the control then starts at `column` (pixels from the window's left edge)
// on the same line if the text ends before it, else on the next line, so a long part value never runs under
// the control.
void rowText(const std::string& row, float column) {
  ImGui::PushTextWrapPos(0.0f);
  ImGui::TextUnformatted(row.c_str());
  ImGui::PopTextWrapPos();
  noteText(row);
  const float end = ImGui::GetItemRectMax().x - ImGui::GetWindowPos().x + ImGui::GetScrollX();
  if (end + ImGui::GetStyle().ItemSpacing.x <= column)
    ImGui::SameLine(column);
  else
    ImGui::SetCursorPosX(column);
}

// A setting's unit as the window shows it: the sign for the units that have one (ohm, um, deg), else the
// registry's text unchanged. The registry keeps ASCII words because --list-settings and its JSON (schema 1,
// docs/cli-json.md) print them, and the spoken value keeps the word, which a screen reader says as written.
std::string unitSymbol(const std::string& unit) {
  if (unit == "ohm")
    return "\u03a9";
  if (unit == "um")
    return "\u00b5m";
  if (unit == "deg")
    return "\u00b0";
  return unit;
}

#if defined(__GNUC__) || defined(__clang__)
std::string strf(const char* format, ...) __attribute__((format(printf, 1, 2)));
#else
std::string strf(const char* format, ...);
#endif
std::string strf(const char* format, ...) {
  char buf[512];
  va_list args;
  va_start(args, format);
  std::vsnprintf(buf, sizeof buf, format, args);
  va_end(args);
  return buf;
}

// A settings group's heading as drawn. The registry's group stays "View" (it is in --list-settings --json,
// schema 1, additive only); the heading says that the accessibility settings are there too.
std::string groupTitle(const std::string& group) {
  return group == "View" ? "View and accessibility" : group;
}

// Wrapped text, also read out. A KiCad name quoted in it (a note, a finding) is shown as KiCad shows it.
void wrapped(const std::string& raw) {
  const std::string text = board::kicadDisplayText(raw);
  ImGui::TextWrapped("%s", text.c_str());
  noteText(text);
}

// Wrapped text in a colour, also read out, with KiCad names shown as KiCad shows them.
void coloured(ImVec4 colour, const std::string& raw) {
  const std::string text = board::kicadDisplayText(raw);
  ImGui::PushTextWrapPos(0.0f); // wrap at the pane's edge: long status lines never run off it
  ImGui::TextColored(colour, "%s", text.c_str());
  ImGui::PopTextWrapPos();
  noteText(text);
}

bool button(const char* label, ImVec2 size = {0, 0}) {
  const bool hit = ImGui::Button(label, size);
  note(viz::access::Role::Button, visibleName(label));
  return hit;
}

bool smallButton(const char* label, const char* name = nullptr) {
  const bool hit = ImGui::SmallButton(label);
  note(viz::access::Role::Button, name ? name : visibleName(label));
  return hit;
}

// A section that opens and closes (ImGui's collapsing header). It is recorded as a button that says whether
// it is open: without it, a screen reader could neither find the section nor open it (2026-12-17, the five
// sections were missing from the tree).
bool sectionHeader(const char* label, ImGuiTreeNodeFlags flags = 0) {
  const bool open = ImGui::CollapsingHeader(label, flags);
  noteHeading(visibleName(label), 2); // a heading to jump to, holding the button that opens it
  const std::uint64_t heading = gTree ? gTree->nodes().back().id : 0;
  note(viz::access::Role::Button, visibleName(label));
  if (gTree) {
    gTree->mutableBack().expanded = open ? 1 : 0;
    gTree->mutableBack().parent = heading;
  }
  return open;
}

bool checkbox(const char* label, bool* value) {
  // A label wider than the pane wraps beside the box instead of running off the pane.
  const float room =
      ImGui::GetContentRegionAvail().x - ImGui::GetFrameHeight() - ImGui::GetStyle().ItemInnerSpacing.x;
  const bool wrap = ImGui::CalcTextSize(label, nullptr, true).x > room;
  const bool hit =
      wrap ? ImGui::Checkbox((std::string("##") + label).c_str(), value) : ImGui::Checkbox(label, value);
  note(viz::access::Role::CheckBox, visibleName(label));
  if (wrap) {
    ImGui::SameLine(0, ImGui::GetStyle().ItemInnerSpacing.x);
    ImGui::TextWrapped("%s", visibleName(label).c_str());
  }
  if (gTree) {
    gTree->mutableBack().checkable = true;
    gTree->mutableBack().checked = *value;
  }
  return hit;
}

// A screen reader's Increment (+1) or Decrement (-1) for the slider `id` is about to be drawn; 0 otherwise.
int stepRequested(const char* id) {
  using Kind = viz::access::Action::Kind;
  if (gRequest.id != controlId(ImGui::GetID(id)) ||
      (gRequest.kind != Kind::Increment && gRequest.kind != Kind::Decrement))
    return 0;
  const int sign = gRequest.kind == Kind::Increment ? 1 : -1;
  gRequest = {};
  return sign;
}

// Records a slider's number, range and step, so a screen reader can say "40 %" and step it.
void noteNumber(double value, double lo, double hi, double step) {
  if (!gTree)
    return;
  viz::access::Node& n = gTree->mutableBack();
  n.numeric = true;
  n.number = value;
  n.minimum = lo;
  n.maximum = hi;
  n.step = step;
}

bool sliderInt(const char* name, const char* id, int* v, int lo, int hi, const char* fmt) {
  const int step = stepRequested(id);
  bool hit = ImGui::SliderInt(id, v, lo, hi, fmt);
  if (step != 0) {
    *v = std::clamp(*v + step, lo, hi);
    hit = true;
  }
  note(viz::access::Role::Slider, name, std::to_string(*v));
  noteNumber(*v, lo, hi, 1);
  return hit;
}

bool sliderFloat(const char* name, const char* id, float* v, float lo, float hi, const char* fmt) {
  const int step = stepRequested(id);
  bool hit = ImGui::SliderFloat(id, v, lo, hi, fmt); // a11y: recorded below, with its value and range
  const float stepSize = (hi - lo) / 20; // twenty steps from end to end, as a keyboard user would want
  if (step != 0) {
    *v = std::clamp(*v + static_cast<float>(step) * stepSize, lo, hi);
    hit = true;
  }
  char text[32];
  std::snprintf(text, sizeof text, "%.1f", static_cast<double>(*v));
  note(viz::access::Role::Slider, name, text);
  noteNumber(*v, lo, hi, stepSize);
  return hit;
}

bool selectable(const std::string& text, bool selected) {
  const bool hit = ImGui::Selectable(text.c_str(), selected);
  note(viz::access::Role::Button, text, selected ? "current choice" : "");
  return hit;
}

std::uint64_t gTabList = 0; // the tab strip's node in this frame's tree (0: none)

// A tab of the main strip. It belongs to the strip's node; the selected tab's content, drawn right after it,
// is a tab panel named after it, ended by endTabItem().
bool tabItem(const char* label, bool* open, ImGuiTabItemFlags flags) {
  const bool selected = ImGui::BeginTabItem(label, open, flags);
  note(viz::access::Role::Tab, label);
  if (gTree) {
    gTree->mutableBack().selected = selected;
    if (gTabList != 0)
      gTree->mutableBack().parent = gTabList;
  }
  if (selected)
    beginGroup(viz::access::Role::TabPanel, label);
  return selected;
}

// Ends a selected tab's content (tabItem).
void endTabItem() {
  endGroup();
  ImGui::EndTabItem();
}

// What a screen reader says about a running simulation, as often as the person chose (setting
// "spoken_progress": every 10 %, every 25 %, or only when it starts; its end is the "Finished" status line).
// `fraction` is the run's own progress, 0 to 1. The text changes only at those steps, so the live region
// speaks only then.
std::string spokenProgress(const std::string& choice, double fraction) {
  const int every = choice == "10%" ? 10 : choice == "25%" ? 25 : 0;
  if (every == 0)
    return "Simulation running.";
  const int done = static_cast<int>(100 * fraction) / every * every;
  return done == 0 ? "Simulation running." : "Simulation about " + std::to_string(done) + " % done.";
}

// Colours the window draws itself (ImGui's own widgets follow StyleColorsDark/Light). One palette per theme.
struct Palette {
  ImU32 text, dim, accent, warn, bad, good;
  ImU32 plotBg, gridLine, legendBg, legendBorder, legendText, legendDim, curve;
  ImU32 geoTop, geoOther, geoOutline, geoVia, geoPort, geoPortText, geoBox, pml; // board drawing colours
  std::uint8_t clear[3]; // frame background behind everything
};

Palette darkPalette() {
  return {IM_COL32(230, 230, 235, 255), IM_COL32(150, 150, 160, 255),
          IM_COL32(90, 160, 255, 255),  IM_COL32(255, 190, 70, 255),
          IM_COL32(255, 110, 100, 255), IM_COL32(110, 220, 150, 255),
          IM_COL32(22, 22, 26, 255),    IM_COL32(60, 60, 68, 255),
          IM_COL32(12, 12, 18, 215),    IM_COL32(80, 80, 95, 255),
          IM_COL32(230, 230, 238, 255), IM_COL32(200, 200, 212, 255),
          IM_COL32(66, 135, 245, 255),  IM_COL32(255, 175, 70, 255),
          IM_COL32(110, 160, 230, 255), IM_COL32(200, 200, 210, 255),
          IM_COL32(230, 230, 110, 255), IM_COL32(255, 90, 90, 255),
          IM_COL32(255, 150, 150, 255), IM_COL32(120, 120, 130, 255),
          IM_COL32(110, 75, 75, 255),   {28, 28, 32}};
}

Palette lightPalette() {
  return {IM_COL32(30, 30, 36, 255),    IM_COL32(95, 95, 108, 255),
          IM_COL32(20, 90, 200, 255),   IM_COL32(170, 95, 0, 255),
          IM_COL32(190, 40, 40, 255),   IM_COL32(20, 130, 70, 255),
          IM_COL32(250, 250, 252, 255), IM_COL32(215, 215, 222, 255),
          IM_COL32(255, 255, 255, 230), IM_COL32(170, 170, 185, 255),
          IM_COL32(30, 30, 36, 255),    IM_COL32(70, 70, 82, 255),
          IM_COL32(20, 90, 200, 255),   IM_COL32(200, 115, 10, 255),
          IM_COL32(50, 95, 185, 255),   IM_COL32(70, 70, 85, 255),
          IM_COL32(150, 130, 0, 255),   IM_COL32(210, 40, 40, 255),
          IM_COL32(170, 30, 30, 255),   IM_COL32(140, 140, 152, 255),
          IM_COL32(205, 150, 150, 255), {240, 240, 244}};
}

ImU32 alpha(ImU32 c, int a) {
  return (c & 0x00FFFFFFu) | (static_cast<ImU32>(a) << 24);
}

// Increase Contrast: pure text, strong accents (each at least 7:1 on its background), opaque panels with a
// full-strength border.
Palette highContrast(Palette p, bool dark) {
  p.text = p.legendText = dark ? IM_COL32(255, 255, 255, 255) : IM_COL32(0, 0, 0, 255);
  p.dim = p.legendDim = dark ? IM_COL32(225, 225, 230, 255) : IM_COL32(35, 35, 40, 255);
  p.accent = dark ? IM_COL32(130, 195, 255, 255) : IM_COL32(0, 50, 150, 255);
  p.warn = dark ? IM_COL32(255, 210, 80, 255) : IM_COL32(120, 60, 0, 255);
  p.bad = dark ? IM_COL32(255, 140, 130, 255) : IM_COL32(160, 0, 0, 255);
  p.good = dark ? IM_COL32(130, 240, 160, 255) : IM_COL32(0, 90, 40, 255);
  p.legendBorder = p.text;
  p.gridLine = dark ? IM_COL32(130, 130, 140, 255) : IM_COL32(110, 110, 120, 255);
  p.curve = p.accent;
  return p;
}

// Panels drawn over images become opaque (Reduce Transparency, Increase Contrast).
Palette opaque(Palette p) {
  p.legendBg |= 0xFF000000u;
  return p;
}

Palette pal = darkPalette(); // the active palette, set once per frame from the theme

// Board-drawing colours of the panel being drawn: when the user picks a panel (light or dark) that differs
// from the application theme, the overlays on it use that panel's colours. Restores the active palette on
// scope exit.
struct PanelColours {
  Palette saved;
  PanelColours(bool lightPanel, bool darkApp) : saved(pal) {
    if (lightPanel == darkApp) {
      const Palette alt = lightPanel ? lightPalette() : darkPalette();
      pal.geoTop = alt.geoTop;
      pal.geoOther = alt.geoOther;
      pal.geoOutline = alt.geoOutline;
      pal.geoVia = alt.geoVia;
      pal.geoPort = alt.geoPort;
      pal.geoPortText = alt.geoPortText;
      pal.geoBox = alt.geoBox;
    }
  }
  ~PanelColours() { pal = saved; }
};

std::string fmtTime(double s) {
  char b[32];
  if (s < 90)
    std::snprintf(b, sizeof b, "%.0f s", s);
  else if (s < 5400)
    std::snprintf(b, sizeof b, "%.0f min", s / 60);
  else
    std::snprintf(b, sizeof b, "%.1f h", s / 3600);
  return b;
}

std::string fmtBytes(double b) {
  char buf[32];
  std::snprintf(buf, sizeof buf, b < 1e9 ? "%.0f MB" : "%.1f GB", b < 1e9 ? b * 1e-6 : b * 1e-9);
  return buf;
}

// A plot's y-axis numbers and grid lines: `values` from the top down, at screen y `Y(v)`, right-aligned at
// `right`, written by `text(v)`; a number that would touch the one above it is left out (its grid line
// stays), so a short plot at a large text size does not stack them (2026-12-17). `strong(v)` draws that grid
// line darker (the zero line).
template <class Y, class Text, class Strong>
void axisNumbers(ImDrawList* dl, float right, std::initializer_list<double> values, Y y, Text text, float x0,
                 float x1, Strong strong) {
  std::vector<float> centres, heights;
  std::vector<std::string> texts;
  for (const double v : values) {
    dl->AddLine({x0, y(v)}, {x1, y(v)}, strong(v) ? pal.dim : pal.gridLine);
    texts.push_back(text(v));
    centres.push_back(y(v));
    heights.push_back(ImGui::GetTextLineHeight());
  }
  const auto keep = viz::labelsThatFit(centres, heights, 0);
  for (std::size_t i = 0; i < texts.size(); ++i)
    if (keep[i])
      dl->AddText({right - ImGui::CalcTextSize(texts[i].c_str()).x, centres[i] - heights[i] / 2}, pal.dim,
                  texts[i].c_str());
}

// "2.41 GHz" style tick labels.
std::string ghz(double hz) {
  char b[32];
  std::snprintf(b, sizeof b, "%.3g", hz * 1e-9);
  return b;
}

struct LegendItem {
  enum Kind { Swatch, Line, Dashed, Dot, Ring } kind;
  ImU32 colour;
  std::string label;
};

// A small translucent box with colour swatches and what they mean (so a reader never has to guess a colour).
// Returns the box height. Text is drawn in the UI font at the current scale.
// Click the header to collapse it to a one-line chip (and again to expand). `open` keeps the state.
void legendHeaderButton(const char* id, ImVec2 topLeft, ImVec2 size, bool& open) {
  const ImVec2 save = ImGui::GetCursorScreenPos(); // do not disturb the layout of what follows
  ImGui::SetCursorScreenPos(topLeft);
  ImGui::PushID(id);
  if (ImGui::InvisibleButton("##legend", size))
    open = !open;
  note(viz::access::Role::Button, "Legend", "", "Shows or hides what the colours and lines mean.");
  if (gTree)
    gTree->mutableBack().expanded = open ? 1 : 0;
  ImGui::PopID();
  ImGui::SetCursorScreenPos(save);
}

// Size of the box drawLegend draws, so a caller can place it inside its panel before drawing.
ImVec2 legendBox(const char* title, const std::vector<LegendItem>& items, bool open) {
  const float row = ImGui::GetTextLineHeightWithSpacing(), pad = px(8);
  const std::string head = std::string(title) + (open ? "  [-]" : "  [+]");
  float width = ImGui::CalcTextSize(head.c_str()).x;
  if (!open)
    return {width + pad * 2, row + pad};
  for (const auto& it : items)
    width = std::max(width, 26 + ImGui::CalcTextSize(it.label.c_str()).x);
  return {width + pad * 2, pad * 2 + row * static_cast<float>(items.size() + 1)};
}

float drawLegend(ImDrawList* dl, ImVec2 topLeft, const char* title, const std::vector<LegendItem>& items,
                 const char* id, bool& open) {
  const float row = ImGui::GetTextLineHeightWithSpacing(), pad = px(8);
  const std::string head = std::string(title) + (open ? "  [-]" : "  [+]");
  if (!open) { // a chip: just the title
    const float w = ImGui::CalcTextSize(head.c_str()).x + pad * 2, h = row + pad;
    dl->AddRectFilled(topLeft, {topLeft.x + w, topLeft.y + h}, pal.legendBg, 5.0f);
    dl->AddRect(topLeft, {topLeft.x + w, topLeft.y + h}, pal.legendBorder, 5.0f);
    dl->AddText({topLeft.x + pad, topLeft.y + pad * 0.5f}, pal.legendText, head.c_str());
    legendHeaderButton(id, topLeft, {w, h}, open);
    return h;
  }
  float width = ImGui::CalcTextSize(head.c_str()).x;
  for (const auto& it : items)
    width = std::max(width, 26 + ImGui::CalcTextSize(it.label.c_str()).x);
  const float height = pad * 2 + row * static_cast<float>(items.size() + 1);
  dl->AddRectFilled(topLeft, {topLeft.x + width + pad * 2, topLeft.y + height}, pal.legendBg, 5.0f);
  dl->AddRect(topLeft, {topLeft.x + width + pad * 2, topLeft.y + height}, pal.legendBorder, 5.0f);
  float y = topLeft.y + pad;
  dl->AddText({topLeft.x + pad, y}, pal.legendText, head.c_str());
  legendHeaderButton(id, topLeft, {width + pad * 2, row + pad}, open);
  y += row;
  for (const auto& it : items) {
    const float cy = y + row * 0.45f, x0 = topLeft.x + pad;
    switch (it.kind) {
    case LegendItem::Swatch:
      dl->AddRectFilled({x0, cy - 5}, {x0 + 16, cy + 5}, it.colour, 2.0f);
      break;
    case LegendItem::Line:
      dl->AddLine({x0, cy}, {x0 + 16, cy}, it.colour, 2.5f);
      break;
    case LegendItem::Dashed:
      dl->AddLine({x0, cy}, {x0 + 6, cy}, it.colour, 2.0f);
      dl->AddLine({x0 + 10, cy}, {x0 + 16, cy}, it.colour, 2.0f);
      break;
    case LegendItem::Dot:
      dl->AddCircleFilled({x0 + 8, cy}, 4.5f, it.colour, 12);
      break;
    case LegendItem::Ring:
      dl->AddCircle({x0 + 8, cy}, 4.5f, it.colour, 12, 1.5f);
      break;
    }
    dl->AddText({x0 + 24, y}, pal.legendDim, it.label.c_str());
    y += row;
  }
  return height;
}

// Horizontal colour bar from `map(0)` to `map(1)` with captions under the left end, middle and right end.
void drawColourBar(ImDrawList* dl, ImVec2 pos, float width, const char* titleText,
                   const std::function<viz::Rgb(float)>& map, const char* left, const char* middle,
                   const char* right, const char* id, bool& open) {
  const float barH = px(14), pad = px(8), row = ImGui::GetTextLineHeightWithSpacing();
  const std::string head = std::string(titleText) + (open ? "  [-]" : "  [+]");
  const char* title = head.c_str();
  if (!open) { // a chip: just the title
    const float w = ImGui::CalcTextSize(title).x + pad * 2, h = row + pad;
    dl->AddRectFilled(pos, {pos.x + w, pos.y + h}, pal.legendBg, 5.0f);
    dl->AddRect(pos, {pos.x + w, pos.y + h}, pal.legendBorder, 5.0f);
    dl->AddText({pos.x + pad, pos.y + pad * 0.5f}, pal.legendText, title);
    legendHeaderButton(id, pos, {w, h}, open);
    return;
  }
  width = std::max(width, ImGui::CalcTextSize(title).x); // never let the title spill out of the box
  const float boxW = width + pad * 2, boxH = pad * 2 + row * 2 + barH + 2;
  dl->AddRectFilled(pos, {pos.x + boxW, pos.y + boxH}, pal.legendBg, 5.0f);
  dl->AddRect(pos, {pos.x + boxW, pos.y + boxH}, pal.legendBorder, 5.0f);
  dl->AddText({pos.x + pad, pos.y + pad}, pal.legendText, title);
  legendHeaderButton(id, pos, {boxW, row + pad}, open);
  const float y = pos.y + pad + row;
  constexpr int kSteps = 96;
  for (int i = 0; i < kSteps; ++i) {
    const viz::Rgb c = map((static_cast<float>(i) + 0.5f) / kSteps);
    dl->AddRectFilled({pos.x + pad + width * static_cast<float>(i) / kSteps, y},
                      {pos.x + pad + width * static_cast<float>(i + 1) / kSteps + 0.5f, y + barH},
                      IM_COL32(c.r, c.g, c.b, 255));
  }
  dl->AddRect({pos.x + pad, y}, {pos.x + pad + width, y + barH}, IM_COL32(120, 120, 135, 255));
  dl->AddLine({pos.x + pad + width / 2, y}, {pos.x + pad + width / 2, y + barH + 3}, pal.legendText, 1.0f);
  const float ty = y + barH + 3;
  dl->AddText({pos.x + pad, ty}, pal.legendDim, left);
  dl->AddText({pos.x + pad + width / 2 - ImGui::CalcTextSize(middle).x / 2, ty}, pal.legendDim, middle);
  dl->AddText({pos.x + pad + width - ImGui::CalcTextSize(right).x, ty}, pal.legendDim, right);
}

// Which font the window uses: "system" (the operating system's UI font) or "builtin". EMFDTD_UI_FONT
// overrides the setting (the screenshot checks use "builtin" so their click positions do not depend on the
// machine's font).
std::string fontMode(const app::Settings& settings) {
  const char* env = std::getenv("EMFDTD_UI_FONT");
  const std::string v = env && *env ? env : settings.text("ui_font");
  return v == "builtin" ? "builtin" : "system";
}

// (Re)builds the font atlas: viz::buildUiFonts (the system UI font, the symbol fonts behind it for the
// characters it lacks, then the built-in font). Returns which fonts went in.
viz::UiFontReport buildFonts(ImGuiIO& io, float size, float density, bool system) {
  return viz::buildUiFonts(io, size, density, system);
}

} // namespace

Ui::Ui(Env env) : env_(std::move(env)), snapshot_(env_.snapshot) {
  shownText_ = env_.snapshotText;           // here and not above: it is declared before env_
  if (const auto alarm = testCardAlarm()) { // a test aid only (testCardAlarm)
    std::scoped_lock lock(mu_);
    cardAlarms_.push_back(*alarm);
  }
  ctx_ = ImGui::CreateContext();
  ImGuiIO& io = ImGui::GetIO();
  io.IniFilename = nullptr;
  io.LogFilename = nullptr;
  fontMode_ = fontMode(env_.settings);
  fonts_ = buildFonts(io, 16, env_.pixelScale, fontMode_ == "system");
  ImGui::StyleColorsDark();
  ImGuiStyle& st = ImGui::GetStyle();
  st.WindowRounding = 0;
  st.FrameRounding = 3;
  st.ItemSpacing = {8, 6};
  soft_ = std::make_unique<viz::SoftImGui>();
  std::error_code ec;
  exportRead_ = fs::last_write_time(env_.snapshotPath, ec);
  readGate();
}

Ui::~Ui() {
  stop_ = true;
  if (worker_.joinable())
    worker_.join();
  if (sweepWorker_.joinable())
    sweepWorker_.join();
  if (feedWorker_.joinable())
    feedWorker_.join();
  ImGui::DestroyContext(ctx_);
}

bool Ui::setSnapshot(board::Snapshot s, std::string text) {
  if (screen_ == Screen::Running || sweepRunning_) // a sweep's thread reads the board and the model
    return false;
  if (worker_.joinable())
    worker_.join();
  snapshot_ = std::move(s);
  shownText_ = std::move(text);
  groundGuessed_ = false; // the nets may have changed: guess again, keep the user's picks
  rec_.phasors.reset();
  rec_.volPhasors.reset();
  volRenderer_.reset(); // sized for the old display volume
  sliceRenderer_.reset();
  sliceTried_ = false;
  renderTried_ = false;
  renderVersion_ = ~0ull;
  rec_.currentH.reset();
  rec_.poyntingH.reset();
  rec_.ntffAcc.reset();
  rec_.farResults.clear();
  probeAcc_.reset();
  rec_.currentList = {};
  volImg_.clear();
  statsVersion_ = ~0ull;
  screen_ = Screen::Preview;
  dirty_ = true;
  lastEdit_ = -1;
  gateGo_ = nullptr; // what waited was for the board before
  gateClose_ = gateOpen_ || gatePopup_;
  gatePopup_ = false;
  std::error_code ec;
  exportRead_ = fs::last_write_time(env_.snapshotPath, ec);
  readGate();
  message_ = "Board updated from KiCAD.";
  return true;
}

void Ui::setHeadless(std::uint32_t w, std::uint32_t h) {
  headless_ = true;
  ImGui::GetIO().DisplaySize = {static_cast<float>(w), static_cast<float>(h)};
}

std::string Ui::blockedReason() const {
  if (!prepared_)
    return prepareError_.empty() ? "preparing the model..." : prepareError_;
  if (prepared_->model.ports.empty())
    return "No port in the design: select the pad that feeds your antenna in KiCAD and start again.";
  if (sweepRunning_)
    return "A sweep is running: wait for it to end.";
  if (estimate_.exceedsMemory)
    return "The model would not fit in memory: choose a coarser mesh quality or reduce the free space.";
  // Larger than this computer's memory (app::runMemoryVerdict): refused here as on the command line, unless
  // the run goes to the farm, whose worker makes its own decision against its own memory.
  if (hostVerdict_.refuse && !(clientOn_ && (runOn_ == "farm" || runOn_ == "farm-cpu")))
    return hostVerdict_.text;
  // A wideband dielectric model runs everywhere since 2026-12-26 (the CPU, Vulkan, TinyGPU), so the farm's
  // GPUs no longer block it: a worker whose pinned solver predates the GPU path fails the job with its own
  // refusal (exit 2, not retried; docs/ux.md).
  return "";
}

void Ui::refreshPrepared(double now) {
  // not during a sweep: its thread reads the board, the settings and the backend this would replace
  if (sweepRunning_)
    return;
  // here and not only in the Preview tab: Simulate starts a run before that tab is ever drawn, and the fine
  // cells in narrow gaps apply by default
  ensureRefinement();
  if (!dirty_ || now - lastEdit_ < 0.3 || screen_ != Screen::Preview)
    return;
  dirty_ = false;
  try {
    prepared_ = std::make_unique<app::Prepared>(app::prepare(snapshot_, env_.settings, env_.selection));
    gateNoteCount_ = 0;
    prepareError_.clear();
    backend_ = env_.chooseBackend(prepared_->plan.backend);
    estimate_ = app::estimate(*prepared_, backend_.gpu, backend_.deviceBytes);
    hostVerdict_ = app::runMemoryVerdict(estimate_, backend_.gpu, backend_.unified, app::CheckpointUse::None,
                                         env_.hostRam ? env_.hostRam() : app::hostRam(), env_.settings);
    addGateNotes();
  } catch (const std::exception& e) {
    prepared_.reset();
    prepareError_ = e.what();
  }
}

// The viewer's accumulators and masks for the prepared model: filled by a run, or loaded from a saved one.
void Ui::setupViewer() {
  rec_.layout(snapshot_, *prepared_);
  rec_.allocate();
  const fdtd::Grid& g = prepared_->model.grid;
  const std::size_t kTop = rec_.kTop;
  const auto& sweep = prepared_->plan.sweepHz;
  const std::vector<double>& freqs = rec_.frequencies;
  currentJ_.clear();
  currentVersion_ = ~0ull;
  poyntingS_.clear();
  poyntingVersion_ = ~0ull;
  // Probes: E at the chosen points, as a spectrum over the sweep's frequencies
  probeAcc_.reset();
  probeFreqs_.clear();
  try {
    probes_ = app::parseProbes(probeText_);
    probeStatus_.clear();
  } catch (const std::exception& e) {
    probes_.clear();
    probeStatus_ = e.what();
  }
  if (!probes_.empty()) {
    const std::size_t points =
        std::min<std::size_t>(101, std::max<std::size_t>(11, prepared_->options.points));
    for (std::size_t i = 0; i < points; ++i)
      probeFreqs_.push_back(sweep[0] +
                            (sweep[1] - sweep[0]) * static_cast<double>(i) / static_cast<double>(points - 1));
    probeAcc_ = std::make_unique<viz::PhasorAccumulator>(probeFreqs_, probes_.size());
  }
  freq_ = freqs.size() / 2;
  mask_.assign(rec_.plane.nu * rec_.plane.nv, 0);
  const std::size_t plate = g.nodes(fdtd::X) * g.nodes(fdtd::Y);
  for (const auto& e : prepared_->model.pecEdges)
    if (e.axis != fdtd::Z && e.node / plate == kTop)
      mask_[e.node % plate] = 1;
  const auto filled = mask_; // outline only, so the field under the copper stays visible
  for (std::size_t j = 1; j + 1 < rec_.plane.nv; ++j)
    for (std::size_t i = 1; i + 1 < rec_.plane.nu; ++i) {
      const std::size_t n = i + rec_.plane.nu * j;
      if (filled[n] && filled[n - 1] && filled[n + 1] && filled[n - rec_.plane.nu] &&
          filled[n + rec_.plane.nu])
        mask_[n] = 0;
    }
}

void Ui::start() {
  if (screen_ != Screen::Preview || sweepRunning_)
    return;
  lastEdit_ = -1;
  dirty_ = true;
  refreshPrepared(now_ + 1);
  // what cannot run is not asked about
  if (blockedReason().empty() && passGate(&Ui::start))
    startAfterGate();
}

// The model is prepared and may be solved; its notes get the gate's lines as they are now.
void Ui::startAfterGate() {
  addGateNotes();
  farmResult_ = false;
  setupViewer();
  runDir_ = env_.paths.newRunDir(app::timestamp());
  stop_ = false;
  finished_ = false;
  steps_ = 0;
  progress_ = 0;
  {
    std::scoped_lock lock(mu_); // no run thread yet; the lock lets the analysis see it
    runWarning_.clear();
    liveS11_ = {};
    runError_.clear();
    cardAlarms_.clear();
  }
  jumped_ = false;
  runStart_ = std::chrono::steady_clock::now();
  screen_ = Screen::Running;
  pendingTab_ = "S11 plot";
  applyThreads();
  planCpuSplit();
  worker_ = std::thread([this] { runWorker(); });
}

// The cpu_threads setting made the process's thread count (when it changes in Settings, and again before a
// run starts). A --threads flag or EMFDTD_THREADS still wins; the setting only holds values from its own
// list, so nothing throws here in practice; if it did, the reason is shown and the previous count stays.
void Ui::planCpuSplit() {
  const int budget = core::threadBudget();
  const bool sharing = !backend_.gpu && !renderCtx_ && core::maxDrawingShare(budget) > 0;
  // the solver starts with the whole budget; the drawing takes its share when it draws (frame)
  sharingRun_ = sharing;
  drawReserve_ = 0;
  drawMode_ = core::DrawMode::Take;
  modeDecided_ = false;
  trialArm_ = 0;
  core::resetDrawingAdded();
  drawShare_ = 0;
  shareFloor_ = 1;
  // where the share starts the first time the view is drawn: the measured 2026-12-20 split, then it adapts
  settledShare_ = std::clamp(core::drawingShare(budget), 1, std::max(1, core::maxDrawingShare(budget)));
}

// The picture the CPU 3D view should reach beside a CPU solve, in rendered pixels: 0.35 of the linear size of
// the view's panel in a 1280 x 800 window, whose full size is about 734 000 pixels (measured 2026-12-21: 559
// 488 pixels at a settled 0.873), so 0.35^2 x 734 000 = 90 000 (out/drawshare-20261221/CRITERION.md). A pixel
// count, not a fraction of the window, so a bigger window does not ask for more threads to show the same
// picture: one drawing thread rendered 98 000 pixels a frame here at 1280 x 800 and 93 000 at 1920 x 1080.
constexpr double kDrawTargetPixels = 90000;

void Ui::adaptDrawShare(double now, double tookMs, double pixels) {
  // the first frames after a change run on a rebuilt pool and on content that is still filling in: skip them
  if (++shareSamples_ <= 3)
    return;
  if (trialArm_ != 0) // the add-or-take trial holds the share still: it compares the solve, not the picture
    return;
  const int kept = shareSamples_ - 3;
  pixelSamples_[static_cast<std::size_t>(kept - 1) % pixelSamples_.size()] =
      pixels * (16.0 / std::max(tookMs, 1.0));
  if (std::cmp_less(kept, pixelSamples_.size()))
    return;
  std::array<double, 15> sorted = pixelSamples_; // a median: one slow or fast frame does not move the share
  std::nth_element(sorted.begin(), sorted.begin() + sorted.size() / 2, sorted.end());
  const double achieved = sorted[sorted.size() / 2];
  const int budget = core::threadBudget();
  const int next = core::adaptDrawingShare(budget, drawShare_, achieved, kDrawTargetPixels,
                                           now - shareChangedAt_, shareFloor_);
  if (next == drawShare_)
    return;
  if (next > drawShare_) // measured too coarse at this share: do not come back to it while the view is shown
    shareFloor_ = drawShare_ + 1;
  const int was = drawShare_;
  drawShare_ = settledShare_ = next;
  applyDrawMode(drawMode_);
  std::fprintf(stderr,
               "CPU split: the 3D view draws with %d thread%s, the solve has %d (it reached %.0f pixels "
               "with %d)\n",
               next, next == 1 ? "" : "s", budget - drawReserve_.load(), achieved, was);
  shareChangedAt_ = now;
  shareSettledClock_ =
      std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
  shareSamples_ = 0;
}

void Ui::applyDrawMode(core::DrawMode mode) {
  drawMode_ = mode;
  const int room = core::drawingMayAdd() ? core::maxDrawingAdd(core::threadBudget(), true) : 0;
  drawReserve_ = core::drawingReserve(mode, drawShare_, room);
  if (mode == core::DrawMode::Add)
    core::noteDrawingAdded(std::min(drawShare_, room));
}

void Ui::driveDrawMode() {
  const int room = core::drawingMayAdd() ? core::maxDrawingAdd(core::threadBudget(), true) : 0;
  if (room == 0) { // nothing may be added: the drawing takes, as within the budget
    if (drawMode_ != core::DrawMode::Take)
      applyDrawMode(core::DrawMode::Take);
    trialArm_ = 0;
    return;
  }
  const double t =
      std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); // real time
  const std::size_t st = steps_.load();
  if (trialArm_ == 0) {
    if (!modeDecided_) { // start once the share has held for 5 s
      if (t - shareSettledClock_ < 5.0)
        return;
      trialArm_ = 1;
      armStarted_ = false;
      armSteps0_ = st;
      trialClock0_ = t;
      applyDrawMode(core::DrawMode::Take);
      return;
    }
    // decided: watch the solve's speed over windows of at least 10 s and 96 steps; a slowdown under 80 % of
    // the chosen arm's (other programs arrived, or the board changed) tries again
    if (t - watchClock0_ < 10.0 || st - watchSteps0_ < 96)
      return;
    const double rate = static_cast<double>(st - watchSteps0_) / (t - watchClock0_);
    watchSteps0_ = st;
    watchClock0_ = t;
    if (rate < 0.8 * chosenRate_)
      modeDecided_ = false;
    return;
  }
  if (t - trialClock0_ > 30.0) { // no steps to measure (a sweep reports none, or a huge board): keep taking
    trialArm_ = 0;
    modeDecided_ = true;
    chosenRate_ = 0; // nothing to watch for a slowdown either
    applyDrawMode(core::DrawMode::Take);
    std::fprintf(stderr, "CPU split: the solve's speed could not be measured in 30 s; the 3D view takes its "
                         "threads from the solve\n");
    return;
  }
  if (!armStarted_) { // drop the first advance after a switch: it ran partly in the other mode
    if (st > armSteps0_) {
      armStarted_ = true;
      armSteps0_ = st;
      armClock0_ = t;
    }
    return;
  }
  if (t - armClock0_ < 2.0 || st - armSteps0_ < 96) // at least 2 s and 96 steps (6 advances of 16) an arm
    return;
  armRate_[static_cast<std::size_t>(trialArm_ - 1)] = static_cast<double>(st - armSteps0_) / (t - armClock0_);
  if (trialArm_ < 3) {
    ++trialArm_;
    armStarted_ = false;
    armSteps0_ = st;
    applyDrawMode(trialArm_ == 2 ? core::DrawMode::Add : core::DrawMode::Take);
    return;
  }
  const core::DrawMode mode = core::pickDrawMode(armRate_[0], armRate_[1], armRate_[2]);
  applyDrawMode(mode);
  chosenRate_ = mode == core::DrawMode::Add ? armRate_[1] : std::max(armRate_[0], armRate_[2]);
  modeDecided_ = true;
  trialArm_ = 0;
  watchSteps0_ = st;
  watchClock0_ = t;
  std::fprintf(
      stderr,
      "CPU split: the 3D view %s its %d thread%s (the solve ran %.0f steps/s taking them, %.0f adding, "
      "%.0f taking)\n",
      mode == core::DrawMode::Add ? "adds" : "takes", drawShare_, drawShare_ == 1 ? "" : "s", armRate_[0],
      armRate_[1], armRate_[2]);
}

void Ui::applyThreads() {
  try {
    core::applyThreadSetting(env_.settings.text("cpu_threads"));
  } catch (const std::invalid_argument& e) {
    message_ = e.what(); // the previous count stays
  }
}

// ---- the gate on KiCad's checks
// ----------------------------------------------------------------------------

// The result for the board shown; a change of its state rebuilds the model's notes.
void Ui::readGate() {
  const double now =
      std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
  const app::drc::State before = gate_.state;
  gate_ = app::drc::readReport(env_.paths.root / "drc", snapshot_.drcKey, now);
  gateReadAt_ = now_;
  if (gate_.state != before)
    dirty_ = true; // its lines are in the model's notes
}

// Whether the user has said "simulate anyway" to the stops there are now.
bool Ui::gateOverridden() const {
  return gateAnyway_ == app::drc::overrideToken(snapshot_, gateVerdict_);
}

// Whether KiCad has exported again since the board shown was read (the window reloads it within half a
// second).
bool Ui::exportIsNewer() const {
  std::error_code ec;
  const auto written = fs::last_write_time(env_.snapshotPath, ec);
  return !ec && written != exportRead_;
}

void Ui::exportUnreadable() {
  std::error_code ec;
  exportRead_ = fs::last_write_time(env_.snapshotPath, ec);
  message_ = "KiCad's new export could not be read; the board shown is the one before.";
}

// True if a solve may start now. Read again each time: the file may have changed since the board was shown.
bool Ui::passGate(void (Ui::*go)()) {
  readGate();
  gateVerdict_ = app::drc::judge(gate_, snapshot_, env_.selection);
  if (gate_.state == app::drc::State::Running) {
    if (gateSkip_)
      return true;
    gateGo_ = go;
    return false;
  }
  if (gateVerdict_.stops.empty() || gateOverridden())
    return true;
  gateGo_ = go;
  gatePopup_ = true;
  gateAsked_ = gateVerdict_.stops;
  gateAskedToken_ = app::drc::overrideToken(snapshot_, gateVerdict_);
  return false;
}

// Twice a second while KiCad's check is under way; then what waited for it goes on (and may be asked about).
void Ui::pollGate() {
  if (gate_.state != app::drc::State::Running || now_ - gateReadAt_ < 0.5)
    return;
  readGate();
  if (gateGo_ && exportIsNewer())
    gateGo_ = nullptr; // it was asked for the board before; the new export says itself whether to run
  if (gate_.state != app::drc::State::Running && gateGo_) {
    const auto go = gateGo_;
    gateGo_ = nullptr;
    (this->*go)();
  }
}

// The gate's lines for a run that starts now.
std::vector<std::string> Ui::gateNotes() const {
  return gateMute_ ? std::vector<std::string>{}
                   : app::drc::notes(gate_, gateVerdict_, gateOverridden(), gateSkip_);
}

// In place of the gate's earlier lines: a run may be prepared before the gate has answered.
void Ui::addGateNotes() {
  gateVerdict_ = app::drc::judge(gate_, snapshot_, env_.selection);
  auto& notes = prepared_->model.notes;
  notes.resize(notes.size() - std::min(gateNoteCount_, notes.size()));
  const auto lines = gateNotes();
  gateNoteCount_ = lines.size();
  notes.insert(notes.end(), lines.begin(), lines.end());
}

// Modal, so nothing else starts a run meanwhile. Escape and Enter (the focused button) both go back.
void Ui::drawGate() {
  const char* title = "Check this board before simulating";
  // Opening it would close the list of saved runs under the user's hands: wait until that one is done.
  if (gatePopup_ && !ImGui::IsPopupOpen("Open a saved run")) {
    ImGui::OpenPopup(title);
    gatePopup_ = false;
  }
  const ImVec2 view = ImGui::GetIO().DisplaySize;
  const float width = std::min(px(560), view.x - px(16));
  ImGui::SetNextWindowSize({width, 0}, ImGuiCond_Always);
  ImGui::SetNextWindowPos({view.x / 2, view.y / 2}, ImGuiCond_Always, {0.5f, 0.5f});
  gateOpen_ = ImGui::BeginPopupModal(title, nullptr, ImGuiWindowFlags_NoResize);
  if (!gateOpen_) {
    gateClose_ = false;
    return;
  }
  noteText(title, viz::access::Role::Status);
  // The lines scroll if they do not fit, so that the buttons are always in sight.
  const ImGuiStyle& st = ImGui::GetStyle();
  const auto lines = app::drc::dialogLines(gateAsked_);
  const float inner = width - 2 * st.WindowPadding.x;
  float need = 0;
  for (const std::string& line : lines)
    need += ImGui::CalcTextSize(line.c_str(), nullptr, false, inner - st.ScrollbarSize).y + st.ItemSpacing.y;
  const float room = view.y - px(16) - 3 * ImGui::GetFrameHeightWithSpacing() - 2 * st.WindowPadding.y;
  ImGui::BeginChild("##stops", {inner, std::min(need, std::max(room, px(40)))}, ImGuiChildFlags_NavFlattened);
  for (const std::string& line : lines)
    wrapped(line);
  ImGui::EndChild();
  const bool back = button("Back to the board") || ImGui::IsKeyPressed(ImGuiKey_Escape);
  ImGui::SetItemDefaultFocus();
  sameLineIfFits("Simulate anyway");
  const bool anyway = button("Simulate anyway");
  if (gateClose_) { // the board it asks about is gone; what waits now was asked for the new one
    gateClose_ = false;
    ImGui::CloseCurrentPopup();
  } else if (back || anyway) {
    const auto go = gateGo_;
    gateGo_ = nullptr;
    ImGui::CloseCurrentPopup();
    if (anyway && !back) {
      gateAnyway_ = gateAskedToken_;
      if (go)
        (this->*go)();
    }
  }
  ImGui::EndPopup();
}

// The way past a check that is still under way.
void Ui::drawGateWait() {
  if (!gateWaiting())
    return;
  sameLineIfFits("Simulate without waiting");
  if (button("Simulate without waiting")) {
    const auto go = gateGo_;
    gateGo_ = nullptr;
    gateSkip_ = true;
    (this->*go)();
    gateSkip_ = false; // the next start waits again
  }
}

void Ui::runWorker() {
  // follows the split the drawing moves (planCpuSplit, adaptDrawShare); 0 = the whole budget
  const core::ScopedThreadLimit limit(drawReserve_);
  cpuSolveRunning_ = sharingRun_.load();
  const ClearOnExit running{cpuSolveRunning_};
  try {
    sim::RunOptions opt = prepared_->options;
    // the card guard's alarms as they come, shown by drawCardAlarms (a STOP also ends the run: below)
    opt.onDeviceAlarm = [this](const sim::DeviceAlarm& a) {
      std::scoped_lock lock(mu_);
      cardAlarms_.push_back(a);
    };
    const fdtd::Grid& g = prepared_->model.grid;
    const double impedance = prepared_->plan.portImpedanceOhm;
    // The mode "resonance" solves twice: the far-field accumulator must exist before a solve starts, and its
    // frequencies are only known after one. The first solve has no recorder, so it costs a plain solve.
    fdtd::SParam1 firstPass;
    int solves = 1;
    if (rec_.hasNtff && prepared_->plan.farField.mode == "resonance") { // solve once for the dips
      sim::RunOptions first = opt;
      first.shouldStop = [&] { return stop_.load(); };
      first.onProgress = [&](const sim::RunResult& r) {
        steps_ = r.steps;
        progress_ = 0.5 * r.progress; // the first of two
      };
      solves = 2;
      const sim::RunResult firstRun = sim::runOnePort(prepared_->model, first, backend_.factory);
      if (firstRun.deviceStop) // the card guard stopped the first solve: the second never starts
        throw sim::DeviceStop(*firstRun.deviceStop, app::cardGuardText(*firstRun.deviceStop));
      firstPass = firstRun.s;
      const std::scoped_lock lock(mu_);
      if (!stop_)
        rec_.resolveFar(*prepared_, firstPass);
      liveS11_ = firstPass;
    }
    // before attach(), which is what gives the recorder its samples
    if (rec_.hasNtff && prepared_->plan.farField.mode == "record" && !stop_)
      rec_.startRecord(*prepared_, runDir_ / "fields");
    rec_.capRun(opt, *prepared_);
    rec_.attach(opt, g, mu_, [&] { ++phasorVersion_; });
    std::unique_ptr<app::PhasorFeed> probeFeed;
    if (probeAcc_) {
      std::vector<fdtd::PhasorChannel> pch;
      const auto& m = prepared_->model;
      std::size_t kBottomNode = g.nodes(fdtd::Z);
      for (std::size_t i = 0; i < snapshot_.stackup.size(); ++i)
        if (snapshot_.stackup[i].copper)
          kBottomNode = std::min(kBottomNode, m.copperPlaneNode[i]);
      for (const auto& p : probes_)
        pch.push_back({fdtd::Kind::E, rec_.fieldAxis,
                       app::probeNode(g, p, m.originX, m.originY, g.edge(fdtd::Z, kBottomNode))});
      probeFeed = std::make_unique<app::PhasorFeed>(*probeAcc_, std::move(pch), probeFreqs_);
      auto fields = opt.onSample;
      opt.onSample = [&, fields](sim::Engine& eng, double t, double dtSample) {
        fields(eng, t, dtSample);
        if (probeFeed->sample(eng, dtSample, mu_))
          ++phasorVersion_;
      };
      auto finishFields = opt.onFinish;
      opt.onFinish = [&, finishFields](sim::Engine& eng) {
        finishFields(eng);
        probeFeed->sync(eng, mu_);
        ++phasorVersion_;
      };
    }
    double nextLive = 0; // the live S11 reads the whole record each time: no more than a tenth of the run
    opt.onProgress = [&](const sim::RunResult& r) {
      steps_ = r.steps;
      progress_ = solves == 2 ? 0.5 + 0.5 * r.progress : r.progress;
      const double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - runStart_).count();
      if (sec < nextLive || r.portVoltage.size() < 100)
        return;
      std::vector<double> f(opt.points);
      for (std::size_t i = 0; i < f.size(); ++i)
        f[i] = opt.fMinHz +
               (opt.fMaxHz - opt.fMinHz) * static_cast<double>(i) / static_cast<double>(f.size() - 1);
      auto s = fdtd::s11FromPort(r.portVoltage, r.portSource, r.dt, f, impedance);
      const double done = std::chrono::duration<double>(std::chrono::steady_clock::now() - runStart_).count();
      nextLive = done + std::max(1.0, 10 * (done - sec));
      std::lock_guard<std::mutex> lock(mu_);
      liveS11_ = std::move(s);
    };
    opt.shouldStop = [&] { return stop_.load(); };
    sim::RunResult r = sim::runOnePort(prepared_->model, opt, backend_.factory);
    if (r.deviceStop) // the card guard stopped the run: no results are written (the run is not over)
      throw sim::DeviceStop(*r.deviceStop, app::cardGuardText(*r.deviceStop));
    if ((rec_.ntffAcc || rec_.recording()) &&
        !stop_) { // far field from the box phasors, S11 and the source at the same frequencies
      auto out = rec_.computeFar(r, impedance);
      std::lock_guard<std::mutex> lock(mu_);
      rec_.farResults = std::move(out);
      rec_.farWarning = app::farFieldWarning(rec_.ntffFreqs, r.s);
    }
    {
      std::lock_guard<std::mutex> lock(mu_);
      liveS11_ = r.s;
      runWarning_ = app::limitWarning(r);
      result_ = r; // a copy: this thread goes on with its own `r`, the screens read result_ under the lock
    }
    if (pinAfterRun_) {
      std::lock_guard<std::mutex> lock(mu_);
      pinnedS11_ = liveS11_;
    }
    app::writeResults(runDir_, shownText_, snapshot_, env_.settings, *prepared_, estimate_, r,
                      backend_.details.empty() ? backend_.name : backend_.name + "; " + backend_.details);
    { // the manifest, and the field data unless the user turned that off (a stopped run is incomplete)
      app::RunManifest m;
      m.id = runDir_.filename().string();
      m.board = snapshot_.boardName;
      m.profile = env_.settings.text("profile");
      m.backend = backend_.name;
      m.steps = r.steps;
      m.wallSeconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - runStart_).count();
      for (std::size_t i = 0; i < r.s.s11.size(); ++i) {
        const double db = 20 * std::log10(std::max(std::abs(r.s.s11[i]), 1e-6));
        if (i == 0 || db < m.bestDb) {
          m.bestDb = db;
          m.bestHz = r.s.frequenciesHz[i];
        }
      }
      if (env_.settings.text("save_fields") == "on" && !stop_) {
        try {
          rec_.save(runDir_);
          m.fields = true;
        } catch (const std::exception& e) {
          std::fprintf(stderr, "emfdtd: could not save the field data: %s\n", e.what());
        }
      }
      rec_.dropRecording(); // a stopped run: its recording is incomplete
      if (!m.fields) {
        std::error_code ec;
        fs::remove_all(runDir_ / "fields", ec); // the recording of a run that keeps no field data
      }
      app::writeManifest(runDir_, m);
    }
    if (probeAcc_) { // the probes' spectra next to the S11
      std::vector<std::vector<std::complex<double>>> ph(probes_.size());
      for (std::size_t p = 0; p < probes_.size(); ++p)
        for (std::size_t k = 0; k < probeFreqs_.size(); ++k)
          ph[p].push_back(probeAcc_->phasor(k, p));
      std::ofstream(runDir_ / "probes.csv") << app::probesCsv(probeFreqs_, probes_, ph);
    }
  } catch (const sim::DeviceStop& e) { // the card guard: its alarm stays on screen (drawCardAlarms)
    {
      std::scoped_lock lock(mu_);
      if (cardAlarms_.empty() || !cardAlarms_.back().stop) // refused where no quiet point was reached
        cardAlarms_.push_back(e.alarm);
      runError_ = "the card guard stopped it (the alarm below says what to do)";
    }
    rec_.dropRecording();
  } catch (const std::exception& e) {
    runError_ = e.what();
    rec_.dropRecording(); // a run that failed has none
  }
  runSeconds_ = std::chrono::duration<double>(std::chrono::steady_clock::now() - runStart_).count();
  finished_ = true;
}

bool Ui::openRun(const fs::path& dir) {
  auto fail = [&](const std::string& why) {
    message_ = "Could not open the run " + dir.filename().string() + ": " + why;
    return false;
  };
  if (screen_ == Screen::Running || sweepRunning_)
    return fail(sweepRunning_ ? "a sweep is running; wait for it to end" : "a run is going; stop it first");
  try {
    auto slurp = [](const fs::path& f) { // refused above app::kMaxTextFileBytes before it is read
      if (!fs::exists(f))
        throw std::runtime_error("missing " + f.filename().string());
      return app::readTextFile(f);
    };
    std::string text = slurp(dir / "board.json");
    board::Snapshot snap = board::parseSnapshot(text);
    fdtd::SParam1 s11;
    {
      std::ifstream in(dir / "s11.s1p");
      s11 = fdtd::readTouchstone(in);
    }
    if (!fs::exists(dir / "fields"))
      return fail("its field data was removed (only the S11 is kept)");
    env_.settings.resetAll(app::Scope::Board); // the person's view and accessibility settings stay
    std::vector<std::string> problems;
    env_.settings.fromJson(slurp(dir / "settings.json"), problems, app::Scope::Board);
    setSnapshot(std::move(snap), std::move(text));
    gateMute_ = true;          // the check there is now is not this run's: its own lines are in its summary
    refreshPrepared(now_ + 1); // dirty_ is set: the model is rebuilt from the saved board and settings
    gateMute_ = false;         // "Adjust settings and run again" rebuilds it, with the lines
    if (!prepared_)
      return fail("the saved model could not be prepared: " + prepareError_);
    setupViewer();
    auto take = [&](const char* name, std::unique_ptr<viz::PhasorAccumulator>& into, std::size_t voxels) {
      auto acc = app::loadField(dir, name);
      if (!acc) {
        into.reset();
        return;
      }
      if (acc->voxels() != voxels || acc->frequencies() != into->frequencies())
        throw std::runtime_error(std::string(name) + " does not fit the rebuilt model (the model selection "
                                                     "or the program version differs from the run's)");
      into = std::move(acc);
    };
    take("slice_e", rec_.phasors, rec_.plane.nu * rec_.plane.nv);
    take("volume_e", rec_.volPhasors, rec_.dv.voxels());
    if (rec_.currentH)
      take("current_h", rec_.currentH, rec_.currentList.channels.size());
    take("power_eh", rec_.poyntingH, 6 * rec_.plane.nu * rec_.plane.nv);
    rec_.farResults = app::loadFar(dir);
    rec_.ntffAcc.reset(); // the far-field figures were computed at the end of the run and are kept as results
    if (rec_.farResults.empty())
      rec_.ntffNote = "The run kept no far field (the board fills the space inside the absorbing layer).";
    app::RunManifest info;
    for (const auto& m : app::scanRuns(dir.parent_path()))
      if (m.dir == dir)
        info = m;
    {
      std::scoped_lock lock(mu_); // no run thread now; the lock lets the analysis see it
      result_ = {};
      result_.s = s11;
      result_.steps = info.steps;
      runWarning_ = app::savedWarning(dir);
      liveS11_ = s11;
      runError_.clear();
    }
    runSeconds_ = info.wallSeconds;
    runDir_ = dir;
    jumped_ = false;
    freq_ = rec_.phasors->frequencies() / 2;
    ++phasorVersion_;
    finished_ = true;
    screen_ = Screen::Done;
    pendingTab_ = "S11 plot";
    message_ = "Opened the saved run " + dir.filename().string() + " (no solve).";
    for (const std::string& p : problems)
      message_ += " Setting not applied: " + p;
    return true;
  } catch (const std::exception& e) {
    return fail(e.what());
  }
}

// The list of this project's saved runs: pick one to open it, or free disk space by dropping the field data
// of the older ones (the S11 and the summary stay).
void Ui::drawOpenRun() {
  if (openRunPopup_) {
    runList_ = app::scanRuns(env_.paths.resultsRoot);
    runPick_ = -1;
    runListMessage_.clear();
    ImGui::OpenPopup("Open a saved run");
    openRunPopup_ = false;
  }
  const ImVec2 view = ImGui::GetIO().DisplaySize;
  ImGui::SetNextWindowSize({std::min(px(640), view.x - px(16)), std::min(px(420), view.y - px(16))},
                           ImGuiCond_Always);
  ImGui::SetNextWindowPos({view.x / 2, view.y / 2}, ImGuiCond_Always, {0.5f, 0.5f});
  if (!ImGui::BeginPopupModal("Open a saved run", nullptr, ImGuiWindowFlags_NoResize)) {
    return;
  }
  wrapped("Runs saved in this project's results folder, newest first. Opening one shows its results without "
          "solving again.");
  const float listH = std::max(px(80), ImGui::GetContentRegionAvail().y - px(110));
  ImGui::BeginChild("runs", {0, listH}, ImGuiChildFlags_Borders | ImGuiChildFlags_NavFlattened);
  if (runList_.empty())
    wrapped("No saved runs yet.");
  for (std::size_t i = 0; i < runList_.size(); ++i) {
    const app::RunManifest& m = runList_[i];
    const std::string head = m.time + (m.board.empty() ? "" : "  " + m.board);
    if (selectable(head, runPick_ == static_cast<int>(i)))
      runPick_ = static_cast<int>(i);
    ImGui::PushStyleColor(ImGuiCol_Text, pal.dim);
    wrapped(strf("best %.1f dB at %.3f GHz, %s, %.1f MB on disk%s%s", m.bestDb, m.bestHz * 1e-9,
                 m.fields ? "fields kept" : "S11 only", static_cast<double>(m.bytes) / 1e6,
                 m.profile.empty() ? "" : ", profile ", m.profile.c_str()));
    ImGui::PopStyleColor();
  }
  ImGui::EndChild();
  const bool canOpen = runPick_ >= 0 && runList_[static_cast<std::size_t>(runPick_)].fields;
  ImGui::BeginDisabled(!canOpen);
  if (button("Open")) {
    if (openRun(runList_[static_cast<std::size_t>(runPick_)].dir))
      ImGui::CloseCurrentPopup();
    else
      runListMessage_ = message_;
  }
  ImGui::EndDisabled();
  sameLineIfFits("Remove the fields of older runs (keep the newest 3)");
  if (button("Remove the fields of older runs (keep the newest 3)")) {
    // never throws for one run (app::pruneFields): the runs it could not finish are listed below
    const app::PruneResult pruned = app::pruneFields(env_.paths.resultsRoot, 3);
    runList_ = app::scanRuns(env_.paths.resultsRoot);
    runPick_ = -1;
    runListMessage_ = strf("Freed %.1f MB. Their S11 and summaries are kept.",
                           static_cast<double>(pruned.freedBytes) / 1e6);
    for (const std::string& f : pruned.failed)
      runListMessage_ += "\nNot pruned: " + f;
  }
  sameLineIfFits("Close");
  if (button("Close"))
    ImGui::CloseCurrentPopup();
  if (!runListMessage_.empty())
    wrapped(runListMessage_);
  ImGui::EndPopup();
}

void Ui::applyToProject() {
  try {
    fs::create_directories(env_.paths.root);
    // whole or not at all: a cut file would lose the board's settings at the next start (the 2026-12-28
    // audit)
    app::writeFileAtomic(env_.paths.settingsFile, env_.settings.toJson(app::Scope::Board),
                         app::FileMode::Text);
    message_ = "Saved for this board: " + env_.paths.settingsFile.string();
  } catch (const std::exception& e) {
    message_ = std::string("Could not save: ") + e.what();
  }
}

// ---- settings panel --------------------------------------------------------------------------------------

void Ui::drawSetting(const std::string& key) {
  static std::map<std::string, std::string> buffers, errors;
  const app::SettingDef& d = env_.settings.def(key);
  ImGui::PushID(key.c_str());
  const bool modified = env_.settings.source(key) == app::Source::User;
  ImGui::TextUnformatted(d.label.c_str());
  const std::string spoken = [&] {
    if (d.kind == app::Kind::Number)
      return strf("%g", env_.settings.number(key)) + (d.unit.empty() ? "" : " " + d.unit);
    return env_.settings.text(key);
  }();
  if (modified) {
    ImGui::SameLine();
    ImGui::TextColored(ImColor(pal.warn), "changed");
    ImGui::SameLine();
    if (smallButton("reset", ("Reset " + d.label).c_str())) {
      env_.settings.reset(key);
      buffers.erase(key);
      errors.erase(key);
      dirty_ = true;
      lastEdit_ = now_;
    }
  }
  try {
    ImGui::SetNextItemWidth(fitW(px(170)));
    if (d.kind == app::Kind::Number) {
      std::string& buf = buffers[key];
      char text[48];
      if (!ImGui::IsAnyItemActive()) { // show the stored value unless the user is typing
        std::snprintf(text, sizeof text, "%g", env_.settings.number(key));
        buf = text;
      }
      std::snprintf(text, sizeof text, "%s", buf.c_str());
      const bool entered =
          ImGui::InputText("##v", text, sizeof text,
                           ImGuiInputTextFlags_CharsDecimal | ImGuiInputTextFlags_EnterReturnsTrue |
                               ImGuiInputTextFlags_AutoSelectAll);
      note(viz::access::Role::TextInput, d.label, spoken, d.help, key);
      if (entered) {
        env_.settings.set(key, std::strtod(text, nullptr));
        errors.erase(key);
        dirty_ = true;
        lastEdit_ = now_;
      } else if (ImGui::IsItemActive()) {
        buf = text;
      } else if (ImGui::IsItemDeactivatedAfterEdit()) {
        env_.settings.set(key, std::strtod(text, nullptr));
        errors.erase(key);
        dirty_ = true;
        lastEdit_ = now_;
      }
      if (!d.unit.empty()) {
        ImGui::SameLine();
        ImGui::TextColored(ImColor(pal.dim), "%s", unitSymbol(d.unit).c_str());
      }
    } else if (d.kind == app::Kind::Text) {
      std::string& buf = buffers[key];
      if (!ImGui::IsAnyItemActive()) // show the stored value unless the user is typing
        buf = env_.settings.text(key);
      char text[512];
      std::snprintf(text, sizeof text, "%s", buf.c_str());
      const bool entered = ImGui::InputText(
          "##v", text, sizeof text, ImGuiInputTextFlags_EnterReturnsTrue | ImGuiInputTextFlags_AutoSelectAll);
      note(viz::access::Role::TextInput, d.label, spoken, d.help, key);
      if (entered || ImGui::IsItemDeactivatedAfterEdit()) {
        buf = text; // kept on an error, so the text can be corrected
        env_.settings.set(key, std::string(text));
        errors.erase(key);
        dirty_ = true;
        lastEdit_ = now_;
      } else if (ImGui::IsItemActive()) { // half a list is not an error yet: it is checked when the user is
                                          // done
        buf = text;
      }
      if (!d.unit.empty()) {
        ImGui::SameLine();
        ImGui::TextColored(ImColor(pal.dim), "%s", unitSymbol(d.unit).c_str());
      }
    } else if (d.kind == app::Kind::Colour) {
      const auto rgb = app::parseColour(env_.settings.text(key));
      float col[3] = {rgb[0] / 255.0f, rgb[1] / 255.0f, rgb[2] / 255.0f};
      const bool picked =
          ImGui::ColorEdit3("##c", col, ImGuiColorEditFlags_NoInputs | ImGuiColorEditFlags_NoLabel);
      note(viz::access::Role::TextInput, d.label, spoken, d.help, key);
      if (picked) {
        char hex[8];
        std::snprintf(hex, sizeof hex, "#%02X%02X%02X", static_cast<int>(col[0] * 255 + 0.5f),
                      static_cast<int>(col[1] * 255 + 0.5f), static_cast<int>(col[2] * 255 + 0.5f));
        env_.settings.set(key, std::string(hex)); // colours only change the drawing, not the model
        errors.erase(key);
      }
      ImGui::SameLine();
      ImGui::TextColored(ImColor(pal.dim), "%s", env_.settings.text(key).c_str());
    } else {
      const auto choices = env_.settings.choices(key);
      const std::string current = env_.settings.text(key);
      auto label = [&](const std::string& id) {
        if (key == "profile")
          return env_.catalog.profileName(id);
        if (key == "variant")
          return env_.catalog.variant(env_.settings.text("profile"), id).name;
        if (key == "pcb_profile")
          return id == "board" ? std::string("The board's own stackup") : env_.catalog.fabProfile(id).name;
        if (key == "mesh_preset")
          for (const auto& p : env_.catalog.meshing().presets)
            if (p.first == id)
              return p.second.label;
        return id;
      };
      ImGui::SetNextItemWidth(fitW(px(330)));
      const bool open = ImGui::BeginCombo("##c", label(current).c_str());
      note(viz::access::Role::ComboBox, d.label, label(current), d.help, key);
      if (open) {
        for (const std::string& c : choices)
          if (selectable(label(c), c == current)) {
            env_.settings.set(key, c);
            if (key == "cpu_threads") // at once: a running solve picks it up at its next half step, and the
              applyThreads();         // count never changes a result
            errors.erase(key);
            dirty_ = true;
            lastEdit_ = now_;
          }
        ImGui::EndCombo();
      }
    }
  } catch (const std::exception& e) {
    errors[key] = e.what();
  }
  if (errors.count(key))
    ImGui::TextColored(ImColor(pal.bad), "%s", errors[key].c_str());
  ImGui::PushStyleColor(ImGuiCol_Text, pal.dim);
  ImGui::TextWrapped("%s", d.help.c_str());
  if (key ==
      "cpu_threads") { // what the next run will use: the setting, unless --threads or EMFDTD_THREADS wins
    const std::string line = "In use: " + core::threadBudgetText();
    ImGui::TextWrapped("%s", line.c_str());
    noteText(line);
  }
  if (key == "band_min_ghz") {
    const auto& v = env_.settings.currentVariant();
    ImGui::TextWrapped("%s: %s", v.status.c_str(),
                       env_.settings.source(key) == app::Source::User ? "set by you" : "from the profile");
  }
  ImGui::PopStyleColor();
  ImGui::Spacing();
  ImGui::PopID();
}

std::vector<std::string> Ui::glyphProblems() {
  std::vector<std::string> out;
  ImGui::SetCurrentContext(ctx_);
  ImFont& font = *ImGui::GetIO().Fonts->Fonts[0];
  for (const viz::access::Node& n : access_.nodes()) {
    const auto missing = viz::missingGlyphs(font, n.name + " " + n.value + " " + n.help);
    if (!missing.empty())
      out.push_back(n.name + ": no glyph for " + viz::describeCodepoints(missing) +
                    " (fonts: " + fonts_.summary() + ")");
  }
  return out;
}

void Ui::setPreferencesFile(const fs::path& file) {
  prefsFile_ = file;
  prefsStore_.emplace(env_.settings.catalog());
  prefsSeen_.clear(); // taken at the first frame, after the command line
  if (fs::exists(file)) {
    std::vector<std::string> problems; // already reported when the caller applied the file
    // size-capped like every file read whole (app::readTextFile); the caller read it the same way first
    prefsStore_->fromJson(app::readTextFile(file), problems, app::Scope::Personal);
  }
}

void Ui::syncPreferences() {
  if (!prefsStore_)
    return;
  bool changed = false;
  for (const app::SettingDef& d : env_.settings.defs()) {
    if (!app::isPersonal(d.key))
      continue;
    const bool number = d.kind == app::Kind::Number;
    const std::string value =
        number ? std::to_string(env_.settings.number(d.key)) : env_.settings.text(d.key);
    const auto [seen, first] = prefsSeen_.try_emplace(d.key, value);
    if (first || seen->second == value)
      continue;
    seen->second = value;
    if (env_.settings.source(d.key) == app::Source::User)
      prefsStore_->set(d.key, number ? app::Value(env_.settings.number(d.key)) : app::Value(value));
    else
      prefsStore_->reset(d.key);
    changed = true;
  }
  if (!changed)
    return;
  try {
    fs::create_directories(prefsFile_.parent_path());
    app::writeFileAtomic(prefsFile_, prefsStore_->toJson(app::Scope::Personal), app::FileMode::Text);
  } catch (const std::exception& e) {
    message_ =
        "Could not save your view and accessibility settings in " + prefsFile_.string() + ": " + e.what();
  }
}

std::string Ui::keyboardFocus() const {
  const ImGuiContext& g = *ctx_;
  std::string where = g.NavWindow ? g.NavWindow->Name : "no window";
  const auto id = controlId(g.NavId);
  for (const viz::access::Node& n : access_.nodes())
    if (g.NavId != 0 && n.id == id)
      return where + ": \"" + n.name + "\"";
  return where + (g.NavId != 0 ? ": an item the tree does not name" : ": no item");
}

void Ui::perform(const std::vector<viz::access::Action>& actions) {
  using viz::access::Action;
  for (const Action& a : actions) {
    const viz::access::Node* n = access_.find(a.id);
    if (!n)
      continue; // the control is gone (the screen changed since the tree was sent)
    if (a.kind != Action::Kind::SetValue) {
      gRequest = {a.id, a.kind, 0, 0}; // carried out when the control is drawn (serveRequest, the sliders)
    } else if (a.kind == Action::Kind::SetValue && !n->key.empty()) {
      try {
        if (env_.settings.def(n->key).kind == app::Kind::Number)
          env_.settings.set(n->key, std::strtod(a.text.c_str(), nullptr));
        else
          env_.settings.set(n->key, a.text);
        dirty_ = true;
        lastEdit_ = now_;
      } catch (const std::exception& e) {
        message_ = std::string("Could not set ") + n->name + ": " + e.what();
      }
    }
  }
}

void Ui::drawSettings() {
  ImGui::TextColored(ImColor(pal.accent), "Settings");
  noteHeading("Settings", 1);
  ImGui::SameLine();
  ImGui::TextColored(ImColor(pal.dim), "(%zu changed)", env_.settings.modifiedKeys().size());
  ImGui::SetNextItemWidth(-1);
  char q[96];
  std::snprintf(q, sizeof q, "%s", searchText_.c_str());
  const bool searched =
      ImGui::InputTextWithHint("##search", "Search settings (name, help or keyword)", q, sizeof q);
  note(viz::access::Role::TextInput, "Search settings", searchText_,
       "Type a name, a word from the help or a keyword");
  if (searched) {
    searchText_ = q;
    debounce_.update(searchText_, now_);
  }
  if (auto applied = debounce_.poll(now_))
    searchApplied_ = *applied;
  ImGui::Separator();

  // Flattened, like the panes (frame()): Tab and the arrows go through the settings list, not over it.
  ImGui::BeginChild("##list", ImVec2(0, -ImGui::GetFrameHeightWithSpacing() * 5.2f),
                    ImGuiChildFlags_NavFlattened);
  const auto groups = env_.settings.groups();
  if (!searchApplied_.empty()) { // search results, any tier, grouped
    const auto shown = env_.settings.visible({}, searchApplied_);
    if (shown.empty())
      ImGui::TextColored(ImColor(pal.warn), "No setting matches \"%s\".", searchApplied_.c_str());
    for (const std::string& g : groups) {
      bool header = false;
      for (const std::string& key : shown)
        if (env_.settings.groupOf(key) == g) {
          if (!header) {
            ImGui::SeparatorText(groupTitle(g).c_str());
            noteHeading(groupTitle(g), 2);
            header = true;
          }
          drawSetting(key);
        }
    }
  } else {
    for (const std::string& g : groups) {
      std::vector<std::string> essential, more;
      for (const auto& d : env_.settings.defs())
        if (d.group == g)
          (d.tier == app::Tier::Essential ? essential : more).push_back(d.key);
      if (essential.empty() && more.empty())
        continue;
      const std::string title = groupTitle(g);
      ImGui::SeparatorText(title.c_str());
      noteHeading(title, 2);
      if (g == "View")
        coloured(ImColor(pal.dim), "Saved for you on this computer and used for every board.");
      for (const auto& key : essential)
        drawSetting(key);
      if (g == "View") {
        if (button("Reset accessibility settings")) {
          for (const app::SettingDef& d :
               env_.settings.defs()) // this group only: CPU threads is personal too
            if (d.group == "View" && app::isPersonal(d.key))
              env_.settings.reset(d.key);
          message_ = "Accessibility settings reset: following the system.";
        }
        if (gTree)
          gTree->mutableBack().help = "Every setting in this group goes back to following your system.";
      }
      if (!more.empty()) {
        char label[96];
        const bool open = expanded_.count(g) > 0;
        std::snprintf(label, sizeof label, "%s %zu more %s setting%s##%s", open ? "Hide" : "Show",
                      more.size(), g.c_str(), more.size() == 1 ? "" : "s", g.c_str());
        if (smallButton(label)) {
          if (open)
            expanded_.erase(g);
          else
            expanded_.insert(g);
        }
        if (open)
          for (const auto& key : more)
            drawSetting(key);
        ImGui::Spacing();
      }
    }
  }
  ImGui::EndChild();

  ImGui::Separator();
  if (button("Save for this board"))
    applyToProject();
  sameLineIfFits("Reset all to defaults");
  if (button("Reset all to defaults")) {
    env_.settings.resetAll(app::Scope::Board);
    dirty_ = true;
    lastEdit_ = now_;
    message_ = "The board's settings are back to the profile defaults; your view and accessibility settings "
               "are kept.";
  }
  static char name[64] = "my-profile";
  ImGui::SetNextItemWidth(fitW(px(170)));
  ImGui::InputText("##pname", name, sizeof name);
  note(viz::access::Role::TextInput, "Profile name", name);
  sameLineIfFits("Save as my profile");
  if (button("Save as my profile")) {
    try {
      const fs::path dir = app::userConfigDir() / "profiles";
      fs::create_directories(dir);
      std::ofstream(dir / (std::string(name) + ".json")) << env_.settings.toJson(app::Scope::Board);
      message_ = "Saved profile '" + std::string(name) + "' in " + dir.string();
    } catch (const std::exception& e) {
      message_ = std::string("Could not save the profile: ") + e.what();
    }
  }
  const fs::path dir = app::userConfigDir() / "profiles";
  if (fs::is_directory(dir)) {
    ImGui::SetNextItemWidth(fitW(px(250)));
    const bool loadOpen = ImGui::BeginCombo("##load", "Load one of my profiles...");
    note(viz::access::Role::ComboBox, "Load one of my profiles");
    if (loadOpen) {
      for (const auto& f : fs::directory_iterator(dir))
        if (f.path().extension() == ".json" && selectable(f.path().stem().string(), false)) {
          std::vector<std::string> problems;
          try { // size-capped like every file read whole (app::readTextFile)
            env_.settings.fromJson(app::readTextFile(f.path()), problems, app::Scope::Board);
          } catch (const std::exception& e) {
            problems.emplace_back(e.what());
          }
          message_ = problems.empty() ? "Loaded profile '" + f.path().stem().string() + "'" : problems[0];
          dirty_ = true;
          lastEdit_ = now_;
        }
      ImGui::EndCombo();
    }
  }
  if (!message_.empty()) { // saved, loaded, failed: announced when it changes, a failure at once
    const std::string text = board::kicadDisplayText(message_);
    ImGui::TextWrapped("%s", text.c_str());
    noteStatus(text, "settings message", message_.starts_with("Could not"));
  }
}

// ---- right-hand tabs -------------------------------------------------------------------------------------

void Ui::ensureGround() {
  if (groundGuessed_)
    return;
  groundNets_ = board::guessGroundNets(snapshot_);
  groundNets_.insert(extraGroundNets_.begin(), extraGroundNets_.end());
  groundGuessed_ = true;
}

void Ui::applyNets() {
  ensureGround();
  if (pickedNets_.empty()) {
    board::clearNetSelection(env_.selection);
  } else {
    const auto walk = board::walkNets(snapshot_, pickedNets_, groundNets_, env_.selection.parts);
    board::applyNetSelection(env_.selection, walk, groundNets_);
  }
  dirty_ = true;
  lastEdit_ = now_;
  saveSelection();
}

// The sidecar file next to the board holds the picks and the per-part treatments (never the KiCAD files). A
// command-line --nets wins over the file for this session.
void Ui::loadSelectionOnce() {
  if (selectionLoaded_)
    return;
  selectionLoaded_ = true;
  try {
    const app::StoredSelection st = app::loadSelection(env_.paths.selectionFile);
    if (env_.selection.parts.empty())
      env_.selection.parts = st.parts;
    if (env_.selection.bodies.empty())
      env_.selection.bodies = st.bodies;
    extraGroundNets_ = st.extraGroundNets;
    refineChoices_ = st.refinement;
    if (antennaRef_.empty())
      antennaRef_ = st.antennaRef;
    pickedNets_ = env_.selection.netFilter ? env_.selection.pickedNets : st.pickedNets;
    if (!pickedNets_.empty() && !env_.selection.netFilter)
      applyNets();
  } catch (const std::exception& e) {
    message_ = std::string("The saved model selection could not be read, so it is not used: ") + e.what();
  }
}

void Ui::saveSelection() {
  app::StoredSelection st;
  st.pickedNets = pickedNets_;
  st.extraGroundNets = extraGroundNets_;
  st.parts = env_.selection.parts;
  st.bodies = env_.selection.bodies;
  st.defaultBody = env_.selection.defaultBody;
  st.antennaRef = antennaRef_;
  st.refinement = refineChoices_;
  try {
    app::saveSelection(env_.paths.selectionFile, st);
  } catch (const std::exception& e) {
    message_ = std::string("Could not save the model selection: ") + e.what();
  }
}

// Suggested refinement: the boxes the user switched on, plus the ones typed on the command line, go into the
// selection that every prepare and sweep reads.
void Ui::applyRefinement() {
  if (!typedRefineKept_) {
    typedRefine_ = env_.selection.refine;
    typedRefineKept_ = true;
  }
  env_.selection.refine = typedRefine_;
  env_.selection.refineNotes.clear();
  for (const board::RefineSuggestion& g : app::appliedRefinement(refineSuggestions_, refineChoices_)) {
    env_.selection.refine.push_back(g.box);
    env_.selection.refineNotes.push_back(g.reason);
  }
}

// Finds the suggestions again when the board or the net selection changed, and applies the saved choices.
void Ui::ensureRefinement() {
  loadSelectionOnce();
  std::string nets;
  for (const std::string& n : pickedNets_)
    nets += n + ",";
  const std::string key = strf("%zu|%zu|%s", snapshot_.copper.size(), snapshot_.ports.size(), nets.c_str());
  if (key == refineKey_)
    return;
  refineKey_ = key;
  board::Snapshot s = snapshot_;
  if (env_.settings.text("board_outline") != "whole")
    board::restrictToBoardProper(s);
  refineSuggestions_ = board::suggestRefinement(s, env_.selection);
  applyRefinement();
  if (!app::appliedRefinement(refineSuggestions_, refineChoices_).empty()) {
    dirty_ = true; // a box applied by default or by a saved choice changes the model
    lastEdit_ = now_;
  }
}

// Fine cells in narrow gaps: each suggestion is a box with its reason, applied unless switched off (since
// 2026-12-11, the user's decision: a run should not need the user to find this); it adds cells (the estimate
// above shows them), and the cell is editable. A choice is stored only once the user makes one.
void Ui::drawRefinement() {
  ensureRefinement();
  if (openRefineOnce_ || refineScrollFrames_ > 0) // a screenshot request: open it and bring it into view
    ImGui::SetNextItemOpen(true);
  if (!sectionHeader("Fine cells in narrow gaps"))
    return;
  if (refineScrollFrames_ > 0) {
    ImGui::SetScrollHereY(0.0f);
    --refineScrollFrames_;
  }
  openRefineOnce_ = false;
  wrapped(
      "Where two nets' copper is only a small gap apart close to a port (a coplanar feed's gap to its "
      "ground, a feed to a pour), the field in the gap needs several cells across it, and the mesh presets "
      "do not give them: three cells across such a gap read the line's impedance 15 percent low, five "
      "cells 8 percent low. Each suggestion below is on unless you switch it off: it adds cells and time, "
      "which the estimate above shows. Switch it off for a quick look, not for a result you trust.");
  if (refineSuggestions_.empty()) {
    wrapped("No narrow gap between two nets was found near a port.");
    return;
  }
  bool changed = false;
  for (const board::RefineSuggestion& g : refineSuggestions_) {
    ImGui::PushID(g.id.c_str());
    // a copy: an entry is made only when the user chooses (a missing one is on, the default)
    const auto found = refineChoices_.find(g.id);
    app::RefineChoice choice = found == refineChoices_.end() ? app::RefineChoice{} : found->second;
    bool chose = false;
    bool on = choice.enabled;
    if (checkbox(g.reason.c_str(), &on)) {
      choice.enabled = on;
      chose = true;
    }
    if (choice.enabled) {
      std::string& text = refineText_[g.id];
      if (text.empty())
        text = strf("%.3g", choice.cellMm > 0 ? choice.cellMm : g.cellMm);
      char buf[32];
      std::snprintf(buf, sizeof buf, "%s", text.c_str());
      ImGui::SetNextItemWidth(fitW(px(110)));
      const bool edited = ImGui::InputText("##cell", buf, sizeof buf);
      note(
          viz::access::Role::TextInput,
          strf("Cell size for the gap between %s and %s (mm)", board::kicadDisplayText(g.netA).c_str(),
               board::kicadDisplayText(g.netB).c_str()),
          text,
          "Cell size inside the box in millimetres. Smaller is more accurate and slower; the gap should have "
          "five or more cells across it.");
      ImGui::SameLine();
      ImGui::TextColored(ImColor(pal.dim), "mm cell");
      if (edited) {
        text = buf;
        char* end = nullptr;
        const double v = std::strtod(buf, &end);
        if (end != buf && v > 0) {
          choice.cellMm = std::clamp(
              v, 0.01, g.gapMm); // below 0.01 mm the gap measurement stops; above the gap is no refinement
          chose = true;
        }
      }
      const double cell = choice.cellMm > 0 ? choice.cellMm : g.cellMm;
      ImGui::PushStyleColor(ImGuiCol_Text, pal.dim);
      wrapped(strf("%.1f cells across the %.2f mm gap; box %.1f x %.1f mm.", g.gapMm / cell, g.gapMm,
                   (g.box.x1 - g.box.x0) * 1e3, (g.box.y1 - g.box.y0) * 1e3));
      ImGui::PopStyleColor();
    }
    if (chose) {
      refineChoices_[g.id] = choice;
      changed = true;
    }
    ImGui::PopID();
  }
  if (changed) {
    applyRefinement();
    dirty_ = true;
    lastEdit_ = now_;
    saveSelection();
  }
}

// The model selection: which nets to model (the parts that join them follow), and what each two-terminal
// part is. Collapsed by default: the default is to model everything (docs/ux.md, "Model and view selection").
void Ui::drawModelSelection() {
  if (openModelOnce_ || modelScrollFrames_ > 0) // a screenshot request: open it and bring it into view
    ImGui::SetNextItemOpen(true);
  if (!sectionHeader("Parts and nets in the model (optional)"))
    return;
  if (modelScrollFrames_ > 0) {
    ImGui::SetScrollHereY(0.0f);
    --modelScrollFrames_;
  }
  openModelOnce_ = false;
  ensureGround();
  wrapped("By default everything is modelled. Tick nets to model only those, plus the parts that join them "
          "(resistors, inductors, capacitors and 0 Ω links carry the selection across to the net on their "
          "other side; ICs and connectors are included but not crossed). Ground and plane nets are always "
          "kept.");
  std::set<std::string> nets;
  for (const auto& c : snapshot_.copper)
    if (!c.net.empty())
      nets.insert(c.net);
  bool changed = false;
  bool first = true;
  for (const std::string& n : nets) {
    bool on = pickedNets_.count(n) > 0;
    const std::string label =
        board::kicadDisplayText(n) + (groundNets_.count(n) ? " (looks like ground or a plane)" : "");
    if (!first)
      flowSameLine(checkboxWidth(label.c_str())); // the boxes flow like text instead of running off the pane
    first = false;
    ImGui::PushID(n.c_str()); // the stored name is the id: two stored names can read the same once shown
    const bool hit = checkbox(label.c_str(), &on);
    ImGui::PopID();
    if (hit) {
      if (on)
        pickedNets_.insert(n);
      else
        pickedNets_.erase(n);
      changed = true;
    }
  }
  if (!pickedNets_.empty() && smallButton("Model everything again")) {
    pickedNets_.clear();
    changed = true;
  }
  if (changed)
    applyNets();
  for (const std::string& n : env_.selection.netNotes)
    coloured(ImColor(pal.dim), n);

  // two-terminal parts in the model: what each one is, and the user's override
  bool any = false;
  for (const auto& comp : snapshot_.components) {
    if (!board::isTwoTerminal(comp) || !env_.selection.includes(comp.ref))
      continue;
    if (!any) {
      ImGui::SeparatorText("Two-terminal parts");
      wrapped("What sits between each part's two pads. Auto reads the value; Open, Short or Values override "
              "it (Values: a parallel R, L, C, for example a ferrite bead). A part marked do-not-populate is "
              "open unless you change it.");
      any = true;
    }
    ImGui::PushID(comp.ref.c_str());
    board::PartTreatment t;
    if (const auto it = env_.selection.parts.find(comp.ref); it != env_.selection.parts.end())
      t = it->second;
    const board::PartModel pm = board::modelPart(comp, t);
    std::string what = pm.kind == board::PartModel::Kind::Lumped
                           ? (pm.shortIt ? "short"
                                         : strf("%s%s%s", pm.r ? strf("R %.4g Ω ", *pm.r).c_str() : "",
                                                pm.l ? strf("L %.4g nH ", *pm.l * 1e9).c_str() : "",
                                                pm.c ? strf("C %.4g pF", *pm.c * 1e12).c_str() : ""))
                       : pm.kind == board::PartModel::Kind::Open ? "open"
                                                                 : "not modelled";
    const std::string row = comp.ref + "  " + comp.value + (comp.dnp ? "  [DNP]" : "");
    rowText(row, px(190)); // the value is the user's text: read out, and checked for characters with no glyph
    static const char* names[] = {"Auto", "Open", "Short", "Values"};
    int cur = static_cast<int>(t.state);
    ImGui::SetNextItemWidth(fitW(px(110)));
    const bool open = ImGui::BeginCombo("##treat", names[cur]);
    note(viz::access::Role::ComboBox, strf("Treatment of %s", comp.ref.c_str()), names[cur],
         "Auto reads the value field; Open leaves the gap empty; Short is a 0 Ω link; Values sets R, L and "
         "C");
    if (open) {
      for (int i = 0; i < 4; ++i)
        if (selectable(names[i], i == cur)) {
          t.state = static_cast<board::PartTreatment::State>(i);
          env_.selection.parts[comp.ref] = t;
          if (!pickedNets_.empty())
            applyNets();
          dirty_ = true;
          lastEdit_ = now_;
          saveSelection();
        }
      ImGui::EndCombo();
    }
    ImGui::SameLine();
    ImGui::TextColored(ImColor(pal.dim), "%s", what.c_str());
    if (t.state == board::PartTreatment::State::Values) {
      auto& txt = partText_[comp.ref];
      if (txt[0].empty() && txt[1].empty() && txt[2].empty()) { // fill from the saved values
        if (t.r)
          txt[0] = strf("%g", *t.r);
        if (t.l)
          txt[1] = strf("%gn", *t.l * 1e9);
        if (t.c)
          txt[2] = strf("%gp", *t.c * 1e12);
      }
      const char* hint[3] = {"R (Ω, e.g. 600)", "L (e.g. 100n)", "C (e.g. 0.2p)"};
      for (int k = 0; k < 3; ++k) {
        char buf[32];
        std::snprintf(buf, sizeof buf, "%s", txt[static_cast<std::size_t>(k)].c_str());
        ImGui::SetNextItemWidth(fitW(px(150)));
        const bool edited = ImGui::InputTextWithHint(strf("##v%d", k).c_str(), hint[k], buf, sizeof buf);
        note(viz::access::Role::TextInput,
             strf("%s of %s",
                  k == 0   ? "Resistance"
                  : k == 1 ? "Inductance"
                           : "Capacitance",
                  comp.ref.c_str()),
             txt[static_cast<std::size_t>(k)], hint[k]);
        ImGui::SameLine();
        if (edited) {
          txt[static_cast<std::size_t>(k)] = buf;
          const std::string v = buf;
          board::PartTreatment nt = env_.selection.parts[comp.ref];
          const auto x = v.empty() ? std::optional<double>()
                         : k == 0  ? board::parseResistance(v)
                         : k == 1  ? board::parseInductance(v + (v.back() == 'H' ? "" : "H"))
                                   : board::parseCapacitance(v);
          (k == 0 ? nt.r : k == 1 ? nt.l : nt.c) = x;
          env_.selection.parts[comp.ref] = nt;
          if (!pickedNets_.empty())
            applyNets();
          dirty_ = true;
          lastEdit_ = now_;
          saveSelection();
        }
      }
      ImGui::NewLine();
    }
    ImGui::PopID();
  }
  if (!any)
    ImGui::TextColored(ImColor(pal.dim), "No two-terminal parts in the model (or this board file has no pad "
                                         "data: export it again from KiCAD).");

  // component bodies: the footprint outline extruded by the body height (settings), as a dielectric or metal
  // block
  bool anyBody = false;
  for (const auto& comp : snapshot_.components) {
    if (comp.body.empty() || !env_.selection.includes(comp.ref))
      continue;
    if (!anyBody) {
      ImGui::SeparatorText("Component bodies");
      wrapped(
          "Each part's footprint outline, extruded by the body height (Settings, PCB). Default follows the "
          "\"Component bodies\" setting; the others override it for this part. A dielectric body uses the "
          "part's "
          "permittivity below, or the setting's.");
      anyBody = true;
    }
    ImGui::PushID((comp.ref + "#body").c_str());
    const auto it = env_.selection.bodies.find(comp.ref);
    int cur = it == env_.selection.bodies.end() ? 0 : 1 + static_cast<int>(it->second.kind);
    static const char* bodyNames[] = {"Default", "Ignore", "Dielectric", "Metal"};
    const std::string row = comp.ref + "  " + comp.value;
    rowText(row, px(190));
    ImGui::SetNextItemWidth(fitW(px(110)));
    const bool open = ImGui::BeginCombo("##body", bodyNames[cur]);
    note(viz::access::Role::ComboBox, strf("Body of %s", comp.ref.c_str()), bodyNames[cur],
         "Default follows the Component bodies setting; Ignore leaves the body out; Dielectric and Metal "
         "fill it");
    if (open) {
      for (int i = 0; i < 4; ++i)
        if (selectable(bodyNames[i], i == cur)) {
          if (i == 0) {
            env_.selection.bodies.erase(comp.ref);
          } else {
            board::BodyTreatment bt;
            bt.kind = static_cast<board::BodyKind>(i - 1);
            bt.epsilonR = it == env_.selection.bodies.end() ? env_.settings.number("component_body_eps")
                                                            : it->second.epsilonR;
            env_.selection.bodies[comp.ref] = bt;
          }
          dirty_ = true;
          lastEdit_ = now_;
          saveSelection();
        }
      ImGui::EndCombo();
    }
    const auto now = env_.selection.bodies.find(comp.ref); // re-found: the combo may just have changed it
    if (now != env_.selection.bodies.end() && now->second.kind == board::BodyKind::Dielectric) {
      float eps = static_cast<float>(now->second.epsilonR);
      flowSameLine(px(110));
      ImGui::SetNextItemWidth(fitW(px(140)));
      if (sliderFloat(strf("Permittivity of %s", comp.ref.c_str()).c_str(), "##beps", &eps, 1.0f, 30.0f,
                      "εᵣ %.1f")) {
        env_.selection.bodies[comp.ref].epsilonR = static_cast<double>(eps);
        dirty_ = true;
        lastEdit_ = now_;
        saveSelection();
      }
    }
    ImGui::PopID();
  }
}

void Ui::drawPreviewTab(float w, float h) {
  const board::Snapshot& s = snapshot_;
  if (prepared_) {
    checkbox("Show the model as the solver sees it (grid and copper edges)", &showVoxelModel_);
    h -= ImGui::GetFrameHeightWithSpacing();
  }
  ImDrawList* dl = ImGui::GetWindowDrawList();
  const ImVec2 origin = ImGui::GetCursorScreenPos();
  const float drawH = std::max(120.0f, h - 190);
  dl->AddRectFilled(origin, {origin.x + w, origin.y + drawH}, pal.plotBg);
  if (prepared_) {
    const auto& m = prepared_->model;
    const double x0 = m.originX, y0 = m.originY, dx = m.grid.length(fdtd::X), dy = m.grid.length(fdtd::Y);
    const double scale = std::min((w - 20) / dx, (drawH - 20) / dy);
    // y points down, as in KiCad (the snapshot keeps KiCad's coordinates): drawn with y up, the preview
    // showed the board upside down next to the editor (the user, 2026-12-11)
    auto P = [&](double x, double y) {
      return ImVec2(origin.x + 10 + static_cast<float>((x - x0) * scale),
                    origin.y + 10 + static_cast<float>((y - y0) * scale));
    };
    // domain, with the absorbing layer shaded
    dl->AddRect(P(x0, y0), P(x0 + dx, y0 + dy), pal.geoBox, 0, 0, 1.0f);
    const double pml = static_cast<double>(prepared_->plan.pmlCells) * prepared_->plan.coarseCell;
    dl->AddRectFilled(P(x0, y0 + dy), P(x0 + dx, y0 + dy - pml), alpha(pal.pml, 120));
    dl->AddRectFilled(P(x0, y0 + pml), P(x0 + dx, y0), alpha(pal.pml, 120));
    dl->AddRectFilled(P(x0, y0 + dy), P(x0 + pml, y0), alpha(pal.pml, 120));
    dl->AddRectFilled(P(x0 + dx - pml, y0 + dy), P(x0 + dx, y0), alpha(pal.pml, 120));
    // board outline and copper
    std::vector<ImVec2> pts;
    for (const auto& p : s.outline)
      pts.push_back(P(p.x, p.y));
    dl->AddPolyline(pts.data(), static_cast<int>(pts.size()), pal.geoOutline, ImDrawFlags_Closed, 1.5f);
    for (const auto& c : s.copper) {
      if (!env_.selection.includes(c.owner) || !env_.selection.netIncluded(c.net))
        continue;
      pts.clear();
      for (const auto& p : c.outer)
        pts.push_back(P(p.x, p.y));
      const bool top = !s.stackup.empty() && c.layer == s.stackup.front().name;
      dl->AddPolyline(pts.data(), static_cast<int>(pts.size()), top ? pal.geoTop : alpha(pal.geoOther, 160),
                      ImDrawFlags_Closed, 1.0f);
    }
    // component bodies that are in the model (a dielectric block in blue, a metal one in grey), by their
    // outline
    for (const auto& comp : s.components) {
      if (comp.body.empty() || !env_.selection.includes(comp.ref))
        continue;
      const auto it = env_.selection.bodies.find(comp.ref);
      const std::string mode = it != env_.selection.bodies.end()
                                   ? (it->second.kind == board::BodyKind::Dielectric ? "dielectric"
                                      : it->second.kind == board::BodyKind::Metal    ? "metal"
                                                                                     : "ignore")
                                   : env_.settings.text("component_bodies");
      if (mode == "ignore")
        continue;
      std::vector<ImVec2> bp;
      for (const auto& p : comp.body)
        bp.push_back(P(p.x, p.y));
      const ImU32 fill = mode == "metal" ? IM_COL32(170, 170, 180, 70) : IM_COL32(86, 180, 233, 60);
      std::vector<std::array<double, 2>> flat;
      for (const ImVec2& q : bp)
        flat.push_back({q.x, q.y});
      for (const auto& t : viz::triangulate(flat))
        dl->AddTriangleFilled(bp[t[0]], bp[t[1]], bp[t[2]], fill);
      dl->AddPolyline(bp.data(), static_cast<int>(bp.size()), alpha(fill, 200), ImDrawFlags_Closed, 1.5f);
      dl->AddText({bp[0].x + 2, bp[0].y - 14}, pal.dim, comp.ref.c_str());
    }
    if (showVoxelModel_) {
      // What the solver actually has: the grid lines, the copper as forced edges (thick on the top layer,
      // faint on the others) and the ports' edges. A staircased edge or a widened port shows here before a
      // result is trusted.
      const auto& gr = m.grid;
      auto G = [&](double gx, double gy) { return P(gx + m.originX, gy + m.originY); };
      const std::size_t lines = std::max(gr.nodes(fdtd::X), gr.nodes(fdtd::Y));
      const std::size_t every = std::max<std::size_t>(1, lines / 160); // keep the grid readable on big models
      for (std::size_t i = 0; i < gr.nodes(fdtd::X); i += every)
        dl->AddLine(G(gr.edge(fdtd::X, i), 0), G(gr.edge(fdtd::X, i), gr.length(fdtd::Y)),
                    alpha(pal.gridLine, 90));
      for (std::size_t j = 0; j < gr.nodes(fdtd::Y); j += every)
        dl->AddLine(G(0, gr.edge(fdtd::Y, j)), G(gr.length(fdtd::X), gr.edge(fdtd::Y, j)),
                    alpha(pal.gridLine, 90));
      std::size_t kTopNode = 0;
      for (std::size_t i = 0; i < s.stackup.size(); ++i)
        if (s.stackup[i].copper)
          kTopNode = std::max(kTopNode, m.copperPlaneNode[i]);
      const std::size_t plate = gr.nodes(fdtd::X) * gr.nodes(fdtd::Y);
      const std::size_t stride = std::max<std::size_t>(1, m.pecEdges.size() / 60000);
      for (std::size_t n = 0; n < m.pecEdges.size(); n += stride) {
        const auto& e = m.pecEdges[n];
        if (e.axis == fdtd::Z)
          continue;
        const std::size_t k = e.node / plate, i = e.node % gr.nodes(fdtd::X),
                          j = (e.node % plate) / gr.nodes(fdtd::X);
        const bool top = k == kTopNode;
        const ImVec2 a = G(gr.edge(fdtd::X, i), gr.edge(fdtd::Y, j));
        const ImVec2 b = e.axis == fdtd::X ? G(gr.edge(fdtd::X, i + 1), gr.edge(fdtd::Y, j))
                                           : G(gr.edge(fdtd::X, i), gr.edge(fdtd::Y, j + 1));
        dl->AddLine(a, b, top ? pal.geoTop : alpha(pal.geoOther, 90), top ? 2.5f : 1.0f);
      }
      for (const auto& port : m.ports)
        for (const auto& pe : port.edges) {
          const auto& ed = pe.edge;
          const ImVec2 a = G(gr.edge(fdtd::X, ed.i), gr.edge(fdtd::Y, ed.j));
          if (ed.component == fdtd::Z) {
            dl->AddCircleFilled(a, 3.5f, pal.geoPort);
          } else {
            const ImVec2 b = ed.component == fdtd::X ? G(gr.edge(fdtd::X, ed.i + 1), gr.edge(fdtd::Y, ed.j))
                                                     : G(gr.edge(fdtd::X, ed.i), gr.edge(fdtd::Y, ed.j + 1));
            dl->AddLine(a, b, pal.geoPort, 3.5f);
          }
        }
    }
    for (const auto& v : s.vias) {
      const ImVec2 c = P(v.x, v.y);
      dl->AddCircle(c, std::max(1.5f, static_cast<float>(0.5 * v.diameter * scale)), alpha(pal.geoVia, 200),
                    12);
    }
    for (const auto& pl : prepared_->model.ports) {
      for (const auto& pd : s.ports)
        if (pd.name == pl.name) {
          const ImVec2 a = P(pd.a.x, pd.a.y), b = P(pd.b.x, pd.b.y);
          dl->AddCircleFilled(a, 5, pal.geoPort);
          dl->AddLine(a, b, pal.geoPort, 2);
          dl->AddText({a.x + 8, a.y - 18}, pal.geoPortText, (std::string("port ") + pd.name).c_str());
        }
    }
    drawLegend(dl, {std::max(origin.x + 10, origin.x + w - (legendOpen_[0] ? 400.0f : 120.0f)), origin.y + 8},
               "Legend",
               {{LegendItem::Line, pal.geoTop, "top copper layer"},
                {LegendItem::Line, pal.geoOther, "other copper layers"},
                {LegendItem::Line, pal.geoOutline, "board outline"},
                {LegendItem::Ring, pal.geoVia, "via"},
                {LegendItem::Dot, pal.geoPort, "port (where the signal is applied)"},
                {LegendItem::Swatch, pal.pml, "absorbing layer (edge of the domain)"},
                {LegendItem::Line, pal.geoBox, "domain (free space around the board)"},
                {LegendItem::Swatch, IM_COL32(86, 180, 233, 120),
                 "component body in the model (blue: dielectric, grey: metal)"}},
               "legendPreview", legendOpen_[0]);
  } else {
    // wrapped at the pane's width: a refusal is a long sentence and must not run off the pane (720 px window)
    dl->AddText(ImGui::GetFont(), ImGui::GetFontSize(), {origin.x + px(14), origin.y + px(14)}, pal.bad,
                prepareError_.empty() ? "Preparing the model..." : prepareError_.c_str(), nullptr,
                std::max(w - px(28), px(100)));
  }
  ImGui::Dummy({w, drawH});

  if (sectionHeader("Before you run: estimate and assumptions", ImGuiTreeNodeFlags_DefaultOpen) &&
      prepared_) {
    const auto& g = prepared_->model.grid;
    wrapped(strf("Band of interest %.4g - %.4g GHz   |   S11 reported %.4g - %.4g GHz   |   source covers "
                 "%.4g - %.4g GHz",
                 prepared_->plan.bandHz[0] * 1e-9, prepared_->plan.bandHz[1] * 1e-9,
                 prepared_->plan.sweepHz[0] * 1e-9, prepared_->plan.sweepHz[1] * 1e-9,
                 prepared_->plan.excitationHz[0] * 1e-9, prepared_->plan.excitationHz[1] * 1e-9));
    wrapped(strf("Grid %zu x %zu x %zu = %.2f million cells, smallest cell %.3g mm", g.cells(fdtd::X),
                 g.cells(fdtd::Y), g.cells(fdtd::Z), static_cast<double>(g.cellCount()) * 1e-6,
                 estimate_.smallestCell * 1e3));
    coloured(ImColor(estimate_.exceedsMemory ? pal.bad : pal.text),
             strf("Estimate: about %s of memory, ~%zu steps, roughly %s on the %s",
                  fmtBytes(estimate_.memoryBytes).c_str(), estimate_.steps,
                  fmtTime(estimate_.seconds).c_str(), backend_.name.c_str()));
    coloured(ImColor(pal.dim), "(a rough guide: the run stops by itself when the signal has decayed)");
    // the host memory decision in words, refusal or warning, both figures named (docs/ux.md, "Host memory")
    if (!hostVerdict_.text.empty())
      coloured(ImColor(hostVerdict_.refuse ? pal.bad : pal.warn), hostVerdict_.text);
    if (env_.settings.text("mesh_preset") == "coarse")
      coloured(ImColor(pal.warn), "Coarse mesh: resonances can shift by several percent. Use it for a "
                                  "quick look, then re-run at Medium or Fine.");
    const auto& v = env_.settings.currentVariant();
    wrapped(strf("Assumptions: profile \"%s\" [%s]. %s", v.name.c_str(), v.status.c_str(), v.source.c_str()));
    // One list a screen reader can step over (there can be a hundred lines), named with its count.
    beginGroup(viz::access::Role::List, strf("Model notes, %zu", prepared_->model.notes.size()));
    for (const auto& n : prepared_->model.notes)
      wrapped("- " + n);
    endGroup();
  }
  drawModelSelection();
  drawRefinement();
  drawProbePanel();
  drawSweepPanel();
  drawSupportLink();
}

// The "Support this project" link at the end of the Preview tab (docs/ux.md, "Support this project"; the
// user's request of 2026-12-26): last in the tab, so it adds nothing above the fold and moves no other
// control, and link-style (accent-coloured text, no fill until hovered) so it stays quiet. A press opens the
// donation page in the browser; a screenshot run (headless) opens nothing unless EMFDTD_OPEN_URL_LOG asks for
// the press to be recorded (scripts/ui_support_check.sh).
void Ui::drawSupportLink() {
  ImGui::Spacing();
  ImGui::Separator();
  const std::string url(app::kSupportUrl);
  // Hover and press only tint it with the accent: the theme's solid button blue made the accent text
  // unreadable (seen in the dark theme's screenshot, 2026-12-26).
  ImGui::PushStyleColor(ImGuiCol_Button, ImVec4(0, 0, 0, 0));
  ImGui::PushStyleColor(ImGuiCol_ButtonHovered, ImColor(alpha(pal.accent, 40)).Value);
  ImGui::PushStyleColor(ImGuiCol_ButtonActive, ImColor(alpha(pal.accent, 70)).Value);
  ImGui::PushStyleColor(ImGuiCol_Text, ImColor(pal.accent).Value);
  const char* label = "Support this project (Ko-fi)";
  const bool pressed = button(label);
  ImGui::PopStyleColor(4);
  { // underlined, as links are: at rest it is only coloured text, which "differentiate without colour" and a
    // reader who cannot tell the accent from the text colour would not see as a control (2026-12-26
    // screenshot)
    const ImVec2 pad = ImGui::GetStyle().FramePadding, at = ImGui::GetItemRectMin();
    const float y = at.y + pad.y + ImGui::GetFontSize();
    ImGui::GetWindowDrawList()->AddLine({at.x + pad.x, y}, {at.x + pad.x + ImGui::CalcTextSize(label).x, y},
                                        pal.accent, std::max(1.0f, px(1)));
  }
  if (gTree)
    gTree->mutableBack().help = "Opens " + url + " in your web browser. " + std::string(app::kSupportNote);
  ImGui::SetItemTooltip("%s", url.c_str()); // the pointer's view of the address the help above gives
  if (pressed) {
    const char* log = std::getenv("EMFDTD_OPEN_URL_LOG");
    if (headless_ && !(log && *log)) {
      supportMessage_ = "Not opened in a screenshot run: " + url;
    } else {
      const std::string error = app::openUrl(url);
      supportMessage_ = error.empty() ? "Opened " + url + " in your browser."
                                      : "Could not open the browser (" + error + "). The page is " + url;
    }
  }
  // The result of a press goes beside the button when a fair part of it fits there (else on its own row), so
  // it is in view right after the press: under the note it was cut off by the bottom of the pane.
  if (!supportMessage_.empty()) { // announced when it changes, a failure at once
    if (fitsOnLine(std::min(ImGui::CalcTextSize(supportMessage_.c_str()).x, px(200))))
      ImGui::SameLine();
    ImGui::PushTextWrapPos(0.0f);
    ImGui::TextUnformatted(supportMessage_.c_str());
    ImGui::PopTextWrapPos();
    noteStatus(supportMessage_, "support link", supportMessage_.starts_with("Could not"));
  }
  coloured(ImColor(pal.dim), std::string(app::kSupportNote));
}

viz::Rgb Ui::fieldColour(bool light, bool positive) const {
  const std::string key =
      std::string("colour_") + (light ? "light_" : "dark_") + (positive ? "positive" : "negative");
  try {
    const auto c = app::parseColour(env_.settings.text(key));
    return {c[0], c[1], c[2]};
  } catch (const std::exception&) { // a bad saved value: fall back to the theme default
    return light ? (positive ? viz::kLightPositive : viz::kLightNegative)
                 : (positive ? viz::kDarkPositive : viz::kDarkNegative);
  }
}

// The S11 tab: the plot in dB (default), the Smith chart, or impedance and VSWR against frequency. All three
// show the same sweep; the chart and the numbers are derived from the complex S11.
void Ui::drawS11Tab(float w, float h) {
  bool haveRun, haveSweep;
  {
    std::lock_guard<std::mutex> lock(mu_);
    haveRun = !liveS11_.s11.empty();
    haveSweep = !sweepPoints_.empty();
  }
  if (!prepared_ || (!haveRun && !haveSweep)) {
    drawS11Plot(w, h); // the waiting message
    return;
  }
  static const char* names[4] = {"S11 in dB", "Smith chart", "Impedance and VSWR", "Sweep overlay"};
  auto available = [&](int i) { return i == 3 ? haveSweep : haveRun; };
  if (!available(s11View_))
    s11View_ = haveRun ? 0 : 3;
  bool first = true;
  for (int i = 0; i < 4; ++i) {
    if (!available(i))
      continue;
    if (!first) // the row wraps instead of running off the pane (at 200 % text it did, 2026-12-17)
      sameLineIfFits(names[i]);
    first = false;
    const bool on = s11View_ == i;
    if (on)
      ImGui::PushStyleColor(ImGuiCol_Button, ImGui::GetStyleColorVec4(ImGuiCol_ButtonActive));
    if (button(names[i]))
      s11View_ = i;
    if (on)
      ImGui::PopStyleColor();
    if (gTree) {
      gTree->mutableBack().checkable = true;
      gTree->mutableBack().checked = on;
    }
  }
  if (haveRun) { // freeze-and-compare: keep this run's S11 as a grey dashed reference under the next runs
    const char* pinLabel = pinnedS11_.s11.empty() ? "Pin this S11 as a reference" : "Replace the pinned S11";
    sameLineIfFits(pinLabel);
    if (button(pinLabel)) {
      std::lock_guard<std::mutex> lock(mu_);
      pinnedS11_ = liveS11_;
      pinnedLabel_ = "pinned " + app::timestamp();
    }
    if (!pinnedS11_.s11.empty()) {
      sameLineIfFits("Clear the pin");
      if (button("Clear the pin")) {
        std::lock_guard<std::mutex> lock(mu_);
        pinnedS11_ = {};
      }
    }
  }
  if (haveRun && s11View_ != 3) { // the numbers behind the plots, for a screen reader or exact values
    flowSameLine(checkboxWidth("Show as a table"));
    checkbox("Show as a table", &s11Table_);
  }
  // What is left under the buttons, however many rows they took (`h` was the room above them).
  const float rest = std::max(px(120), std::min(h, ImGui::GetContentRegionAvail().y));
  if (s11Table_ && haveRun && s11View_ != 3)
    drawS11Table(w, rest);
  else if (s11View_ == 3)
    drawSweepOverlay(w, rest);
  else if (s11View_ == 1)
    drawSmithChart(w, rest);
  else if (s11View_ == 2)
    drawImpedancePlot(w, rest);
  else
    drawS11Plot(w, rest);
}

void Ui::drawS11Table(float w, float h) {
  fdtd::SParam1 s;
  {
    std::scoped_lock lock(mu_);
    s = liveS11_;
  }
  const double z0 = prepared_ ? prepared_->plan.portImpedanceOhm : 50.0;
  beginGroup(viz::access::Role::List, strf("S11 table, %zu frequencies", s.s11.size()));
  constexpr ImGuiTableFlags flags = ImGuiTableFlags_ScrollY | ImGuiTableFlags_RowBg |
                                    ImGuiTableFlags_BordersInnerH | ImGuiTableFlags_SizingStretchProp;
  if (ImGui::BeginTable("##s11table", 4, flags, {w, std::max(px(120), h)})) {
    ImGui::TableSetupScrollFreeze(0, 1); // the column names stay at the top
    for (const char* name : {"Frequency (GHz)", "|S11| (dB)", "Impedance (Ω)", "VSWR"})
      ImGui::TableSetupColumn(name);
    ImGui::TableHeadersRow();
    for (std::size_t i = 0; i < s.s11.size(); ++i) {
      const double db = 20 * std::log10(std::max(std::abs(s.s11[i]), 1e-6));
      const auto z = fdtd::impedanceFromGamma(s.s11[i], z0);
      const double vswr = fdtd::vswr(s.s11[i]);
      ImGui::TableNextRow();
      ImGui::TableNextColumn();
      ImGui::Text("%.4f", s.frequenciesHz[i] * 1e-9);
      ImGui::TableNextColumn();
      ImGui::Text("%.2f", db);
      ImGui::TableNextColumn();
      ImGui::Text("%.1f %s j%.1f", z.real(), z.imag() < 0 ? "−" : "+", std::abs(z.imag()));
      ImGui::TableNextColumn();
      ImGui::Text("%.2f", vswr);
      noteText(strf("%s, impedance %.1f %s j%.1f Ω, VSWR %.2f",
                    viz::readout(s.frequenciesHz[i], db, "dB", 2).c_str(), z.real(),
                    z.imag() < 0 ? "minus" : "plus", std::abs(z.imag()), vswr));
    }
    ImGui::EndTable();
  }
  endGroup();
}

void Ui::drawS11Plot(float w, float h) {
  fdtd::SParam1 s;
  {
    std::lock_guard<std::mutex> lock(mu_);
    s = liveS11_;
  }
  ImDrawList* dl = ImGui::GetWindowDrawList();
  const ImVec2 o = ImGui::GetCursorScreenPos();
  // Margins from the text they hold, so they grow with the text size (fixed pixels overlapped at 200 %,
  // 2026-12-17): the y axis's title above it, its numbers at the left, two lines (numbers, title) below.
  const float lineH = ImGui::GetTextLineHeight(), pad = px(6);
  const float L = ImGui::CalcTextSize("-100").x + 2 * pad, T = lineH + 2 * pad, B = 2 * lineH + 3 * pad,
              R = px(20);
  const ImVec2 p0{o.x + L, o.y + T}, p1{o.x + w - R, o.y + h - B};
  dl->AddRectFilled(o, {o.x + w, o.y + h}, pal.plotBg);
  const auto& plan = prepared_ ? prepared_->plan : app::RunPlan{};
  if (!prepared_ || s.s11.empty()) {
    dl->AddText({o.x + 14, o.y + 14}, pal.dim,
                "S11 (how much power reflects back) appears here as the run proceeds.");
    ImGui::Dummy({w, h});
    return;
  }
  const double f0 = plan.sweepHz[0], f1 = plan.sweepHz[1];
  double lo = -30;
  for (const auto& c : s.s11)
    lo = std::min(lo, 20 * std::log10(std::max(std::abs(c), 1e-6)) - 2);
  lo = std::floor(lo / 10) * 10;
  auto X = [&](double f) { return p0.x + static_cast<float>((f - f0) / (f1 - f0)) * (p1.x - p0.x); };
  auto Y = [&](double db) { return p0.y + static_cast<float>((0 - db) / (0 - lo)) * (p1.y - p0.y); };
  // band of interest and channel markers
  dl->AddRectFilled({X(plan.bandHz[0]), p0.y}, {X(plan.bandHz[1]), p1.y}, alpha(pal.curve, 40));
  // Channel lines, and their names on up to three rows: each on the first row where it does not touch a
  // neighbour, else left out (the line stays; the legend says what the lines are).
  {
    const auto& channels = env_.settings.currentVariant().channels;
    std::vector<float> rowEnd(3, -1e9f);
    for (const auto& ch : channels) {
      const float x = X(ch.centerHz);
      dl->AddLine({x, p0.y}, {x, p1.y}, alpha(pal.geoBox, 160), 1);
      const float width = ImGui::CalcTextSize(ch.label.c_str()).x;
      for (std::size_t row = 0; row < rowEnd.size(); ++row)
        if (x + 3 >= rowEnd[row] + pad && x + 3 + width <= p1.x) {
          dl->AddText({x + 3, p0.y + 2 + lineH * static_cast<float>(row)}, pal.dim, ch.label.c_str());
          rowEnd[row] = x + 3 + width;
          break;
        }
    }
  }
  for (double db = 0; db >= lo; db -= 10) { // dB grid, numbers right-aligned against the axis
    dl->AddLine({p0.x, Y(db)}, {p1.x, Y(db)}, pal.gridLine);
    const std::string t = strf("%.0f", db);
    dl->AddText({p0.x - pad - ImGui::CalcTextSize(t.c_str()).x, Y(db) - lineH / 2}, pal.dim, t.c_str());
  }
  dl->AddText({o.x + pad, o.y + pad}, pal.dim, "|S11| (dB)"); // the y axis's title, above its numbers
  // -10 dB reference, dashed so it does not rely on colour; its name at the left, over the line, where the
  // legend (lower right) does not cover it
  for (float x = p0.x; x < p1.x; x += 12)
    dl->AddLine({x, Y(-10)}, {std::min(x + 6, p1.x), Y(-10)}, pal.good, 1.5f);
  dl->AddText({p0.x + pad, Y(-10) - lineH - 2}, pal.good, "-10 dB: a good match");
  { // frequency numbers centred under their ticks, kept inside the plot's width, then the axis title
    std::vector<float> centres, widths;
    std::vector<std::string> texts;
    for (int i = 0; i <= 4; ++i) {
      const double f = f0 + (f1 - f0) * i / 4.0;
      texts.push_back(ghz(f));
      widths.push_back(ImGui::CalcTextSize(texts.back().c_str()).x);
      centres.push_back(std::clamp(X(f), o.x + widths.back() / 2, o.x + w - widths.back() / 2));
    }
    const auto keep = viz::labelsThatFit(centres, widths, pad);
    for (std::size_t i = 0; i < texts.size(); ++i)
      if (keep[i])
        dl->AddText({centres[i] - widths[i] / 2, p1.y + pad}, pal.dim, texts[i].c_str());
    const char* title = "frequency (GHz)";
    dl->AddText({(p0.x + p1.x - ImGui::CalcTextSize(title).x) / 2, p1.y + lineH + 2 * pad}, pal.dim, title);
  }
  dl->PushClipRect(p0, p1, true); // a saved run's sweep can be wider than the axis
  std::vector<ImVec2> line;
  for (std::size_t i = 0; i < s.s11.size(); ++i)
    line.push_back(
        {X(s.frequenciesHz[i]), Y(std::max(20 * std::log10(std::max(std::abs(s.s11[i]), 1e-6)), lo))});
  if (!pinnedS11_.s11.empty()) { // dashed grey: the reference pinned from an earlier run
    std::vector<ImVec2> ref;
    for (std::size_t i = 0; i < pinnedS11_.s11.size(); ++i)
      ref.push_back({X(pinnedS11_.frequenciesHz[i]),
                     Y(std::max(20 * std::log10(std::max(std::abs(pinnedS11_.s11[i]), 1e-6)), lo))});
    for (std::size_t i = 0; i + 1 < ref.size(); i += 2)
      dl->AddLine(ref[i], ref[i + 1], pal.dim, 2.0f);
  }
  dl->AddPolyline(line.data(), static_cast<int>(line.size()), pal.curve, 0, 2.5f);
  if (noColourOnly_) // Differentiate without color: the curve also has marks, the pinned one is dashed
    for (std::size_t i = 0; i < line.size(); i += std::max<std::size_t>(1, line.size() / 20))
      dl->AddRect({line[i].x - 3, line[i].y - 3}, {line[i].x + 3, line[i].y + 3}, pal.curve, 0, 0, 1.5f);
  dl->PopClipRect();
  std::array<float, 4> bestLabel{}; // x0, y0, x1, y1 of the label and dot, so the legend keeps clear of it
  std::size_t best = 0;
  for (std::size_t i = 1; i < s.s11.size(); ++i)
    if (std::abs(s.s11[i]) < std::abs(s.s11[best]))
      best = i;
  const double bdb = 20 * std::log10(std::max(std::abs(s.s11[best]), 1e-6));
  dl->AddCircleFilled({X(s.frequenciesHz[best]), Y(bdb)}, 4, pal.text);
  char t[96];
  std::snprintf(t, sizeof t, "best %.1f dB at %.3f GHz", bdb, s.frequenciesHz[best] * 1e-9);
  {
    // beside the dot, on whichever side has room, and never below the plot
    const ImVec2 size = ImGui::CalcTextSize(t);
    const float dotX = X(s.frequenciesHz[best]), dotY = Y(bdb);
    const float x = dotX + 8 + size.x <= p1.x ? dotX + 8 : std::max(p0.x, dotX - 8 - size.x);
    const float y = std::min(dotY + 4, p1.y - size.y - 2);
    dl->AddText({x, y}, pal.text, t);
    bestLabel = {x - 4, std::min(y, dotY - 6), x + size.x + 4, std::max(y + size.y, dotY + 6)};
  }
  if (gTree) { // the plot in words: the best match, and where the match is better than -10 dB
    std::string below;
    double first = 0, last = 0;
    for (std::size_t i = 0; i < s.s11.size(); ++i)
      if (20 * std::log10(std::max(std::abs(s.s11[i]), 1e-6)) <= -10) {
        if (first == 0)
          first = s.frequenciesHz[i];
        last = s.frequenciesHz[i];
      }
    below = first > 0 ? strf("Better than -10 dB from %.3f to %.3f GHz.", first * 1e-9, last * 1e-9)
                      : "Never better than -10 dB: the antenna is not matched in this sweep.";
    gTree->add(
        {.id = controlId(ImGui::GetID("##s11plot")), // the plot below: focus moves to it
         .role = viz::access::Role::Image,
         .name = strf("Plot of S11 in dB against frequency, %.3f to %.3f GHz. Best match %.1f dB at %.3f "
                      "GHz. %s",
                      s.frequenciesHz.front() * 1e-9, s.frequenciesHz.back() * 1e-9, bdb,
                      s.frequenciesHz[best] * 1e-9, below.c_str()),
         .help = "With the keyboard focus here, the arrow keys move a cursor along the curve and it is "
                 "read out; Page Up and Page Down jump a tenth, Home and End go to the ends.",
         .x = p0.x,
         .y = p0.y,
         .w = p1.x - p0.x,
         .h = p1.y - p0.y,
         .focusable = true});
  }
  { // the readout cursor: the mouse over the plot, or the keyboard once the plot has the focus
    std::vector<float> xs;
    xs.reserve(line.size());
    for (const ImVec2& q : line)
      xs.push_back(q.x);
    ImGui::SetCursorScreenPos(p0);
    ImGui::SetNextItemAllowOverlap(); // the legend drawn later keeps its own clicks
    // a11y: recorded above as the plot's image node; this takes the mouse and the keyboard
    ImGui::InvisibleButton("##s11plot", {std::max(1.0f, p1.x - p0.x), std::max(1.0f, p1.y - p0.y)});
    serveRequest(controlId(ImGui::GetItemID()));
    const int at = plotCursor(xs, s11Cursor_, best, p0.x, p1.x);
    if (at >= 0) {
      const auto i = static_cast<std::size_t>(at);
      const double db = 20 * std::log10(std::max(std::abs(s.s11[i]), 1e-6));
      const std::string text = viz::readout(s.frequenciesHz[i], db, "dB", 1);
      dl->AddLine({xs[i], p0.y}, {xs[i], p1.y}, pal.text, 1.0f);
      dl->AddCircle(line[i], 5, pal.text, 0, 2.0f);
      const ImVec2 size = ImGui::CalcTextSize(text.c_str());
      const float tx = std::clamp(xs[i] - size.x / 2, p0.x, p1.x - size.x);
      dl->AddRectFilled({tx - 4, p0.y + 2}, {tx + size.x + 4, p0.y + size.y + 6}, alpha(pal.plotBg, 230));
      dl->AddText({tx, p0.y + 4}, pal.text, text.c_str());
      noteStatus(text, "plot readout"); // read out as it moves
    }
  }
  {
    std::vector<LegendItem> items = {
        {LegendItem::Line, pal.curve, "|S11| in dB (lower = more power accepted)"},
        {LegendItem::Swatch, alpha(pal.curve, 90), "band of interest"},
        {LegendItem::Dashed, pal.good, "-10 dB: a good match"},
        {LegendItem::Line, pal.geoBox, "channel centres (profile)"},
        {LegendItem::Dot, pal.text, "best match in the sweep"}};
    if (!pinnedS11_.s11.empty())
      items.push_back({LegendItem::Dashed, pal.dim, "pinned reference (an earlier run)"});
    // Keep the whole legend inside the plot and clear of the best-match label: the expanded box at the lower
    // right if it fits and does not cover the label, else the one-line chip there, else the chip at the lower
    // left. (The user can still collapse or expand it by clicking its header.)
    const float margin = px(10);
    auto hits = [&](ImVec2 at, ImVec2 size) {
      return at.x < bestLabel[2] && at.x + size.x > bestLabel[0] && at.y < bestLabel[3] &&
             at.y + size.y > bestLabel[1];
    };
    auto fits = [&](ImVec2 size) {
      return size.x <= p1.x - p0.x - 2 * margin && size.y <= p1.y - p0.y - 2 * margin;
    };
    bool open = legendOpen_[1], forcedShut = false;
    ImVec2 box = legendBox("Legend", items, open);
    ImVec2 at{std::max(p0.x + margin, p1.x - box.x - margin), std::max(p0.y + margin, p1.y - box.y - margin)};
    if (open && (!fits(box) || hits(at, box))) {
      open = false;
      forcedShut = true;
      box = legendBox("Legend", items, false);
      at = {std::max(p0.x + margin, p1.x - box.x - margin), std::max(p0.y + margin, p1.y - box.y - margin)};
    }
    if (hits(at, box))
      at.x = p0.x + margin; // the label is at the right: use the lower left
    drawLegend(dl, at, "Legend", items, "legendS11", open);
    if (!forcedShut) // a click on a chip that was only shut for lack of room changes nothing
      legendOpen_[1] = open;
  }
  ImGui::SetCursorScreenPos(o);
  ImGui::Dummy({w, h});
}

void Ui::drawSmithChart(float w, float h) {
  fdtd::SParam1 s;
  {
    std::lock_guard<std::mutex> lock(mu_);
    s = liveS11_;
  }
  ImDrawList* dl = ImGui::GetWindowDrawList();
  const ImVec2 o = ImGui::GetCursorScreenPos();
  dl->AddRectFilled(o, {o.x + w, o.y + h}, pal.plotBg);
  if (!prepared_ || s.s11.empty()) {
    ImGui::Dummy({w, h});
    return;
  }
  const double z0 = prepared_->plan.portImpedanceOhm;
  std::size_t best = 0;
  for (std::size_t i = 1; i < s.s11.size(); ++i)
    if (std::abs(s.s11[i]) < std::abs(s.s11[best]))
      best = i;
  const auto zb = fdtd::impedanceFromGamma(s.s11[best], z0);
  const double vb = fdtd::vswr(s.s11[best]);
  // The words beside the chart, one line each and spaced by the text's height (fixed 18 px steps overlapped
  // at 200 % text and the column ran off the right edge at 720 px, 2026-12-17 screenshots).
  struct Line {
    std::string text;
    ImU32 color;
  };
  const std::vector<Line> words = {
      {"Best match in the sweep", pal.text},
      {strf("%.3f GHz", s.frequenciesHz[best] * 1e-9), pal.text},
      {strf("Z = %.1f %s j%.1f Ω", zb.real(), zb.imag() < 0 ? "−" : "+", std::abs(zb.imag())), pal.text},
      {strf("VSWR %.2f   RL %.1f dB", vb, fdtd::returnLossDb(s.s11[best])), pal.text},
      {"", pal.dim},
      {strf("Chart normalized to %.0f Ω.", z0), pal.dim},
      {"Center = matched; right edge = open;", pal.dim},
      {"left edge = short; upper half = inductive.", pal.dim},
      {"orange dots: ends of the band", pal.warn}};
  const float lineH = ImGui::GetTextLineHeight(), pad = px(6);
  float colW = 0;
  for (const Line& l : words)
    colW = std::max(colW, ImGui::CalcTextSize(l.text.c_str()).x);
  const float colH = lineH * static_cast<float>(words.size());
  // The words go at the right or under the chart, whichever leaves the bigger chart (beside it always took
  // the right, which shrank the chart in a tall narrow pane, 2026-12-17 screenshot at 460 x 1000).
  const float besideR = 0.5f * std::min(w - colW - 3 * pad, h - 2 * pad);
  const float belowR = 0.5f * std::min(w - 2 * pad, h - colH - 3 * pad);
  const bool beside = besideR >= belowR;
  const float radius = std::max(px(30), beside ? besideR : belowR);
  const ImVec2 c = beside
                       ? ImVec2{o.x + pad + radius + 0.5f * std::max(0.0f, w - colW - 3 * pad - 2 * radius),
                                o.y + 0.5f * h}
                       : ImVec2{o.x + 0.5f * w, o.y + pad + radius};
  const ImVec2 col =
      beside ? ImVec2{c.x + radius + 2 * pad, o.y + pad} : ImVec2{o.x + pad, c.y + radius + pad};
  auto P = [&](std::complex<double> g) {
    return ImVec2(c.x + static_cast<float>(g.real()) * radius, c.y - static_cast<float>(g.imag()) * radius);
  };
  dl->AddCircle(c, radius, pal.dim, 96, 1.5f);
  dl->AddLine({c.x - radius, c.y}, {c.x + radius, c.y}, pal.gridLine);
  // constant-resistance circles and constant-reactance arcs, normalized to the port impedance
  for (const double r : {0.2, 0.5, 1.0, 2.0, 5.0}) {
    dl->AddCircle(P({r / (1 + r), 0}), static_cast<float>(1 / (1 + r)) * radius, pal.gridLine, 64);
    dl->AddText({P({(r - 1) / (r + 1), 0}).x - 4, c.y + 2}, pal.dim, strf("%g", r).c_str());
  }
  for (const double x : {0.2, 0.5, 1.0, 2.0, 5.0})
    for (const double sign : {1.0, -1.0}) {
      std::vector<ImVec2> arc;
      for (int i = 0; i <= 120; ++i) {
        const double t = i / 120.0, r = 400.0 * t * t * t; // dense near r = 0, reaching out to the open point
        const std::complex<double> z(r, sign * x);
        arc.push_back(P((z - 1.0) / (z + 1.0)));
      }
      dl->AddPolyline(arc.data(), static_cast<int>(arc.size()), pal.gridLine, 0, 1.0f);
    }
  std::vector<ImVec2> trace;
  trace.reserve(s.s11.size());
  for (const auto& g : s.s11)
    trace.push_back(P(std::abs(g) > 1 ? g / std::abs(g) : g));
  dl->AddPolyline(trace.data(), static_cast<int>(trace.size()), pal.curve, 0, 2.5f);
  // markers: the band of interest's ends, and the best match
  const auto& plan = prepared_->plan;
  auto nearest = [&](double f) {
    std::size_t k = 0;
    for (std::size_t i = 1; i < s.frequenciesHz.size(); ++i)
      if (std::abs(s.frequenciesHz[i] - f) < std::abs(s.frequenciesHz[k] - f))
        k = i;
    return k;
  };
  float lastLabelY = -1e9f; // the second band end's name goes a line lower when the two points are close
  ImVec2 lastLabel{-1e9f, -1e9f};
  for (const double f : {plan.bandHz[0], plan.bandHz[1]}) {
    const auto k = nearest(f);
    dl->AddCircleFilled(trace[k], 4, pal.warn);
    ImVec2 at{trace[k].x + pad, trace[k].y - lineH - 2};
    if (std::abs(at.x - lastLabel.x) < ImGui::CalcTextSize("0.000 GHz").x &&
        std::abs(at.y - lastLabelY) < lineH)
      at.y = lastLabelY + lineH;
    dl->AddText(at, pal.warn, strf("%.3f GHz", f * 1e-9).c_str());
    lastLabel = at;
    lastLabelY = at.y;
  }
  dl->AddCircleFilled(trace[best], 5, pal.text);
  for (std::size_t i = 0; i < words.size(); ++i)
    dl->AddText({col.x, col.y + lineH * static_cast<float>(i)}, words[i].color, words[i].text.c_str());
  if (gTree) {
    const std::string summary =
        strf("Best match at %.3f GHz: impedance %.1f %s j%.1f Ω, VSWR %.2f, return loss %.1f dB",
             s.frequenciesHz[best] * 1e-9, zb.real(), zb.imag() < 0 ? "minus" : "plus", std::abs(zb.imag()),
             vb, fdtd::returnLossDb(s.s11[best]));
    gTree->add({.id = controlId(ImGui::GetID("##smith")), // the chart below: focus moves to it
                .role = viz::access::Role::Image,
                .name = "Smith chart of S11 across the sweep. " + summary + ". The chart is normalized to " +
                        strf("%.0f", z0) + " Ω; the center is a perfect match.",
                .help =
                    "With the keyboard focus here, the arrow keys move a cursor through the frequencies "
                    "and its impedance is read out; Page Up and Page Down jump a tenth, Home and End go to "
                    "the ends.",
                .x = c.x - radius,
                .y = c.y - radius,
                .w = 2 * radius,
                .h = 2 * radius,
                .focusable = true});
  }
  { // the readout cursor: the point nearest the mouse, or the keyboard stepping through the frequencies
    ImGui::SetCursorScreenPos({c.x - radius, c.y - radius});
    // a11y: recorded above as the chart's image node; this takes the mouse and the keyboard
    ImGui::InvisibleButton("##smith", {std::max(1.0f, 2 * radius), std::max(1.0f, 2 * radius)});
    serveRequest(controlId(ImGui::GetItemID()));
    const ImVec2 mouse = ImGui::GetIO().MousePos;
    const int at = plotCursorOver(s11Cursor_, best, 0, static_cast<int>(trace.size()) - 1, [&](int i) {
      const ImVec2 q = trace[static_cast<std::size_t>(i)];
      return std::hypot(q.x - mouse.x, q.y - mouse.y);
    });
    if (at >= 0) {
      const auto i = static_cast<std::size_t>(at);
      const auto z = fdtd::impedanceFromGamma(s.s11[i], z0);
      const double v = fdtd::vswr(s.s11[i]);
      dl->AddCircle(trace[i], 7, pal.text, 0, 2.0f);
      const std::string shown = viz::impedanceReadout(s.frequenciesHz[i], z.real(), z.imag(), v, false);
      const ImVec2 size = ImGui::CalcTextSize(shown.c_str());
      const float tx = std::clamp(c.x - radius, o.x + pad, std::max(o.x + pad, o.x + w - size.x - pad));
      const float ty = std::max(o.y + 2, c.y - radius);
      dl->AddRectFilled({tx - 4, ty}, {tx + size.x + 4, ty + size.y + 4}, alpha(pal.plotBg, 230));
      dl->AddText({tx, ty + 2}, pal.text, shown.c_str());
      noteStatus(viz::impedanceReadout(s.frequenciesHz[i], z.real(), z.imag(), v, true), "plot readout");
    }
  }
  ImGui::SetCursorScreenPos(o);
  ImGui::Dummy({w, h});
}

void Ui::drawImpedancePlot(float w, float h) {
  fdtd::SParam1 s;
  {
    std::lock_guard<std::mutex> lock(mu_);
    s = liveS11_;
  }
  ImDrawList* dl = ImGui::GetWindowDrawList();
  const ImVec2 o = ImGui::GetCursorScreenPos();
  dl->AddRectFilled(o, {o.x + w, o.y + h}, pal.plotBg);
  const double z0 = prepared_ ? prepared_->plan.portImpedanceOhm : 50.0;
  const auto& plan = prepared_->plan;
  const double f0 = plan.sweepHz[0], f1 = plan.sweepHz[1];
  // Margins from the text they hold, so they grow with the text size (as in drawS11Plot): a title line above
  // each panel, the numbers at the left, the frequency numbers and title below.
  const float line = ImGui::GetTextLineHeight(), pad = px(6);
  const float L = ImGui::CalcTextSize("-250").x + 2 * pad, R = px(20), titleH = line + 2 * pad;
  const float plotH = std::max(px(40), (h - 2 * titleH - (2 * line + 3 * pad)) / 2);
  struct Panel {
    ImVec2 p0, p1;
  };
  const Panel top{{o.x + L, o.y + titleH}, {o.x + w - R, o.y + titleH + plotH}};
  const Panel bottom{{o.x + L, top.p1.y + titleH}, {o.x + w - R, top.p1.y + titleH + plotH}};
  auto X = [&](const Panel& p, double f) {
    return p.p0.x + static_cast<float>((f - f0) / (f1 - f0)) * (p.p1.x - p.p0.x);
  };
  // top: resistance and reactance (ohm), clipped to +/- 5 z0 so one resonance does not flatten the rest
  const double lim = 5 * z0;
  auto Yz = [&](double ohm) {
    return top.p1.y -
           static_cast<float>((std::clamp(ohm, -lim, lim) + lim) / (2 * lim)) * (top.p1.y - top.p0.y);
  };
  dl->AddRectFilled({X(top, plan.bandHz[0]), top.p0.y}, {X(top, plan.bandHz[1]), top.p1.y},
                    alpha(pal.curve, 40));
  axisNumbers(
      dl, top.p0.x - pad, {lim, z0, 0.0, -z0, -lim}, Yz, [](double v) { return strf("%.0f", v); }, top.p0.x,
      top.p1.x, [](double v) { return v == 0; });
  dl->PushClipRect(top.p0, top.p1, true); // a saved run's sweep can be wider than the axis
  std::vector<ImVec2> rl, xl;
  for (std::size_t i = 0; i < s.s11.size(); ++i) {
    const auto z = fdtd::impedanceFromGamma(s.s11[i], z0);
    rl.push_back({X(top, s.frequenciesHz[i]), Yz(z.real())});
    xl.push_back({X(top, s.frequenciesHz[i]), Yz(z.imag())});
  }
  dl->AddPolyline(rl.data(), static_cast<int>(rl.size()), pal.curve, 0, 2.5f);
  if (noColourOnly_) // Differentiate without color: X dashed, R solid, as the titles say
    for (std::size_t i = 0; i + 1 < xl.size(); i += 2)
      dl->AddLine(xl[i], xl[i + 1], pal.warn, 2.5f);
  else
    dl->AddPolyline(xl.data(), static_cast<int>(xl.size()), pal.warn, 0, 2.5f);
  dl->PopClipRect();
  { // the two titles side by side if they fit, else X goes in the gap under the top panel
    const char* rTitle = "R (resistance, Ω)";
    const char* xTitle = noColourOnly_ ? "X (reactance, Ω, dashed; above 0 is inductive)"
                                       : "X (reactance, Ω; above 0 is inductive)";
    const float rw = ImGui::CalcTextSize(rTitle).x;
    dl->AddText({top.p0.x, o.y + pad}, pal.curve, rTitle);
    if (top.p0.x + rw + 2 * pad + ImGui::CalcTextSize(xTitle).x <= o.x + w)
      dl->AddText({top.p0.x + rw + 2 * pad, o.y + pad}, pal.warn, xTitle);
    else
      dl->AddText({o.x + pad, top.p1.y + pad}, pal.warn, xTitle); // in the gap under the top panel
  }
  // bottom: VSWR up to 10, with the 2:1 line
  const double vmax = 10;
  auto Yv = [&](double v) {
    return bottom.p1.y -
           static_cast<float>((std::clamp(v, 1.0, vmax) - 1) / (vmax - 1)) * (bottom.p1.y - bottom.p0.y);
  };
  dl->AddRectFilled({X(bottom, plan.bandHz[0]), bottom.p0.y}, {X(bottom, plan.bandHz[1]), bottom.p1.y},
                    alpha(pal.curve, 40));
  axisNumbers(
      dl, bottom.p0.x - pad, {10.0, 5.0, 3.0, 2.0, 1.0}, Yv, [](double v) { return strf("%g", v); },
      bottom.p0.x, bottom.p1.x, [](double) { return false; });
  for (float x = bottom.p0.x; x < bottom.p1.x; x += 12)
    dl->AddLine({x, Yv(2)}, {std::min(x + 6, bottom.p1.x), Yv(2)}, pal.good, 1.5f);
  std::vector<ImVec2> vl;
  for (std::size_t i = 0; i < s.s11.size(); ++i)
    vl.push_back({X(bottom, s.frequenciesHz[i]), Yv(fdtd::vswr(s.s11[i]))});
  dl->PushClipRect(bottom.p0, bottom.p1, true);
  dl->AddPolyline(vl.data(), static_cast<int>(vl.size()), pal.curve, 0, 2.5f);
  dl->PopClipRect();
  dl->AddText({bottom.p0.x, bottom.p0.y - line - pad}, pal.curve,
              "VSWR (1 = perfect; dashed: 2, a common limit)");
  {
    std::vector<float> centres, widths;
    std::vector<std::string> texts;
    for (int i = 0; i <= 4; ++i) {
      const double f = f0 + (f1 - f0) * i / 4.0;
      texts.push_back(ghz(f));
      widths.push_back(ImGui::CalcTextSize(texts.back().c_str()).x);
      centres.push_back(std::clamp(X(bottom, f), o.x + widths.back() / 2, o.x + w - widths.back() / 2));
    }
    const auto keep = viz::labelsThatFit(centres, widths, pad);
    for (std::size_t i = 0; i < texts.size(); ++i)
      if (keep[i])
        dl->AddText({centres[i] - widths[i] / 2, bottom.p1.y + pad}, pal.dim, texts[i].c_str());
    const char* title = "frequency (GHz)";
    dl->AddText(
        {(bottom.p0.x + bottom.p1.x - ImGui::CalcTextSize(title).x) / 2, bottom.p1.y + line + 2 * pad},
        pal.dim, title);
  }
  std::size_t best = 0;
  for (std::size_t i = 1; i < s.s11.size(); ++i)
    if (std::abs(s.s11[i]) < std::abs(s.s11[best]))
      best = i;
  const auto zb = fdtd::impedanceFromGamma(s.s11[best], z0);
  if (gTree)
    gTree->add(
        {.id = controlId(ImGui::GetID("##impedance")), // the plots below: focus moves to them
         .role = viz::access::Role::Image,
         .name =
             strf("Plots of the input resistance and reactance, and of the VSWR, against frequency, %.3f to "
                  "%.3f GHz. At the best match, %.3f GHz: %.1f %s j%.1f Ω, VSWR %.2f.",
                  s.frequenciesHz.front() * 1e-9, s.frequenciesHz.back() * 1e-9, s.frequenciesHz[best] * 1e-9,
                  zb.real(), zb.imag() < 0 ? "minus" : "plus", std::abs(zb.imag()), fdtd::vswr(s.s11[best])),
         .help =
             "With the keyboard focus here, the arrow keys move a cursor along both plots and the impedance "
             "and VSWR are read out; Page Up and Page Down jump a tenth, Home and End go to the ends.",
         .x = top.p0.x,
         .y = top.p0.y,
         .w = top.p1.x - top.p0.x,
         .h = bottom.p1.y - top.p0.y,
         .focusable = true});
  { // the readout cursor over both panels: one frequency, its line through both
    std::vector<float> xs;
    xs.reserve(rl.size());
    for (const ImVec2& q : rl)
      xs.push_back(q.x);
    ImGui::SetCursorScreenPos(top.p0);
    // a11y: recorded above as the plots' image node; this takes the mouse and the keyboard
    ImGui::InvisibleButton("##impedance",
                           {std::max(1.0f, top.p1.x - top.p0.x), std::max(1.0f, bottom.p1.y - top.p0.y)});
    serveRequest(controlId(ImGui::GetItemID()));
    const int at = plotCursor(xs, s11Cursor_, best, top.p0.x, top.p1.x);
    if (at >= 0) {
      const auto i = static_cast<std::size_t>(at);
      const auto z = fdtd::impedanceFromGamma(s.s11[i], z0);
      const double v = fdtd::vswr(s.s11[i]);
      for (const Panel& p : {top, bottom})
        dl->AddLine({xs[i], p.p0.y}, {xs[i], p.p1.y}, pal.text, 1.0f);
      for (const ImVec2& q : {rl[i], xl[i], vl[i]})
        if (q.y >= top.p0.y && q.y <= bottom.p1.y)
          dl->AddCircle(q, 5, pal.text, 0, 2.0f);
      const std::string shown = viz::impedanceReadout(s.frequenciesHz[i], z.real(), z.imag(), v, false);
      const ImVec2 size = ImGui::CalcTextSize(shown.c_str());
      const float tx = std::clamp(xs[i] - size.x / 2, top.p0.x, std::max(top.p0.x, top.p1.x - size.x));
      dl->AddRectFilled({tx - 4, top.p0.y + 2}, {tx + size.x + 4, top.p0.y + size.y + 6},
                        alpha(pal.plotBg, 230));
      dl->AddText({tx, top.p0.y + 4}, pal.text, shown.c_str());
      noteStatus(viz::impedanceReadout(s.frequenciesHz[i], z.real(), z.imag(), v, true), "plot readout");
    }
  }
  ImGui::SetCursorScreenPos(o);
  ImGui::Dummy({w, h});
}

// Gain pattern cuts and the numbers an antenna datasheet gives. The pattern comes from the Huygens box around
// the board; "realised gain" includes the radiation efficiency and the mismatch at the port, "directivity"
// is the shape alone.
void Ui::drawFarFieldTab(float w, float h) {
  std::vector<FarResult> results;
  std::string warning;
  {
    std::lock_guard<std::mutex> lock(mu_);
    results = rec_.farResults;
    warning = rec_.farWarning;
  }
  if (results.empty()) {
    ImGui::TextColored(ImColor(pal.dim), "%s",
                       !rec_.ntffNote.empty() ? rec_.ntffNote.c_str()
                       : screen_ == Screen::Running
                           ? "The far-field pattern is computed when the run has finished."
                           : "The far-field pattern appears here after a run.");
    return;
  }
  if (!warning.empty()) // above the numbers it warns about, and read out like them
    wrapped(warning);
  farFreq_ = std::clamp(farFreq_, 0, static_cast<int>(results.size()) - 1);
  int k = farFreq_;
  ImGui::SetNextItemWidth(fitW(px(220)));
  if (sliderInt("Frequency", "##farf", &k, 0, static_cast<int>(results.size()) - 1, "frequency %d"))
    farFreq_ = k;
  const FarResult& r = results[static_cast<std::size_t>(farFreq_)];
  flowSameLine(px(80));
  coloured(ImGui::GetStyleColorVec4(ImGuiCol_Text), strf("%.4g GHz", r.frequencyHz * 1e-9));
  flowSameLine(checkboxWidth("realised gain (off: directivity)"));
  checkbox("realised gain (off: directivity)", &farRealised_);
  const auto& f = r.field;
  const auto& a = r.figures;
  const double scaleLin = farRealised_ ? a.realisedGain : a.directivity; // pattern: scale * U / U_peak
  auto dbi = [&](std::size_t it, std::size_t ip) {
    return 10 * std::log10(std::max(scaleLin * f.u[it * f.nPhi + ip] / std::max(f.peak, 1e-300), 1e-6));
  };
  const double top = std::ceil(10 * std::log10(std::max(scaleLin, 1e-6)) / 5) * 5, range = 30;
  ImDrawList* dl = ImGui::GetWindowDrawList();
  const ImVec2 o = ImGui::GetCursorScreenPos();
  dl->AddRectFilled(o, {o.x + w, o.y + h - ImGui::GetFrameHeightWithSpacing()}, pal.plotBg);
  // the two summary lines wrap under the plots, so the plots leave the room those lines need
  const std::string farLine1 =
      strf("Peak %s %.2f dBi at theta %.0f°, phi %.0f°   |   directivity %.2f dBi   |   radiation "
           "efficiency %.0f %%   |   S11 %.1f dB",
           farRealised_ ? "realised gain" : "directivity", 10 * std::log10(std::max(scaleLin, 1e-6)),
           a.peakThetaDeg, a.peakPhiDeg, 10 * std::log10(std::max(a.directivity, 1e-6)), 100 * a.efficiency,
           r.s11Db);
  const std::string farLine2 =
      strf("Gain %.2f dBi (referenced to the accepted power); realised gain %.2f dBi includes the "
           "mismatch. Pattern rings every 10 dB below the top (%.0f dBi). Only losses inside the "
           "model count towards efficiency (not copper roughness, connectors, or a missing "
           "enclosure).",
           10 * std::log10(std::max(a.gain, 1e-6)), 10 * std::log10(std::max(a.realisedGain, 1e-6)), top);
  const float textWrap = std::max(px(100), w - 40);
  const float textH = ImGui::CalcTextSize(farLine1.c_str(), nullptr, false, textWrap).y +
                      ImGui::CalcTextSize(farLine2.c_str(), nullptr, false, textWrap).y + px(8);
  const float colW = std::min((w - 40) / 3, h - ImGui::GetFrameHeightWithSpacing() - 32 - textH);
  const float radius = std::max(40.0f, 0.5f * colW - 20);
  struct Cut {
    const char* title;
    std::function<double(double)> at; // angle in radians (0 = up/right) -> dBi
  };
  auto thetaIndex = [&](double th) {
    return std::min(f.nTheta - 1, static_cast<std::size_t>(std::max(0.0, th) / std::numbers::pi *
                                                           static_cast<double>(f.nTheta)));
  };
  auto phiIndex = [&](double ph) {
    ph = std::fmod(std::fmod(ph, 2 * std::numbers::pi) + 2 * std::numbers::pi, 2 * std::numbers::pi);
    return std::min(f.nPhi - 1,
                    static_cast<std::size_t>(ph / (2 * std::numbers::pi) * static_cast<double>(f.nPhi)));
  };
  // vertical cuts: angle from +z, positive to the right (phi = 0 or 90), negative to the left (phi + 180)
  auto vertical = [&](double phi) {
    return [&, phi](double ang) {
      const bool right = ang >= 0;
      const double th = std::abs(ang);
      return dbi(thetaIndex(th), phiIndex(right ? phi : phi + std::numbers::pi));
    };
  };
  const Cut cuts[3] = {{"x-z plane (phi = 0)", vertical(0)},
                       {"y-z plane (phi = 90°)", vertical(std::numbers::pi / 2)},
                       {"x-y plane (theta = 90°), from +x",
                        [&](double ang) { return dbi(thetaIndex(std::numbers::pi / 2), phiIndex(ang)); }}};
  for (int c = 0; c < 3; ++c) {
    const ImVec2 centre{o.x + 20 + colW * (static_cast<float>(c) + 0.5f), o.y + 40 + radius};
    dl->AddText(ImGui::GetFont(), ImGui::GetFontSize(), {centre.x - colW * 0.5f + 4, o.y + 4}, pal.text,
                cuts[c].title, nullptr, colW - 8);
    for (double ring = 0; ring <= range; ring += 10) {
      const float rr = static_cast<float>((range - ring) / range) * radius;
      dl->AddCircle(centre, std::max(rr, 1.0f), pal.gridLine, 64);
      dl->AddText({centre.x + 3, centre.y - rr - 12}, pal.dim, strf("%.0f", top - ring).c_str());
    }
    for (int d = 0; d < 4; ++d) {
      const double ang = d * std::numbers::pi / 4;
      dl->AddLine({centre.x - radius * static_cast<float>(std::sin(ang)),
                   centre.y - radius * static_cast<float>(std::cos(ang))},
                  {centre.x + radius * static_cast<float>(std::sin(ang)),
                   centre.y + radius * static_cast<float>(std::cos(ang))},
                  pal.gridLine);
    }
    std::vector<ImVec2> pts;
    for (int i = 0; i <= 180; ++i) {
      const double ang = -std::numbers::pi + 2 * std::numbers::pi * i / 180.0; // -pi .. pi
      const double v =
          std::clamp((cuts[c].at(c == 2 ? ang + std::numbers::pi : ang) - (top - range)) / range, 0.0, 1.0);
      const float rr = static_cast<float>(v) * radius;
      // vertical cuts: 0 is up (+z); the x-y cut: 0 is to the right (+x), counter-clockwise
      const float x = c == 2 ? centre.x + rr * static_cast<float>(std::cos(ang + std::numbers::pi))
                             : centre.x + rr * static_cast<float>(std::sin(ang));
      const float y = c == 2 ? centre.y - rr * static_cast<float>(std::sin(ang + std::numbers::pi))
                             : centre.y - rr * static_cast<float>(std::cos(ang));
      pts.push_back({x, y});
    }
    dl->AddPolyline(pts.data(), static_cast<int>(pts.size()), pal.curve, ImDrawFlags_Closed, 2.5f);
    dl->AddText({centre.x - 8, centre.y - radius - 14}, pal.dim, c == 2 ? "+y" : "+z");
  }
  const float ty = o.y + 40 + 2 * radius + 24;
  const ImVec2 t1{o.x + 20, ty};
  dl->AddText(ImGui::GetFont(), ImGui::GetFontSize(), t1, pal.text, farLine1.c_str(), nullptr, textWrap);
  const float h1 = ImGui::CalcTextSize(farLine1.c_str(), nullptr, false, textWrap).y;
  dl->AddText(ImGui::GetFont(), ImGui::GetFontSize(), {t1.x, t1.y + h1 + px(4)}, pal.dim, farLine2.c_str(),
              nullptr, textWrap);
  noteText(
      strf("Far-field gain pattern at %.4g GHz in three cuts. Peak %s %.2f dBi at theta %.0f degrees, phi "
           "%.0f degrees. Directivity %.2f dBi. Radiation efficiency %.0f percent. S11 %.1f dB.",
           r.frequencyHz * 1e-9, farRealised_ ? "realised gain" : "directivity",
           10 * std::log10(std::max(scaleLin, 1e-6)), a.peakThetaDeg, a.peakPhiDeg,
           10 * std::log10(std::max(a.directivity, 1e-6)), 100 * a.efficiency, r.s11Db),
      viz::access::Role::Image);
  ImGui::Dummy({w, h - ImGui::GetFrameHeightWithSpacing()});
}

// Sweeps: one run per value of one setting (or "geom.NET.x" for a geometry stretch), each in its own results
// folder; the S11 curves are drawn over each other as the points finish.
void Ui::startSweep() {
  if (sweepRunning_ || screen_ == Screen::Running || !passGate(&Ui::startSweep))
    return;
  app::SweepSpec spec;
  try {
    spec.key = sweepKey_;
    spec.values = app::parseSweepValues(sweepValues_);
    if (spec.key.rfind("geom.", 0) != 0)
      env_.settings.def(spec.key); // throws for an unknown key
  } catch (const std::exception& e) {
    sweepStatus_ = e.what();
    return;
  }
  if (sweepWorker_.joinable())
    sweepWorker_.join();
  {
    std::lock_guard<std::mutex> lock(mu_);
    sweepPoints_.clear();
  }
  sweepLabelKey_ = spec.key;
  stop_ = false; // of a run stopped before
  sweepStatus_ = "Running...";
  sweepRunning_ = true;
  backend_ = env_.chooseBackend(env_.settings.text("backend"));
  applyThreads();
  planCpuSplit();
  const auto stamp = app::timestamp();
  const std::vector<std::string> notes = gateNotes();
  const std::string shownText = shownText_;
  sweepWorker_ = std::thread([this, spec, stamp, notes, shownText] {
    // follows the split the drawing moves (planCpuSplit, adaptDrawShare); 0 = the whole budget
    const core::ScopedThreadLimit limit(drawReserve_);
    cpuSolveRunning_ = sharingRun_.load();
    const ClearOnExit running{cpuSolveRunning_};
    try {
      const board::Snapshot snap = snapshot_;
      const board::Selection selection = env_.selection;
      const app::Settings base = env_.settings;
      app::SweepEnv senv{snap,      shownText,        env_.catalog, env_.paths,
                         selection, backend_.factory, backend_.name};
      senv.gpu = backend_.gpu;
      senv.deviceBytes = backend_.deviceBytes;
      senv.unifiedMemory = backend_.unified;
      senv.hostRam = env_.hostRam;
      senv.notes = notes;
      senv.stamp = stamp;
      senv.shouldStop = [&] { return stop_.load(); };
      senv.progress = [&](std::size_t i, std::size_t n, const app::SweepPoint* done) {
        std::lock_guard<std::mutex> lock(mu_);
        if (!done)
          sweepStatus_ =
              strf("Point %zu of %zu: %s = %s ...", i + 1, n, spec.key.c_str(), spec.values[i].c_str());
        else
          sweepPoints_.push_back(*done);
      };
      app::runSweep(senv, base, spec);
      std::lock_guard<std::mutex> lock(mu_);
      sweepStatus_ = strf("Sweep done: %zu points in %s", spec.values.size(),
                          (env_.paths.resultsRoot / ("sweep-" + stamp)).string().c_str());
    } catch (const std::exception& e) {
      std::lock_guard<std::mutex> lock(mu_);
      sweepStatus_ = std::string("Sweep failed: ") + e.what();
    }
    sweepRunning_ = false;
  });
}

void Ui::drawSweepPanel() {
  if (!sectionHeader("Sweep a setting (optional)"))
    return;
  wrapped("Run the board once for each value of one setting and compare the S11 curves (the S11 tab gets a "
          "Sweep overlay view). Use a setting name from the Settings list (for example mesh_preset, "
          "fine_cell_mm, cells_per_wavelength, diel1_epsilon_r), or geom.NET.x or geom.NET.y to stretch a "
          "net's copper by that many millimetres (the board file is never changed). Values: a list "
          "(coarse,medium) or a range (start:stop:count). Each point keeps its own results folder.");
  char key[64], values[96];
  std::snprintf(key, sizeof key, "%s", sweepKey_.c_str());
  std::snprintf(values, sizeof values, "%s", sweepValues_.c_str());
  ImGui::SetNextItemWidth(fitW(px(220)));
  if (ImGui::InputTextWithHint("##swkey", "setting (mesh_preset)", key, sizeof key))
    sweepKey_ = key;
  note(viz::access::Role::TextInput, "Setting to sweep", sweepKey_, "A setting name, or geom.NET.x");
  flowSameLine(px(110));
  ImGui::SetNextItemWidth(fitW(px(260)));
  if (ImGui::InputTextWithHint("##swvals", "values (a,b,c or start:stop:count)", values, sizeof values))
    sweepValues_ = values;
  note(viz::access::Role::TextInput, "Values to sweep", sweepValues_,
       "A list a,b,c or a range start:stop:count");
  ImGui::SameLine();
  const bool busy = sweepRunning_ || screen_ == Screen::Running || gateWaiting();
  if (busy)
    ImGui::BeginDisabled();
  if (button("Run sweep"))
    startSweep();
  if (busy)
    ImGui::EndDisabled();
  std::string status;
  {
    std::lock_guard<std::mutex> lock(mu_);
    status = sweepStatus_;
  }
  if (!status.empty())
    ImGui::TextColored(ImColor(pal.dim), "%s", status.c_str());
}

void Ui::drawSweepOverlay(float w, float h) {
  std::vector<app::SweepPoint> pts;
  {
    std::lock_guard<std::mutex> lock(mu_);
    pts = sweepPoints_;
  }
  ImDrawList* dl = ImGui::GetWindowDrawList();
  const ImVec2 o = ImGui::GetCursorScreenPos();
  const float L = 60, B = 40, T = 10, R = 260;
  const ImVec2 p0{o.x + L, o.y + T}, p1{o.x + w - R, o.y + h - B};
  dl->AddRectFilled(o, {o.x + w, o.y + h}, pal.plotBg);
  const auto& plan = prepared_ ? prepared_->plan : app::RunPlan{};
  double f0 = 1e30, f1 = 0;
  for (const auto& p : pts)
    for (double f : p.s.frequenciesHz) {
      f0 = std::min(f0, f);
      f1 = std::max(f1, f);
    }
  if (!(f1 > f0)) {
    dl->AddText({o.x + 14, o.y + 14}, pal.dim, "No sweep point has finished yet.");
    ImGui::Dummy({w, h});
    return;
  }
  double lo = -30;
  for (const auto& p : pts)
    for (const auto& c : p.s.s11)
      lo = std::min(lo, 20 * std::log10(std::max(std::abs(c), 1e-6)) - 2);
  lo = std::floor(lo / 10) * 10;
  auto X = [&](double f) { return p0.x + static_cast<float>((f - f0) / (f1 - f0)) * (p1.x - p0.x); };
  auto Y = [&](double db) { return p0.y + static_cast<float>((0 - db) / (0 - lo)) * (p1.y - p0.y); };
  if (plan.bandHz[1] > plan.bandHz[0])
    dl->AddRectFilled({X(plan.bandHz[0]), p0.y}, {X(plan.bandHz[1]), p1.y}, alpha(pal.curve, 30));
  for (double db = 0; db >= lo; db -= 10) {
    dl->AddLine({p0.x, Y(db)}, {p1.x, Y(db)}, pal.gridLine);
    dl->AddText({o.x + 24, Y(db) - 7}, pal.dim, strf("%.0f", db).c_str());
  }
  for (int i = 0; i <= 4; ++i) {
    const double f = f0 + (f1 - f0) * i / 4.0;
    dl->AddText({X(f) - 14, p1.y + 6}, pal.dim, ghz(f).c_str());
  }
  dl->AddText({o.x + (w - R) / 2 - 60, p1.y + 22}, pal.dim, "frequency (GHz)    |S11| (dB)");
  // Okabe-Ito colours (colour-blind safe) and a dash pattern per curve, so the legend does not rely on colour
  static const ImU32 colours[8] = {IM_COL32(0, 114, 178, 255),  IM_COL32(213, 94, 0, 255),
                                   IM_COL32(0, 158, 115, 255),  IM_COL32(204, 121, 167, 255),
                                   IM_COL32(230, 159, 0, 255),  IM_COL32(86, 180, 233, 255),
                                   IM_COL32(240, 228, 66, 255), IM_COL32(200, 200, 200, 255)};
  float legendY = o.y + T + 4;
  dl->AddText({p1.x + 14, legendY}, pal.text, sweepLabelKey_.c_str());
  legendY += 20;
  std::string spoken;
  for (std::size_t n = 0; n < pts.size(); ++n) {
    const auto& p = pts[n];
    const ImU32 col = colours[n % 8];
    if (!p.error.empty()) {
      dl->AddText({p1.x + 14, legendY}, pal.bad, strf("%s: failed", p.value.c_str()).c_str());
      legendY += 18;
      spoken += strf("%s failed. ", p.value.c_str());
      continue;
    }
    std::vector<ImVec2> line;
    for (std::size_t i = 0; i < p.s.s11.size(); ++i)
      line.push_back(
          {X(p.s.frequenciesHz[i]), Y(std::max(20 * std::log10(std::max(std::abs(p.s.s11[i]), 1e-6)), lo))});
    // dashed for every other curve
    if (n % 2 == 0) {
      dl->AddPolyline(line.data(), static_cast<int>(line.size()), col, 0, 2.5f);
    } else {
      for (std::size_t i = 0; i + 1 < line.size(); i += 2)
        dl->AddLine(line[i], line[i + 1], col, 2.5f);
    }
    dl->AddLine({p1.x + 14, legendY + 7}, {p1.x + 40, legendY + 7}, col, 2.5f);
    dl->AddText({p1.x + 46, legendY}, pal.text,
                strf("%s: %.1f dB at %.3f GHz%s", p.value.c_str(), p.bestDb, p.bestHz * 1e-9,
                     p.warning.empty() ? "" : ", not complete")
                    .c_str());
    spoken += strf("%s = %s: best match %.1f dB at %.3f GHz. ", sweepLabelKey_.c_str(), p.value.c_str(),
                   p.bestDb, p.bestHz * 1e-9);
    if (!p.warning.empty())
      spoken += p.warning + " ";
    legendY += 18;
  }
  noteText("Overlay of |S11| in dB for each swept value of " + sweepLabelKey_ + ". " + spoken,
           viz::access::Role::Image);
  ImGui::Dummy({w, h});
}

// Probes: points where E is recorded over the run as a spectrum (|E| against frequency).
void Ui::drawProbePanel() {
  if (!sectionHeader("Field probes (optional)"))
    return;
  wrapped(
      "Points where the electric field is recorded during the run, as a spectrum: x,y,z in millimetres in "
      "the board's coordinates, z above the bottom copper plane; separate probes with a semicolon (at "
      "most 16). The spectra appear in a Probes tab and are saved as probes.csv in the results folder.");
  char buf[200];
  std::snprintf(buf, sizeof buf, "%s", probeText_.c_str());
  ImGui::SetNextItemWidth(fitW(px(420)));
  if (ImGui::InputTextWithHint("##probes", "x,y,z; x,y,z  (mm)", buf, sizeof buf)) {
    probeText_ = buf;
    dirty_ = true;
    lastEdit_ = now_;
  }
  note(viz::access::Role::TextInput, "Probe points", probeText_,
       "x,y,z in millimetres, separated by semicolons");
  if (!probeStatus_.empty())
    ImGui::TextColored(ImColor(pal.bad), "%s", probeStatus_.c_str());
}

// Static checks of the antenna's surroundings against its published rules (docs/PLAN.md, "Reference-guided
// antenna tuning", Tier 1). No solve: it answers from the board as drawn.
void Ui::drawAntennaTab(float, float) {
  if (!antennaRulesLoaded_) {
    antennaRulesLoaded_ = true;
    auto slurp = [](const fs::path& f) { // size-capped (app::readTextFile); a missing file reads as empty
      return fs::exists(f) ? app::readTextFile(f) : std::string();
    };
    try {
      antennaRules_ =
          board::parseAntennaRules(slurp(core::resourceDir("data", FDTD_DATA_DIR) + "/antenna_rules.json"));
    } catch (const std::exception& e) {
      antennaRulesError_ = e.what();
    }
    if (fs::exists(env_.paths.antennaRulesFile)) { // the project's own rules win over the shipped ones
      try {
        antennaRules_ = board::mergeRules(antennaRules_,
                                          board::parseAntennaRules(slurp(env_.paths.antennaRulesFile), true));
      } catch (const std::exception& e) {
        antennaRulesError_ += (antennaRulesError_.empty() ? "" : " ") + std::string(e.what()) + " (" +
                              env_.paths.antennaRulesFile.string() + " was not used)";
      }
    }
  }
  loadSelectionOnce(); // brings back the antenna part chosen last time
  wrapped("Checks of the antenna's surroundings against its published integration rules. They read the board "
          "as drawn and need no run. They say where the board departs from the vendor's layout, not how the "
          "antenna will perform.");
  if (!antennaRulesError_.empty())
    coloured(ImColor(pal.bad), "The antenna rules could not be read: " + antennaRulesError_);
  const auto& comps = snapshot_.components;
  if (comps.empty()) {
    wrapped("The export holds no footprints, so there is no antenna part to check.");
    return;
  }
  // the antenna part: the user's pick (kept in the sidecar), else the first part a rule recognises, else the
  // only part that looks like an antenna (ANT1, AE1, a value saying antenna or IFA)
  if (!antennaRef_.empty() && std::none_of(comps.begin(), comps.end(),
                                           [&](const board::Component& c) { return c.ref == antennaRef_; }))
    antennaRef_.clear(); // the saved part is not on this board
  if (antennaRef_.empty())
    if (const board::Component* d = board::defaultAntennaPart(comps, antennaRules_))
      antennaRef_ = d->ref;
  auto label = [&](const board::Component& c) { return c.ref + "  " + c.value; };
  std::string current = "choose the antenna part";
  for (const auto& c : comps)
    if (c.ref == antennaRef_)
      current = label(c);
  ImGui::TextUnformatted("Antenna part");
  ImGui::SetNextItemWidth(fitW(px(330)));
  std::string beforePick = antennaRef_;
  const bool open = ImGui::BeginCombo("##antpart", current.c_str());
  note(viz::access::Role::ComboBox, "Antenna part", current,
       "The footprint the checks are made around. A part a stored rule recognises, or the only part named "
       "like "
       "an antenna (ANT, AE, a value saying antenna or IFA), is picked automatically; such parts are listed "
       "first, then the rest in order.");
  if (open) {
    for (const board::Component* c : board::antennaPickOrder(comps))
      if (selectable(label(*c), c->ref == antennaRef_))
        antennaRef_ = c->ref;
    ImGui::EndCombo();
  }
  if (antennaRef_ != beforePick)
    saveSelection(); // the pick is kept in the project's sidecar file
  const board::Component* part = nullptr;
  for (const auto& c : comps)
    if (c.ref == antennaRef_)
      part = &c;
  if (!part) {
    wrapped("Pick the footprint that is your antenna.");
    return;
  }
  antennaRule_ = board::ruleFor(antennaRules_, *part);
  if (antennaRule_) {
    coloured(ImColor(antennaRule_->status == "verified" ? pal.good : pal.warn),
             "Rule: " + antennaRule_->id + " (" + antennaRule_->status +
                 (antennaRule_->fromProject ? ", from this project's rules" : "") + ")");
    ImGui::PushStyleColor(ImGuiCol_Text, pal.dim);
    wrapped(antennaRule_->source);
    ImGui::PopStyleColor();
  } else {
    wrapped("No rule is stored for this part number. Enter its keepout from the datasheet below; the general "
            "vendor guidance still applies.");
  }
  double along = env_.settings.number("antenna_keepout_along_mm"),
         depth = env_.settings.number("antenna_keepout_depth_mm");
  if (along <= 0 && antennaRule_)
    along = antennaRule_->keepoutAlongMm;
  if (depth <= 0 && antennaRule_)
    depth = antennaRule_->keepoutDepthMm;
  double testL = env_.settings.number("antenna_testboard_length_mm"),
         testW = env_.settings.number("antenna_testboard_width_mm");
  if (testL <= 0 && antennaRule_)
    testL = antennaRule_->testBoardLengthMm;
  if (testW <= 0 && antennaRule_)
    testW = antennaRule_->testBoardWidthMm;
  const std::string placeSetting = env_.settings.text("antenna_keepout_placement");
  const bool corner = placeSetting == "corner" ||
                      (placeSetting == "rule" && antennaRule_ && antennaRule_->placement == "corner");
  const double portOhm = env_.settings.number("port_impedance_ohm");
  const std::string key =
      strf("%s|%g|%g|%g|%g|%d|%s|%zu|%g", antennaRef_.c_str(), along, depth, testL, testW, corner ? 1 : 0,
           env_.settings.text("board_outline").c_str(), snapshot_.copper.size(), portOhm);
  const std::string copperKey =
      strf("%s|%g|%g", env_.settings.text("pcb_profile").c_str(), env_.settings.number("copper_outer_um"),
           env_.settings.number("copper_inner_um"));
  if (key + copperKey != antennaKey_) {
    antennaKey_ = key + copperKey;
    board::Snapshot s = snapshot_;
    app::applyCopperThickness(env_.settings, s);
    if (env_.settings.text("board_outline") != "whole")
      board::restrictToBoardProper(s);
    antennaReport_ = board::checkAntenna(s, *part, along, depth, board::guessGroundNets(s), testL, testW,
                                         corner ? board::Placement::Corner : board::Placement::Edge);
    feedReport_ = board::checkFeed(s, *part, board::guessGroundNets(s), portOhm);
  }
  auto drawFeed = [&] {
    ImGui::Spacing();
    ImGui::TextColored(ImColor(pal.accent), "Feed line");
    noteText("Feed line");
    if (feedReport_.ok) {
      const bool near50 = std::fabs(feedReport_.z0Ohm - portOhm) <= 0.1 * portOhm;
      coloured(ImColor(near50 ? pal.good : pal.warn), feedReport_.findings.front());
      ImGui::PushStyleColor(ImGuiCol_Text, pal.dim);
      for (std::size_t i = 1; i < feedReport_.findings.size(); ++i)
        wrapped(feedReport_.findings[i]);
      ImGui::PopStyleColor();
    } else {
      wrapped("Not read: " + feedReport_.why);
    }
    if (!feedReport_.ok)
      return;
    // The field solve of the same line, with the copper's thickness: started once per distinct line.
    const std::string solveKey = strf("%g|%g|%g|%g|%g|%d%d", feedReport_.widthMm, feedReport_.gapMm,
                                      feedReport_.heightMm, feedReport_.epsR, feedReport_.copperMm,
                                      feedReport_.coplanar ? 1 : 0, feedReport_.oneSided ? 1 : 0);
    {
      std::lock_guard<std::mutex> lock(feedMutex_);
      if (!feedSolveRunning_ && solveKey != feedSolveKey_)
        startFeedSolve(feedReport_, solveKey);
    }
    if (headless_ && feedWorker_.joinable())
      feedWorker_.join(); // a still image waits for the answer
    std::lock_guard<std::mutex> lock(feedMutex_);
    ImGui::Spacing();
    if (feedSolveRunning_) {
      wrapped("Field solve of this line, with the copper's thickness: computing...");
    } else if (feedSolve_.ok) {
      const bool near50 = std::fabs(feedSolve_.z0Ohm - portOhm) <= 0.1 * portOhm;
      coloured(ImColor(near50 ? pal.good : pal.warn), feedSolve_.findings.front());
      wrapped("The closed form above is the quick estimate; this one solves the field in the line's "
              "cross-section.");
    } else if (!feedSolve_.why.empty()) {
      wrapped("Field solve of this line not available: " + feedSolve_.why);
    }
  };
  const board::AntennaReport& r = antennaReport_;
  ImGui::Separator();
  if (!r.ok) {
    coloured(ImColor(pal.warn), "Not checked: " + r.why);
    drawFeed(); // the feed line does not depend on the keepout
    return;
  }
  wrapped(
      strf("Keepout %.2f x %.2f mm, centred on the part (%.1f mm from the nearest board edge) and reaching "
           "into the board from that edge, on every copper layer.",
           r.alongMm, r.depthMm, r.edgeDistanceMm));
  if (r.findings.empty())
    coloured(ImColor(pal.good), "No copper of other parts or nets inside the keepout, on any layer.");
  for (const std::string& f : r.findings)
    coloured(ImColor(pal.warn), f);
  ImGui::Spacing();
  ImGui::TextColored(ImColor(pal.accent), "Ground, by layer");
  noteText("Ground, by layer");
  if (r.ground.empty())
    wrapped("No ground net was found (nets named GND or VSS, or a net covering a quarter of the board).");
  for (const auto& g : r.ground)
    wrapped(strf("%s: %.0f mm2, reaching %.1f mm from the edge, %.1f mm wide", g.layer.c_str(), g.areaMm2,
                 g.reachMm, g.widthMm));
  ImGui::Spacing();
  wrapped(strf("Stackup: %.2f mm of dielectric in all; %.3f mm between the part's layer and the next copper "
               "layer.",
               r.totalThicknessMm, r.toNextPlaneMm));
  drawFeed();
  ImGui::Spacing();
  ImGui::Separator();
  ImGui::TextColored(ImColor(pal.accent), "Keepout and test board");
  noteText("Keepout and test board");
  drawSetting("antenna_keepout_along_mm");
  drawSetting("antenna_keepout_depth_mm");
  drawSetting("antenna_keepout_placement");
  drawSetting("antenna_testboard_length_mm");
  drawSetting("antenna_testboard_width_mm");
  ImGui::PushStyleColor(ImGuiCol_Text, pal.dim);
  wrapped("Not checked yet: the matching network, nearby metal, and the simulated antenna. A chip antenna's "
          "resonance depends on the ground it sits on, so the "
          "vendor's figures hold only for the vendor's layout; a measurement at the feed separates antenna "
          "faults from radio faults.");
  ImGui::PopStyleColor();
}

// ---- Farm tab
// ---------------------------------------------------------------------------------------------- Jobs on
// other machines' GPUs (docs/farm.md). Everything comes from the farm tool's JSON; the window never touches
// the network. Each row is words first (state, worker, attempt); the bar is an estimate and says so.

namespace {
const char* roleSentence(const std::string& role) {
  if (role == "coordinator")
    return "Coordinator: this machine keeps the queue and the farm's private certificate authority and "
           "listens "
           "on one LAN address for the devices you enrol.";
  if (role == "worker")
    return "Worker: this machine runs jobs on its own GPU for a coordinator you enrol it with. It connects "
           "out "
           "and never listens.";
  return "Client: you send jobs to the farm and fetch their results.";
}

const char* consequenceSentence(const std::string& role) {
  if (role == "coordinator")
    return "Turning this on lets this machine create invitations, keep a private certificate authority in "
           "its "
           "farm folder and listen on one LAN address that you choose when you run it. Nothing starts until "
           "you do.";
  if (role == "worker")
    return "Turning this on lets this machine connect out to a coordinator you enrol it with and run the "
           "solver on its GPU for that coordinator's jobs. It opens no port.";
  return "Turning this on lets this machine upload board snapshots to a coordinator you enrol it with and "
         "fetch results from it.";
}

std::string firstLines(const std::string& text, int n) {
  std::string out;
  int lines = 0;
  for (std::size_t i = 0; i < text.size() && lines < n; ++i) {
    out += text[i];
    if (text[i] == '\n')
      ++lines;
  }
  while (!out.empty() && (out.back() == '\n' || out.back() == ' '))
    out.pop_back();
  return out;
}

std::string stateWords(const farm::Job& j) {
  std::string s = j.state;
  if (!j.worker.empty() && (j.state == "running" || j.state == "done"))
    s += " on " + j.worker;
  if (j.attempts > 1)
    s += ", attempt " + std::to_string(j.attempts);
  return s;
}
} // namespace

void Ui::ensureFarm() {
  if (!farm_)
    farm_ = std::make_unique<farm::Client>();
}

// Called every frame: finishes a farm submit or fetch that was started from any screen.
void Ui::pollFarm() {
  if (!farm_ || (!farmSubmitPending_ && farmFetching_.empty()))
    return;
  const farm::Client::Action act = farm_->action();
  if (act.running)
    return;
  if (farmSubmitPending_ && act.label == "Run on the farm") {
    farmSubmitPending_ = false;
    std::vector<std::string> ids;
    std::string error;
    std::string last;
    {
      std::istringstream in(act.text);
      for (std::string line; std::getline(in, line);)
        if (!line.empty() && line[0] == '{')
          last = line;
    }
    if (act.code == 0 && farm::parseSubmitIds(last, ids, error)) {
      farmNote_ = "Sent to the farm as job " + ids.front().substr(0, 8) +
                  (ids.size() > 1 ? " and others" : "") + ". Its progress is in the Farm tab.";
      pendingTab_ = "Farm";
    } else {
      farmNote_ = "The farm did not take the run: " + (act.text.empty() ? error : firstLines(act.text, 3));
    }
    message_ = farmNote_;
  } else if (!farmFetching_.empty() && act.label == "Fetch results") {
    const std::string id = farmFetching_;
    farmFetching_.clear();
    if (act.code == 0) {
      farmFetched_[id] = (env_.paths.resultsRoot / farm::fetchFolderName(id)).string();
      farmNote_ = "Fetched the results of job " + id.substr(0, 8) + ".";
      openFarmResult(farmFetched_[id]);
    } else {
      farmNote_ = "Could not fetch the results: " + firstLines(act.text, 3);
      message_ = farmNote_;
    }
  }
}

// Whether a file name is one startFarmRun gives: board-YYYYMMDD-HHMMSS-N.json, digits and nothing else.
static bool farmBoardFile(const std::string& name) {
  const std::string head = "board-", tail = ".json";
  if (name.size() < head.size() + 17 + tail.size() || !name.starts_with(head) || !name.ends_with(tail))
    return false;
  const std::string rest = name.substr(head.size(), name.size() - head.size() - tail.size());
  for (std::size_t n = 0; n < rest.size(); ++n)
    if ((n == 8 || n == 15) ? rest[n] != '-' : (rest[n] < '0' || rest[n] > '9'))
      return false;
  return rest.size() > 16;
}

// The window's settings and treatments as a farm job. Deviations from the defaults only, as the run summary
// lists them; settings that are the window's own (View) or that the worker always sets (backend) stay home.
void Ui::startFarmRun() {
  const std::string blocked = farm::farmBlockedReason(env_.selection);
  if (!blocked.empty()) {
    message_ = blocked;
    return;
  }
  if (!passGate(&Ui::startFarmRun))
    return;
  ensureFarm();
  farm::RunRequest r;
  std::error_code ec;
  // The board shown, which may be a saved run's, and not what KiCad has exported since. A file of its own
  // each time: the tool reads it only after a dry run, minutes later perhaps.
  if (farm_->action().running) {
    message_ = "The farm tool is still at work; try again when it is done.";
    return;
  }
  const fs::path board =
      fs::absolute(env_.paths.root / "farm" /
                       ("board-" + app::timestamp() + "-" + std::to_string(++farmBoards_) + ".json"),
                   ec);
  try {
    fs::create_directories(board.parent_path());
    // those of earlier days have long been read
    const auto yesterday = fs::file_time_type::clock::now() - std::chrono::hours(24);
    for (const auto& f : fs::directory_iterator(board.parent_path(), ec))
      if (farmBoardFile(f.path().filename().string()) && f.last_write_time(ec) < yesterday && !ec)
        fs::remove(f.path(), ec);
    app::writeText(board, shownText_);
  } catch (const std::exception& e) {
    message_ = std::string("The run was not sent: ") + e.what();
    return;
  }
  r.snapshot = board.string();
  r.label = snapshot_.boardName.empty() ? fs::path(env_.snapshotPath).stem().string() : snapshot_.boardName;
  r.profile = env_.settings.text("profile");
  r.variant = env_.settings.text("variant");
  for (const std::string& key : env_.settings.modifiedKeys()) {
    const auto& def = env_.settings.def(key);
    if (!farm::sendsSetting(def)) // this computer's settings and the window's looks stay here
      continue;
    r.sets.emplace_back(key, def.kind == app::Kind::Number ? strf("%.10g", env_.settings.number(key))
                                                           : env_.settings.text(key));
  }
  for (const auto& b : env_.selection.refine)
    r.refineMm.push_back({b.x0 * 1e3, b.y0 * 1e3, b.x1 * 1e3, b.y1 * 1e3, b.cell * 1e3});
  for (const auto& [ref, t] : env_.selection.parts)
    if (!farm::partTreatmentText(t).empty())
      r.parts.emplace_back(ref, farm::partTreatmentText(t));
  for (const auto& [ref, t] : env_.selection.bodies)
    r.bodies.emplace_back(ref, farm::bodyTreatmentText(t));
  if (env_.selection.netFilter)
    r.nets.assign(env_.selection.pickedNets.begin(), env_.selection.pickedNets.end());
  r.cpu = runOn_ == "farm-cpu"; // a farm CPU slot (docs/farm.md): the run leaves this machine's CPU free
  farm_->run(farm::submitArgs(r), "Run on the farm");
  farmSubmitPending_ = true;
  message_ = "Sending the run to the farm...";
}

bool Ui::openFarmResult(const fs::path& dir) {
  if (screen_ == Screen::Running || sweepRunning_) {
    message_ = sweepRunning_ ? "A sweep is running; wait for it to end." : "A run is going; stop it first.";
    return false;
  }
  try {
    fdtd::SParam1 s11;
    {
      std::ifstream in(dir / "s11.s1p");
      if (!in)
        throw std::runtime_error("missing s11.s1p");
      s11 = fdtd::readTouchstone(in);
    }
    if (worker_.joinable())
      worker_.join();
    {
      std::scoped_lock lock(mu_); // the run thread was joined above; the lock lets the analysis see it
      result_ = {};
      result_.s = s11;
      runWarning_ = app::savedWarning(dir);
      liveS11_ = s11;
      runError_.clear();
    }
    gateGo_ = nullptr; // what waited would start behind the results shown now
    runDir_ = dir;
    runSeconds_ = 0;
    finished_ = true;
    farmResult_ = true;
    screen_ = Screen::Done;
    pendingTab_ = "S11 plot";
    message_ =
        "Showing the S11 of the farm result " + dir.filename().string() + " (the fields stay on the worker).";
    return true;
  } catch (const std::exception& e) {
    message_ = std::string("Could not show the farm result: ") + e.what();
    return false;
  }
}

void Ui::drawFarmTab(float, float) {
  ensureFarm();
  farm_->touch();
  const farm::Snapshot s = farm_->latest();
  const farm::Client::Action act = farm_->action();

  ImGui::BeginChild("##farm", ImVec2(0, 0), ImGuiChildFlags_NavFlattened);
  wrapped(
      "Job farm: send simulations to GPUs on other machines on your network. It is off until you turn a role "
      "on, and its settings belong to this computer, not to your board.");

  if (!s.haveStatus) {
    coloured(ImVec4(ImColor(pal.warn)), s.statusError.empty()
                                            ? "Reading the farm state..."
                                            : "The farm tool did not answer: " + s.statusError);
    ImGui::EndChild();
    return;
  }

  // ---- roles
  ImGui::SeparatorText("Roles");
  noteText("Roles", viz::access::Role::Group);
  for (const char* role : {"coordinator", "worker", "client"}) {
    bool on = std::string(role) == "coordinator" ? s.coordinator
              : std::string(role) == "worker"    ? s.worker
                                                 : s.client;
    std::string label = std::string(role) + "##farmrole";
    label[0] = static_cast<char>(std::toupper(static_cast<unsigned char>(label[0])));
    ImGui::PushID(role);
    if (checkbox(label.c_str(), &on)) {
      if (on)
        farmPendingEnable_ = role; // turning on takes a confirmation that says what it allows
      else
        farm_->run({"disable", role}, std::string("Turn off ") + role);
    }
    wrapped(roleSentence(role));
    if (farmPendingEnable_ == role) {
      coloured(ImVec4(ImColor(pal.warn)), consequenceSentence(role));
      if (button("Turn on##confirm")) {
        farm_->run({"enable", role, "--yes"}, std::string("Turn on ") + role);
        farmPendingEnable_.clear();
      }
      ImGui::SameLine();
      if (button("Keep it off##keep"))
        farmPendingEnable_.clear();
    }
    ImGui::PopID();
  }
  constexpr const char* kLocalOn = "Also use this computer's GPU for the farm";
  constexpr const char* kLocalOff = "Stop using this computer's GPU";
  if (act.running) {
    wrapped("Working: " + act.label + "...");
    if (act.label == kLocalOn)
      wrapped("Setting up... this can take several minutes: it waits for this GPU's turn if another program "
              "is using it.");
  } else if (!act.label.empty()) {
    std::string words = farm::localActionWords(act.text);
    if (words.empty())
      words = farm::agentActionWords(act.text);
    coloured(ImVec4(ImColor(act.code == 0 ? pal.good : pal.bad)),
             act.label + (act.code == 0 ? ": done. " : ": failed. ") +
                 (words.empty() ? firstLines(act.text, 3) : words));
  }

  // ---- this computer's own GPU (coordinator only): the coordinator machine can offer its GPU with one click
  if (s.coordinator) {
    ImGui::SeparatorText("This computer's GPU");
    noteText("This computer's GPU", viz::access::Role::Group);
    const farm::LocalGpu& g = s.local;
    if (!g.have) {
      coloured(ImVec4(ImColor(pal.warn)), g.error.empty()
                                              ? "Reading this computer's GPU..."
                                              : "This computer's GPU is not available: " + g.error);
    } else if (g.enabled) {
      // With the worker role on (it is, when this is enabled) the Agent section below shows the state and has
      // Start, Stop and Restart: this section keeps only the one-time setup and its undo.
      wrapped((g.device.empty() ? std::string("This computer's GPU") : g.device) +
              " is offered to the farm. The Agent section below starts and stops it.");
      if (button("Stop using this computer's GPU##localoff") && !act.running)
        farm_->run({"local-worker", "disable", "--json"}, kLocalOff);
    } else {
      wrapped("This computer's own GPU can run farm jobs like any other device. It is off until you turn it "
              "on, it shares the GPU's turn lock with other programs, and you can turn it off again here.");
      if (!g.available) {
        coloured(ImVec4(ImColor(pal.warn)), g.reason.empty() ? "It cannot be offered yet." : g.reason);
      } else if (!farmLocalConfirm_) {
        if (button("Also use this computer's GPU for the farm##localon"))
          farmLocalConfirm_ = true;
      } else {
        coloured(ImVec4(ImColor(pal.warn)),
                 "Turning this on enrolls this computer as its own worker and starts a background program "
                 "that runs the solver on its GPU for the farm's jobs. Each job waits for the GPU's turn "
                 "and is stopped at the agent's time ceiling. Nothing opens a port.");
        if (button("Use this GPU##localconfirm") && !act.running) {
          farm_->run({"local-worker", "enable", "--yes", "--json"}, kLocalOn, 1800);
          farmLocalConfirm_ = false;
        }
        ImGui::SameLine();
        if (button("Keep it off##localkeep"))
          farmLocalConfirm_ = false;
      }
    }
  }

  // ---- the worker agent on this computer (worker role): state, Start, Stop, Restart, checks, log
  farm_->watchAgent(s.worker && farmAgentChecksOpen_, s.worker && farmAgentLogOpen_);
  if (s.worker) {
    ImGui::SeparatorText("Agent");
    noteText("Agent", viz::access::Role::Group);
    const farm::AgentState& a = s.agent;
    constexpr const char* kStart = "Start the agent";
    constexpr const char* kStop = "Stop the agent";
    constexpr const char* kRestart = "Restart the agent";
    if (!a.have) {
      coloured(ImVec4(ImColor(pal.warn)), a.error.empty() ? "Reading the agent state..."
                                                          : "The agent state is not available: " + a.error);
    } else {
      std::string state = "Stopped.";
      if (a.running) {
        state = a.connected ? "Running, connected to " +
                                  (a.coordinator.empty() ? "the coordinator" : a.coordinator) + "."
                            : "Running, connecting to the coordinator...";
      }
      wrapped(state);
      if (a.cpuSlot) // docs/farm.md: the CPU slot runs CPU solves and dry runs (checks) sent with --cpu
        wrapped("This computer's CPU is also offered to the farm, for checks and CPU solves.");
      if (a.running && a.hasJob) {
        const std::string job = a.jobLabel.empty() ? a.jobId.substr(0, 8) : a.jobLabel;
        wrapped("Job " + job + (a.device.empty() ? std::string() : " on " + a.device) +
                (a.jobPhase.empty() ? std::string() : ": " + a.jobPhase));
      }
      if (!a.lastError.empty())
        coloured(ImVec4(ImColor(pal.bad)), "Last error: " + a.lastError);

      // Start needs the doctor's checks to pass: say which one does not and how to fix it.
      std::string startBlocked;
      if (!a.running) {
        if (!a.haveDoctor)
          startBlocked = a.doctorError.empty() ? "Checking whether the agent can start..." : a.doctorError;
        else if (!a.doctorOk)
          for (const auto& c : a.checks)
            if (!c.ok) {
              startBlocked = c.title + ": " + c.detail + (c.fix.empty() ? "" : ". Fix: " + c.fix);
              break;
            }
      }
      if (!startBlocked.empty())
        coloured(ImVec4(ImColor(pal.warn)), startBlocked);

      const bool busy = act.running;
      ImGui::BeginDisabled(busy || a.running || !startBlocked.empty());
      if (button("Start##agentstart") && !busy)
        farm_->run({"agent", "start", "--json"}, kStart, 120);
      ImGui::EndDisabled();
      ImGui::SameLine();
      ImGui::BeginDisabled(busy || !a.running);
      const bool stopHit = button("Stop##agentstop");
      ImGui::SameLine();
      const bool restartHit = button("Restart##agentrestart");
      ImGui::EndDisabled();
      for (const auto& [hit, which] : {std::pair<bool, const char*>{stopHit, "stop"},
                                       std::pair<bool, const char*>{restartHit, "restart"}}) {
        if (!hit)
          continue;
        if (a.hasJob)
          farmAgentConfirm_ = which; // a job is running: ask first
        else
          farm_->run({"agent", which, "--json"}, std::string(which) == "stop" ? kStop : kRestart, 120);
      }
      if (!farmAgentConfirm_.empty() && !a.hasJob)
        farmAgentConfirm_.clear(); // the job ended while the question was open
      if (!farmAgentConfirm_.empty()) {
        const bool stopping = farmAgentConfirm_ == "stop";
        coloured(ImVec4(ImColor(pal.warn)), "A job is running on this GPU; " +
                                                std::string(stopping ? "stopping" : "restarting") +
                                                " cancels it and it goes back to the queue.");
        if (button(stopping ? "Stop anyway##agentyes" : "Restart anyway##agentyes") && !act.running) {
          farm_->run({"agent", farmAgentConfirm_, "--json"}, stopping ? kStop : kRestart, 120);
          farmAgentConfirm_.clear();
        }
        ImGui::SameLine();
        if (button("Keep it running##agentno"))
          farmAgentConfirm_.clear();
      }
      if (busy && (act.label == kStart || act.label == kStop || act.label == kRestart))
        wrapped(act.label == kStop ? "Stopping... this can take up to 20 seconds."
                                   : "Working... this can take about ten seconds.");

      // The checks and the log, each behind a button that names what it shows.
      if (button(farmAgentChecksOpen_ ? "Hide checks##agentchecks" : "Show checks##agentchecks"))
        farmAgentChecksOpen_ = !farmAgentChecksOpen_;
      ImGui::SameLine();
      if (button(farmAgentLogOpen_ ? "Hide log##agentlog" : "Show log##agentlog"))
        farmAgentLogOpen_ = !farmAgentLogOpen_;
      if (farmAgentChecksOpen_) {
        if (!a.haveDoctor)
          wrapped(a.doctorError.empty() ? "Running the checks..." : a.doctorError);
        for (const auto& c : a.checks) {
          wrapped(std::string(c.ok ? "ok: " : "FAIL: ") + c.title + ": " + c.detail);
          if (!c.ok && !c.fix.empty())
            wrapped("Fix: " + c.fix);
        }
      }
      if (farmAgentLogOpen_) {
        if (a.log.empty())
          wrapped("The log is empty.");
        for (const auto& line : a.log)
          wrapped(line);
      }
    }
  }

  // ---- devices and jobs (client role)
  if (s.client) {
    ImGui::SeparatorText("Devices");
    noteText("Devices", viz::access::Role::Group);
    if (!s.haveQueue) {
      coloured(ImVec4(ImColor(pal.warn)),
               s.queueError.empty() ? "Reading the queue..." : "The queue is not available: " + s.queueError);
    } else {
      if (s.devices.empty())
        wrapped("No devices have joined the farm yet.");
      for (const auto& d : s.devices) {
        // the backend says how the worker runs it (an eGPU on a Mac goes through TinyGPU: docs/tinygpu.md)
        const std::string how = d.kind == "cpu" ? std::string() : std::string(farm::backendWords(d.backend));
        wrapped(d.worker + ": " + (d.kind == "cpu" ? "CPU slot (" + d.name + ")" : d.name) +
                (how.empty() ? "" : ", " + how) + ", " + d.state +
                (d.mcellsPerS > 0 ? strf(", %.0f Mcells/s", d.mcellsPerS) : std::string()));
        // a device its worker stood down stays out of the farm until a person re-enables it: say so and how
        if (!d.stoodDown.empty())
          coloured(ImVec4(ImColor(pal.warn)), "  Stood down: " + d.stoodDown);
      }
      ImGui::SeparatorText("My jobs");
      noteText("My jobs", viz::access::Role::Group);
      if (s.jobs.empty())
        wrapped("No jobs yet. Submit one with: emfdtd_farm.py submit BOARD.json ...");
      // The newest 20 (the list is oldest first); older finished jobs collapse into one line.
      constexpr std::size_t kShown = 20;
      std::size_t hidden = 0, hiddenFrom = 0;
      if (s.jobs.size() > kShown) {
        hiddenFrom = s.jobs.size() - kShown;
        for (std::size_t i = 0; i < hiddenFrom; ++i)
          hidden +=
              (s.jobs[i].state == "done" || s.jobs[i].state == "failed" || s.jobs[i].state == "cancelled")
                  ? 1
                  : 0;
      }
      if (hidden > 0)
        wrapped(std::to_string(hidden) + " older finished job" + (hidden == 1 ? "" : "s") +
                " are not listed. `emfdtd_farm.py queue` shows them all.");
      const double nowEpoch =
          std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
      for (std::size_t ji = 0; ji < s.jobs.size(); ++ji) {
        const auto& j = s.jobs[ji];
        const bool finished = j.state == "done" || j.state == "failed" || j.state == "cancelled";
        if (ji < hiddenFrom && finished)
          continue;
        ImGui::PushID(j.id.c_str());
        wrapped((j.label.empty() ? j.id.substr(0, 8) : j.label) +
                (j.dryRun ? " (dry run on a CPU)"
                 : j.cpu  ? " (on a CPU)"
                          : "") +
                ": " + stateWords(j) +
                (j.state == "running" && !farm::runningFor(j.started, nowEpoch).empty()
                     ? " for " + farm::runningFor(j.started, nowEpoch).substr(8)
                     : std::string()));
        if (j.state == "running" || j.state == "queued") {
          const bool known = j.percent >= 0;
          const float frac = known ? static_cast<float>(j.percent) / 100.0f : 0.0f;
          const std::string text =
              known ? strf("about %d %%", j.percent) : (j.state == "queued" ? "waiting" : "working");
          ImGui::ProgressBar(frac, ImVec2(fitW(px(260)), 0), text.c_str());
          note(viz::access::Role::ProgressBar,
               "Progress of " + (j.label.empty() ? j.id.substr(0, 8) : j.label), text);
          if (!j.phase.empty())
            wrapped(j.phase);
          if (ImGui::Button("Cancel"))
            farm_->run({"cancel", j.id}, "Cancel " + j.label);
          note(viz::access::Role::Button, "Cancel " + (j.label.empty() ? j.id.substr(0, 8) : j.label));
        } else if (j.state == "failed" || j.state == "cancelled") {
          if (!j.reason.empty())
            coloured(ImVec4(ImColor(pal.bad)), j.reason);
        } else if (j.state == "done" && j.dryRun) {
          // a dry run has the model's checks and no S11: nothing for the S11 views to open
          wrapped("Checked on " + (j.worker.empty() ? std::string("the farm") : j.worker) +
                  "'s CPU. Its notes and checks: emfdtd_farm.py results " + j.id.substr(0, 8) +
                  " --dest FOLDER");
        } else if (j.state == "done") {
          std::string device;
          for (const auto& d : s.devices)
            if (d.worker == j.worker && device.empty() &&
                (j.device.empty() ? (d.kind == "cpu") == j.cpu : d.uuid == j.device)) // the device it ran on
              device = d.kind == "cpu" ? "its CPU" : d.name;
          wrapped("Solved on " + (j.worker.empty() ? std::string("the farm") : j.worker) +
                  (device.empty() ? "" : " (" + device + ")") + ".");
          const auto got = farmFetched_.find(j.id);
          const std::string who = j.label.empty() ? j.id.substr(0, 8) : j.label;
          if (got == farmFetched_.end()) {
            const bool busy = farmFetching_ == j.id;
            ImGui::BeginDisabled(busy);
            if (ImGui::Button(busy ? "Fetching..." : "Fetch and open")) {
              const fs::path dest = env_.paths.resultsRoot / farm::fetchFolderName(j.id);
              farmFetching_ = j.id;
              farm_->run({"results", j.id, "--dest", dest.string()}, "Fetch results");
            }
            ImGui::EndDisabled();
            note(viz::access::Role::Button, "Fetch and open the results of " + who);
          } else {
            wrapped("Results are in " + got->second);
            if (ImGui::Button("Show S11"))
              openFarmResult(got->second);
            note(viz::access::Role::Button, "Show the S11 of " + who);
            ImGui::SameLine();
            if (ImGui::Button("Open folder"))
              app::openFolder(got->second);
            note(viz::access::Role::Button, "Open the results folder of " + who);
          }
        }
        ImGui::PopID();
      }
    }
  }

  // ---- add a device, and the members (coordinator role)
  if (s.coordinator) {
    ImGui::SeparatorText("Add a device");
    noteText("Add a device", viz::access::Role::Group);
    wrapped(
        "An invitation lets one new device join: it shows a one-time code and this machine's fingerprint. "
        "Type both on the new device. It is valid for ten minutes and works once.");
    ImGui::TextUnformatted("Name of the new device (letters, digits, - _ .)");
    noteText("Name of the new device (letters, digits, - _ .)");
    ImGui::SetNextItemWidth(fitW(px(360)));
    ImGui::InputText("##farmname", farmName_, sizeof farmName_);
    note(viz::access::Role::TextInput, "Name of the new device", farmName_);
    ImGui::TextUnformatted("This machine's LAN address, for example 192.168.1.20");
    noteText("This machine's LAN address, for example 192.168.1.20");
    ImGui::SetNextItemWidth(fitW(px(360)));
    ImGui::InputText("##farmlisten", farmListen_, sizeof farmListen_);
    note(viz::access::Role::TextInput, "This machine's LAN address", farmListen_);
    checkbox("The new device is for a person who submits jobs (a client)##farminvrole",
             &farmInviteForClient_);
    const farm::Client::Invite inv = farm_->invite();
    if (!inv.running) {
      if (button("Create invitation") && farmName_[0] && farmListen_[0])
        farm_->startInvite(farmName_, farmInviteForClient_ ? "client" : "worker", farmListen_);
    } else {
      wrapped("Invitation for " + inv.role + " '" + inv.name + "'");
      if (!inv.code.empty())
        wrapped("Code: " + inv.code);
      if (!inv.fingerprint.empty())
        wrapped("This machine's fingerprint: " + inv.fingerprint);
      if (!inv.listening.empty())
        wrapped("Listening on " + inv.listening + " until it is used.");
      if (button("Stop inviting"))
        farm_->stopInvite();
    }
    if (!inv.running && !inv.name.empty())
      wrapped(inv.exitCode == 0 ? "The invitation has ended. If the device enrolled, it is in the list below."
                                : "The invitation could not start: " + inv.last);

    ImGui::SeparatorText("Members");
    noteText("Members", viz::access::Role::Group);
    if (!s.haveMembers) {
      coloured(ImVec4(ImColor(pal.warn)), s.membersError.empty()
                                              ? "Reading the members..."
                                              : "The member list is not available: " + s.membersError);
    } else {
      if (s.members.empty())
        wrapped("No devices have been enrolled yet.");
      for (const auto& m : s.members) {
        ImGui::PushID(m.key.c_str());
        wrapped(m.key + (m.revoked ? " (revoked)" : "") + " may: " + (m.may.empty() ? "nothing" : m.may) +
                ". Fingerprint " + m.fingerprint.substr(0, 16));
        if (!m.revoked && m.may.size() > 0) {
          if (farmPendingRevoke_ == m.key) {
            coloured(ImVec4(ImColor(pal.warn)),
                     "Revoking removes this device for good: its certificate stops working at once.");
            if (ImGui::Button("Revoke for good")) {
              const auto colon = m.key.find(':');
              farm_->run({"revoke", m.key.substr(0, colon), m.key.substr(colon + 1)}, "Revoke " + m.key);
              farmPendingRevoke_.clear();
            }
            note(viz::access::Role::Button, "Revoke " + m.key + " for good");
            ImGui::SameLine();
            if (ImGui::Button("Keep it"))
              farmPendingRevoke_.clear();
            note(viz::access::Role::Button, "Keep " + m.key);
          } else {
            if (ImGui::Button("Revoke"))
              farmPendingRevoke_ = m.key;
            note(viz::access::Role::Button, "Revoke " + m.key);
          }
        }
        ImGui::PopID();
      }
    }
  }
  ImGui::EndChild();
}

void Ui::drawProbesTab(float w, float h) {
  std::vector<std::vector<double>> db(probes_.size());
  std::vector<double> peakHz(probes_.size(), 0.0);
  {
    std::lock_guard<std::mutex> lock(mu_);
    for (std::size_t p = 0; p < probes_.size(); ++p)
      for (std::size_t k = 0; k < probeFreqs_.size(); ++k)
        db[p].push_back(20 *
                        std::log10(std::max(static_cast<double>(std::abs(probeAcc_->phasor(k, p))), 1e-30)));
  }
  double top = -1e30;
  for (const auto& v : db)
    for (double x : v)
      top = std::max(top, x);
  if (!(top > -1e29)) {
    ImGui::TextColored(ImColor(pal.dim), "The probe spectra appear here as the run proceeds.");
    return;
  }
  ImDrawList* dl = ImGui::GetWindowDrawList();
  const ImVec2 o = ImGui::GetCursorScreenPos();
  const float L = 60, B = 40, T = 10, R = 330;
  const ImVec2 p0{o.x + L, o.y + T}, p1{o.x + w - R, o.y + h - B};
  dl->AddRectFilled(o, {o.x + w, o.y + h}, pal.plotBg);
  const double f0 = probeFreqs_.front(), f1 = probeFreqs_.back(), range = 60;
  auto X = [&](double f) { return p0.x + static_cast<float>((f - f0) / (f1 - f0)) * (p1.x - p0.x); };
  auto Y = [&](double d) { return p0.y + static_cast<float>((top - d) / range) * (p1.y - p0.y); };
  const auto& plan = prepared_->plan;
  dl->AddRectFilled({X(plan.bandHz[0]), p0.y}, {X(plan.bandHz[1]), p1.y}, alpha(pal.curve, 30));
  for (double d = 0; d <= range; d += 10) {
    dl->AddLine({p0.x, Y(top - d)}, {p1.x, Y(top - d)}, pal.gridLine);
    dl->AddText({o.x + 8, Y(top - d) - 7}, pal.dim, strf("%.0f", -d).c_str());
  }
  for (int i = 0; i <= 4; ++i) {
    const double f = f0 + (f1 - f0) * i / 4.0;
    dl->AddText({X(f) - 14, p1.y + 6}, pal.dim, ghz(f).c_str());
  }
  dl->AddText({o.x + (w - R) / 2 - 90, p1.y + 22}, pal.dim,
              "frequency (GHz)    |E| at the probe (dB, 0 = the strongest value of any probe)");
  static const ImU32 colours[8] = {IM_COL32(0, 114, 178, 255),  IM_COL32(213, 94, 0, 255),
                                   IM_COL32(0, 158, 115, 255),  IM_COL32(204, 121, 167, 255),
                                   IM_COL32(230, 159, 0, 255),  IM_COL32(86, 180, 233, 255),
                                   IM_COL32(240, 228, 66, 255), IM_COL32(200, 200, 200, 255)};
  float ly = o.y + T + 4;
  std::string spoken;
  for (std::size_t p = 0; p < db.size(); ++p) {
    std::vector<ImVec2> line;
    std::size_t best = 0;
    for (std::size_t k = 0; k < db[p].size(); ++k) {
      line.push_back({X(probeFreqs_[k]), Y(std::max(db[p][k], top - range))});
      if (db[p][k] > db[p][best])
        best = k;
    }
    peakHz[p] = probeFreqs_[best];
    const ImU32 col = colours[p % 8];
    if (p % 2 == 0)
      dl->AddPolyline(line.data(), static_cast<int>(line.size()), col, 0, 2.5f);
    else
      for (std::size_t i = 0; i + 1 < line.size(); i += 2)
        dl->AddLine(line[i], line[i + 1], col, 2.5f);
    dl->AddLine({p1.x + 14, ly + 7}, {p1.x + 40, ly + 7}, col, 2.5f);
    const std::string label = strf("(%.4g, %.4g, %.4g) mm: peak %.3f GHz", probes_[p].xMm, probes_[p].yMm,
                                   probes_[p].zMm, peakHz[p] * 1e-9);
    dl->AddText({p1.x + 46, ly}, pal.text, label.c_str());
    spoken += strf("Probe %zu at %.4g, %.4g, %.4g millimetres: strongest at %.3f GHz. ", p + 1,
                   probes_[p].xMm, probes_[p].yMm, probes_[p].zMm, peakHz[p] * 1e-9);
    ly += 18;
  }
  noteText("Electric field strength at each probe against frequency. " + spoken, viz::access::Role::Image);
  ImGui::Dummy({w, h});
}

// Writes the 3D view's volume for ParaView (legacy VTK, with the phasor's magnitude, real and imaginary
// parts) and, if the isosurface is on, its mesh as OBJ, into the results folder.
void Ui::exportVolume() {
  if (!rec_.volPhasors || runDir_.empty()) {
    message_ = "Run the simulation first: there is no volume to export.";
    return;
  }
  try {
    const auto dir = runDir_ / "export";
    std::filesystem::create_directories(dir);
    const double fGhz = rec_.volPhasors->frequencyHz(freq_) * 1e-9;
    const std::string stem = strf("volume-%.4gGHz", fGhz);
    std::vector<float> mag(rec_.dv.voxels()), re(rec_.dv.voxels()), im(rec_.dv.voxels());
    {
      std::lock_guard<std::mutex> lock(mu_);
      for (std::size_t v = 0; v < mag.size(); ++v) {
        const auto x = rec_.volPhasors->phasor(freq_, v);
        mag[v] = std::abs(x);
        re[v] = x.real();
        im[v] = x.imag();
      }
    }
    const auto& m = prepared_->model;
    std::size_t kBottomNode = m.grid.nodes(fdtd::Z);
    for (std::size_t i = 0; i < snapshot_.stackup.size(); ++i)
      if (snapshot_.stackup[i].copper)
        kBottomNode = std::min(kBottomNode, m.copperPlaneNode[i]);
    const std::array<double, 3> shift{m.originX, m.originY, -m.grid.edge(fdtd::Z, kBottomNode)};
    std::ofstream out(dir / (stem + ".vtk"));
    viz::writeVtkVolume(out, rec_.dv, {{"E_abs", mag}, {"E_re", re}, {"E_im", im}},
                        strf("kicad-em-fdtd %s field at %.4g GHz, metres: x and y in board coordinates, z "
                             "above the bottom copper",
                             env_.settings.text("field_component").c_str(), fGhz),
                        shift);
    std::string what = stem + ".vtk";
    if (showIso_ && !isoMesh_.empty()) {
      std::ofstream obj(dir / (stem + "-isosurface.obj"));
      viz::writeObj(obj, isoMesh_, shift);
      what += " and " + stem + "-isosurface.obj";
    }
    message_ = "Exported " + what + " to " + dir.string();
  } catch (const std::exception& e) {
    message_ = std::string("Export failed: ") + e.what();
  }
}

void Ui::refreshIsosurface() {
  if (!rec_.volPhasors || volMag_.size() != rec_.dv.voxels())
    return;
  if (isoVersion_ == statsVersion_ && isoFreq_ == freq_ && isoLevelBuilt_ == isoLevel_ && !isoMesh_.empty())
    return;
  isoMesh_ = viz::isosurface(rec_.dv, volMag_, static_cast<float>(isoLevel_ * volMagScale_));
  isoVersion_ = statsVersion_;
  isoFreq_ = freq_;
  isoLevelBuilt_ = isoLevel_;
}

void Ui::refreshCurrent() {
  if (!rec_.currentH || (currentVersion_ == phasorVersion_ && currentFreq_ == freq_ && !currentJ_.empty()))
    return;
  std::lock_guard<std::mutex> lock(mu_);
  currentJ_.resize(rec_.currentList.cells.size());
  std::vector<float> mags;
  mags.reserve(currentJ_.size());
  for (std::size_t c = 0; c < currentJ_.size(); ++c) {
    currentJ_[c] = fdtd::surfaceCurrent(rec_.currentList.cells[c], rec_.currentH->phasor(freq_, 2 * c),
                                        rec_.currentH->phasor(freq_, 2 * c + 1));
    mags.push_back(static_cast<float>(std::abs(currentJ_[c])));
  }
  const std::size_t nth = static_cast<std::size_t>(0.92 * static_cast<double>(mags.size() - 1));
  std::nth_element(mags.begin(), mags.begin() + static_cast<std::ptrdiff_t>(nth), mags.end());
  currentScale_ = std::max(static_cast<double>(mags[nth]), 1e-30);
  currentVersion_ = phasorVersion_;
  currentFreq_ = freq_;
}

void Ui::sliceToScreen(double u, double v, float& sx, float& sy) const {
  const double lenU = sliceCrop_[1] - sliceCrop_[0], lenV = sliceCrop_[3] - sliceCrop_[2];
  const double ppm = std::min(sliceRect_.w / lenU, sliceRect_.h / lenV);
  const double offX = sliceRect_.x + 0.5 * (sliceRect_.w - lenU * ppm),
               offY = sliceRect_.y + 0.5 * (sliceRect_.h - lenV * ppm);
  sx = static_cast<float>(offX + (u - sliceCrop_[0]) * ppm);
  sy = static_cast<float>(offY + (viz::rowsDown(rec_.plane) ? v - sliceCrop_[2] : sliceCrop_[3] - v) * ppm);
}

void Ui::drawCurrent(ImDrawList* dl, const std::function<bool(double, double, double, ImVec2&)>& project,
                     bool light, std::size_t onlyK) {
  refreshCurrent();
  if (currentJ_.empty())
    return;
  const fdtd::Grid& g = prepared_->model.grid;
  const viz::Rgb neg = fieldColour(light, false), pos = fieldColour(light, true);
  const std::complex<double> rot = std::polar(1.0, phase_);
  for (std::size_t c = 0; c < currentJ_.size(); ++c) {
    const fdtd::SurfaceCurrentCell& cell = rec_.currentList.cells[c];
    if (onlyK != static_cast<std::size_t>(-1) && cell.k != onlyK)
      continue;
    const double mag = std::abs(currentJ_[c]) / currentScale_;
    if (mag < 0.04)
      continue;
    // the signed component along the cell's direction at the animation phase shared with the field layers,
    // so both animate together and freeze together when paused
    const double v = (currentJ_[c] * rot).real() / currentScale_;
    const double strength = std::min(1.0, std::abs(v));
    if (strength < 0.04)
      continue;
    const viz::Rgb col = v >= 0 ? pos : neg;
    const double x0 = cell.direction == fdtd::X ? g.edge(fdtd::X, cell.i)
                                                : g.edge(fdtd::X, cell.i) - 0.5 * g.dualSize(fdtd::X, cell.i);
    const double x1 = cell.direction == fdtd::X ? g.edge(fdtd::X, cell.i + 1)
                                                : g.edge(fdtd::X, cell.i) + 0.5 * g.dualSize(fdtd::X, cell.i);
    const double y0 = cell.direction == fdtd::Y ? g.edge(fdtd::Y, cell.j)
                                                : g.edge(fdtd::Y, cell.j) - 0.5 * g.dualSize(fdtd::Y, cell.j);
    const double y1 = cell.direction == fdtd::Y ? g.edge(fdtd::Y, cell.j + 1)
                                                : g.edge(fdtd::Y, cell.j) + 0.5 * g.dualSize(fdtd::Y, cell.j);
    const double z = g.edge(fdtd::Z, cell.k);
    ImVec2 a, b, d, e;
    if (project(x0, y0, z, a) && project(x1, y0, z, b) && project(x1, y1, z, d) && project(x0, y1, z, e))
      dl->AddQuadFilled(a, b, d, e, IM_COL32(col.r, col.g, col.b, static_cast<int>(60 + 195 * strength)));
  }
}

// Phase of the animation, shared by the field slice, the 3D volume and the surface current: while it plays,
// its speed; while it is paused, a slider to scrub through one cycle.
void Ui::animationControl() {
  ImGui::SetNextItemWidth(fitW(px(150)));
  if (paused_) {
    float deg = static_cast<float>(
        std::fmod(std::fmod(phase_, 2 * std::numbers::pi) + 2 * std::numbers::pi, 2 * std::numbers::pi) *
        180 / std::numbers::pi);
    if (sliderFloat("Phase", "##phase", &deg, 0.0f, 360.0f, "phase %.0f°"))
      phase_ = static_cast<double>(deg) * std::numbers::pi / 180;
  } else {
    float speed = static_cast<float>(animCyclesPerSecond_);
    if (sliderFloat("Animation speed", "##speed", &speed, 0.05f, 2.0f, "%.2f cycles/s"))
      animCyclesPerSecond_ = static_cast<double>(speed);
  }
}

// The colour table chosen in View, as a viz table, or empty for the two-colour signed view.
std::vector<viz::Rgb> Ui::volumeLut() const {
  const std::string id = env_.settings.text("volume_colour_map");
  const auto it = env_.catalog.colourMaps().find(id);
  std::vector<viz::Rgb> lut;
  if (it == env_.catalog.colourMaps().end())
    return lut;
  for (const auto& c : it->second.colours)
    lut.push_back({c[0], c[1], c[2]});
  return lut;
}

void Ui::refreshPoynting() {
  if (!rec_.poyntingH ||
      (poyntingVersion_ == phasorVersion_ && poyntingFreq_ == freq_ && !poyntingS_.empty()))
    return;
  std::lock_guard<std::mutex> lock(mu_);
  const std::size_t nodes = rec_.plane.nu * rec_.plane.nv;
  poyntingS_.resize(nodes);
  std::vector<float> lateral;
  lateral.reserve(nodes);
  for (std::size_t n = 0; n < nodes; ++n) {
    viz::Phasor3 e, h;
    for (std::size_t k = 0; k < 3; ++k) {
      e[k] = rec_.poyntingH->phasor(freq_, 6 * n + k);
      h[k] = rec_.poyntingH->phasor(freq_, 6 * n + 3 + k);
    }
    const auto s = viz::poynting(e, h);
    poyntingS_[n] = {static_cast<float>(s[0]), static_cast<float>(s[1]), static_cast<float>(s[2])};
    // the in-plane components, along the plane's own axes u and v
    lateral.push_back(std::hypot(static_cast<float>(s[rec_.plane.u]), static_cast<float>(s[rec_.plane.v])));
  }
  const std::size_t nth = static_cast<std::size_t>(0.95 * static_cast<double>(lateral.size() - 1));
  std::nth_element(lateral.begin(), lateral.begin() + static_cast<std::ptrdiff_t>(nth), lateral.end());
  poyntingScale_ = std::max(static_cast<double>(lateral[nth]), 1e-30);
  poyntingVersion_ = phasorVersion_;
  poyntingFreq_ = freq_;
}

void Ui::drawSliceTab(float w, float /*h*/) {
  const PanelColours panelColours(lightSlice_, dark_);
  if (!rec_.phasors) {
    ImGui::TextColored(ImColor(pal.dim), "The field animation appears here once the run starts.");
    return;
  }
  if (smallButton(sliceControlsOpen_ ? "Hide controls" : "Show controls"))
    sliceControlsOpen_ = !sliceControlsOpen_;
  ImGui::SameLine();
  static float brightness =
      0.4f; // default gain: typical field is well below the 90th percentile used for the scale
  if (sliceControlsOpen_) {
    const int n = static_cast<int>(rec_.phasors->frequencies());
    int k = static_cast<int>(freq_);
    ImGui::SetNextItemWidth(fitW(px(260)));
    if (sliderInt("Frequency index", "##freq", &k, 0, n - 1, "frequency index %d"))
      freq_ = static_cast<std::size_t>(k);
    flowSameLine(px(80));
    coloured(ImGui::GetStyleColorVec4(ImGuiCol_Text),
             strf("%.4g GHz", rec_.phasors->frequencyHz(freq_) * 1e-9));
    flowSameLine(checkboxWidth("pause"));
    checkbox("pause", &paused_);
    flowSameLine(px(120));
    animationControl();
    flowSameLine(checkboxWidth("board outline"));
    checkbox("board outline", &showOutline_);
    flowSameLine(checkboxWidth("field"));
    checkbox("field", &showFieldSlice_);
    flowSameLine(checkboxWidth("power flow"));
    checkbox("power flow", &showPowerSlice_);
    if (rec_.currentH) {
      flowSameLine(checkboxWidth("surface current"));
      checkbox("surface current", &showCurrentSlice_);
      if (showCurrentSlice_) {
        flowSameLine(checkboxWidth("bottom layer"));
        checkbox("bottom layer", &currentBottom_);
      }
    }
    flowSameLine(px(110));
    ImGui::SetNextItemWidth(fitW(px(160)));
    sliderFloat("Brightness", "##b", &brightness, -2.0f, 2.0f, "brightness %.1f");
  } else {
    coloured(ImGui::GetStyleColorVec4(ImGuiCol_Text),
             strf("%.4g GHz", rec_.phasors->frequencyHz(freq_) * 1e-9));
  }
  scaleFactor_ = std::pow(10.0, -brightness);
  const ImVec2 p = ImGui::GetCursorScreenPos();
  const std::string sliceCaption = strf(
      "%s field between the copper layers, animated. Drag to pan, wheel to zoom, double-click to reset; or "
      "Tab to the picture, then the arrow keys pan, + and - zoom, Home resets. "
      "Colours: see the bar (change them in Settings, View); grey = copper, line = board outline (toggle "
      "\"board outline\").",
      env_.settings.text("field_component").c_str());
  // the caption wraps under the picture, so the picture leaves exactly the room it needs
  const float sliceCaptionH =
      ImGui::CalcTextSize(sliceCaption.c_str(), nullptr, false, w).y + ImGui::GetStyle().ItemSpacing.y;
  sliceRect_ = {p.x, p.y, w, std::max(px(120), ImGui::GetContentRegionAvail().y - sliceCaptionH)};
  if (gTree) {
    gTree->add(
        {.id = controlId(ImGui::GetID("##slice")), // the view below: focus moves to it
         .role = viz::access::Role::Image,
         .name = strf("Field slice: the %s field through the board at %.4g GHz, animated. Positive and "
                      "negative values are drawn in the two colours of the legend, strength as "
                      "brightness. Drag to pan, scroll to zoom; with the keyboard focus here, the arrow "
                      "keys pan, + and - zoom, Home resets.",
                      env_.settings.text("field_component").c_str(), rec_.phasors->frequencyHz(freq_) * 1e-9),
         .x = p.x,
         .y = p.y,
         .w = sliceRect_.w,
         .h = sliceRect_.h,
         .focusable = true});
  }
  // drag to pan, wheel to zoom, double-click to reset
  ImGui::SetNextItemAllowOverlap(); // the legends drawn over the slice must still receive their own clicks
  // a11y: the slice is described in words by its Image node; this only takes the mouse
  ImGui::InvisibleButton("##slice", {std::max(1.0f, sliceRect_.w), std::max(1.0f, sliceRect_.h)});
  serveRequest(controlId(ImGui::GetItemID())); // a screen reader's Focus on the picture
  if (viewOwnsKeys() && sliceMPerPx_ > 0) {    // the keyboard: as a drag of a tenth of the picture, the wheel
    const ImVec2 d = arrowStep(0.1f * sliceRect_.w);
    slicePanU_ -= d.x * sliceMPerPx_;
    slicePanV_ += (viz::rowsDown(rec_.plane) ? -1.0 : 1.0) * d.y * sliceMPerPx_;
    sliceZoom_ = std::clamp(sliceZoom_ * std::pow(1.25, zoomSteps()), 0.5, 40.0);
    if (viewKey(ImGuiKey_Home)) {
      sliceZoom_ = 1;
      slicePanU_ = slicePanV_ = 0;
    }
  }
  {
    ImGuiIO& sio = ImGui::GetIO();
    if (ImGui::IsItemActive() && ImGui::IsMouseDragging(ImGuiMouseButton_Left, 0.0f) && sliceMPerPx_ > 0) {
      slicePanU_ -= sio.MouseDelta.x * sliceMPerPx_;
      // the picture follows the mouse: screen y points down, like v on a plane across z (y) but unlike z
      slicePanV_ += (viz::rowsDown(rec_.plane) ? -1.0 : 1.0) * sio.MouseDelta.y * sliceMPerPx_;
    }
    if (ImGui::IsItemHovered() && sio.MouseWheel != 0)
      sliceZoom_ = std::clamp(sliceZoom_ * std::pow(1.15, sio.MouseWheel), 0.5, 40.0);
    if (ImGui::IsItemHovered() && ImGui::IsMouseDoubleClicked(ImGuiMouseButton_Left)) {
      sliceZoom_ = 1;
      slicePanU_ = slicePanV_ = 0;
    }
  }
  {
    std::string component = env_.settings.text("field_component");
    component[0] = static_cast<char>(std::toupper(static_cast<unsigned char>(component[0])));
    char title[96];
    if (!showFieldSlice_ && showCurrentSlice_ && currentScale_ > 0)
      std::snprintf(title, sizeof title, "Surface current (full colour = %.2g A/m)", currentScale_);
    else if (sliceScale_ > 0)
      std::snprintf(title, sizeof title, "%s field value (full colour = +/-%.2g, solver units)",
                    component.c_str(), sliceScale_);
    else
      std::snprintf(title, sizeof title, "%s field value", component.c_str());
    const bool light = lightSlice_;
    const viz::Rgb neg = fieldColour(light, false), pos = fieldColour(light, true);
    drawColourBar(
        ImGui::GetWindowDrawList(), {sliceRect_.x + 12, sliceRect_.y + sliceRect_.h - 78}, 300, title,
        [light, neg, pos](float t) {
          return light ? viz::divergingLight(2 * t - 1, 0.5f, neg, pos)
                       : viz::divergingDark(2 * t - 1, 0.5f, neg, pos);
        },
        noColourOnly_ ? "− negative" : "negative", "0", noColourOnly_ ? "+ positive" : "positive",
        "legendSlice", legendOpen_[2]);
  }
  if (sliceMPerPx_ > 0) { // scale bar, lower right: a round length in mm about a fifth of the picture wide
    const double mmPerPx = sliceMPerPx_ * 1e3;
    const double mm = viz::niceLength(0.2 * sliceRect_.w * mmPerPx);
    const float len = static_cast<float>(mm / mmPerPx), pad = px(8);
    if (mm > 0 && len > px(20)) {
      const std::string label = strf("%g mm", mm);
      const ImVec2 ts = ImGui::CalcTextSize(label.c_str());
      const float x1 = sliceRect_.x + sliceRect_.w - pad, x0 = x1 - len;
      const float y = sliceRect_.y + sliceRect_.h - pad - ts.y - px(4);
      ImDrawList* dl = ImGui::GetWindowDrawList();
      dl->AddRectFilled({x0 - pad, y - pad}, {x1 + pad, y + ts.y + px(6)}, alpha(pal.plotBg, 200));
      dl->AddLine({x0, y}, {x1, y}, pal.text, 2.0f);
      dl->AddLine({x0, y - px(4)}, {x0, y + px(4)}, pal.text, 2.0f);
      dl->AddLine({x1, y - px(4)}, {x1, y + px(4)}, pal.text, 2.0f);
      dl->AddText({(x0 + x1 - ts.x) / 2, y + px(4)}, pal.text, label.c_str());
      noteText("Scale bar: " + label);
    }
  }
  if (showOutline_ && sliceCrop_[1] > sliceCrop_[0] && snapshot_.outline.size() > 1) {
    const auto& m = prepared_->model;
    ImDrawList* dl = ImGui::GetWindowDrawList();
    dl->PushClipRect({sliceRect_.x, sliceRect_.y}, {sliceRect_.x + sliceRect_.w, sliceRect_.y + sliceRect_.h},
                     true);
    std::vector<ImVec2> pts;
    for (const auto& pt : snapshot_.outline) {
      ImVec2 q;
      sliceToScreen(pt.x - m.originX, pt.y - m.originY, q.x, q.y);
      pts.push_back(q);
    }
    dl->AddPolyline(pts.data(), static_cast<int>(pts.size()), pal.geoOutline, ImDrawFlags_Closed, 2.0f);
    dl->PopClipRect();
  }
  if (showPowerSlice_ && rec_.poyntingH && sliceCrop_[1] > sliceCrop_[0]) {
    // Time-averaged power flow as arrows on a lattice about 18 points apart: direction is the in-plane
    // direction of S, length and opacity follow |S|, full length at the 95th percentile.
    refreshPoynting();
    const double lenU = sliceCrop_[1] - sliceCrop_[0], lenV = sliceCrop_[3] - sliceCrop_[2];
    const double ppm = std::min(sliceRect_.w / lenU, sliceRect_.h / lenV); // for the arrow spacing
    const auto& grid = prepared_->model.grid;
    ImDrawList* pdl = ImGui::GetWindowDrawList();
    pdl->PushClipRect({sliceRect_.x, sliceRect_.y},
                      {sliceRect_.x + sliceRect_.w, sliceRect_.y + sliceRect_.h}, true);
    const float spacing = px(18);
    double lastU = -1e30, lastV = -1e30;
    for (std::size_t b = 0; b < rec_.plane.nv; ++b) {
      const double v = grid.edge(rec_.plane.v, b);
      if (v < sliceCrop_[2] || v > sliceCrop_[3] || (v - lastV) * ppm < spacing)
        continue;
      lastV = v;
      lastU = -1e30;
      for (std::size_t a = 0; a < rec_.plane.nu; ++a) {
        const double u = grid.edge(rec_.plane.u, a);
        if (u < sliceCrop_[0] || u > sliceCrop_[1] || (u - lastU) * ppm < spacing)
          continue;
        const auto& s = poyntingS_[a + rec_.plane.nu * b];
        const double su = s[rec_.plane.u], sw = s[rec_.plane.v];
        const double mag = std::hypot(su, sw) / poyntingScale_;
        if (mag < 0.05)
          continue;
        lastU = u;
        ImVec2 c;
        sliceToScreen(u, v, c.x, c.y);
        const double len = std::min(1.0, mag) * 0.9 * spacing;
        // screen y points down: a v that grows upward (z) flips sign, a v that grows downward (y) does not
        const double swScreen = viz::rowsDown(rec_.plane) ? sw : -sw;
        const ImVec2 dir{static_cast<float>(su / std::hypot(su, sw)),
                         static_cast<float>(swScreen / std::hypot(su, sw))};
        const ImVec2 tip{c.x + dir.x * static_cast<float>(len), c.y + dir.y * static_cast<float>(len)};
        const int a8 = static_cast<int>(110 + 145 * std::min(1.0, mag));
        const ImU32 col = lightSlice_ ? IM_COL32(20, 20, 30, a8) : IM_COL32(255, 255, 255, a8);
        pdl->AddLine(c, tip, col, 1.5f);
        const ImVec2 n{-dir.y, dir.x};
        const float head = std::min(5.0f, static_cast<float>(len) * 0.4f);
        pdl->AddTriangleFilled(
            tip, {tip.x - dir.x * head + n.x * head * 0.5f, tip.y - dir.y * head + n.y * head * 0.5f},
            {tip.x - dir.x * head - n.x * head * 0.5f, tip.y - dir.y * head - n.y * head * 0.5f}, col);
      }
    }
    pdl->PopClipRect();
  }
  if (showCurrentSlice_ && rec_.currentH && sliceCrop_[1] > sliceCrop_[0]) {
    std::size_t layerK = currentBottom_ ? ~std::size_t(0) : 0, lo = ~std::size_t(0);
    for (std::size_t i = 0; i < snapshot_.stackup.size(); ++i)
      if (snapshot_.stackup[i].copper) {
        const std::size_t k = prepared_->model.copperPlaneNode[i];
        layerK = currentBottom_ ? std::min(layerK, k) : std::max(layerK, k);
        lo = std::min(lo, k);
      }
    ImDrawList* dl = ImGui::GetWindowDrawList();
    dl->PushClipRect({sliceRect_.x, sliceRect_.y}, {sliceRect_.x + sliceRect_.w, sliceRect_.y + sliceRect_.h},
                     true);
    drawCurrent(
        dl,
        [&](double gx, double gy, double, ImVec2& out) {
          sliceToScreen(gx, gy, out.x, out.y);
          return true;
        },
        lightSlice_, layerK);
    dl->PopClipRect();
  }
  coloured(ImColor(pal.dim), sliceCaption);
}

void Ui::drawVolumeTab(float w, float /*h*/) {
  const PanelColours panelColours(lightVolume_, dark_);
  if (!rec_.volPhasors) {
    ImGui::TextColored(ImColor(pal.dim), "The 3D volume appears here once the run starts.");
    return;
  }
  if (smallButton(volControlsOpen_ ? "Hide controls" : "Show controls"))
    volControlsOpen_ = !volControlsOpen_;
  ImGui::SameLine();
  if (volControlsOpen_) {
    const int n = static_cast<int>(rec_.volPhasors->frequencies());
    int k = static_cast<int>(freq_);
    ImGui::SetNextItemWidth(fitW(px(220)));
    if (sliderInt("Frequency index", "##vfreq", &k, 0, n - 1, "frequency index %d"))
      freq_ = static_cast<std::size_t>(k);
    ImGui::SameLine();
    coloured(ImGui::GetStyleColorVec4(ImGuiCol_Text),
             strf("%.4g GHz", rec_.volPhasors->frequencyHz(freq_) * 1e-9));
    flowSameLine(checkboxWidth("pause"));
    checkbox("pause", &paused_);
    flowSameLine(px(120));
    animationControl();
    flowSameLine(checkboxWidth("auto-fit"));
    checkbox("auto-fit", &autoFit_);
    flowSameLine(checkboxWidth("copper"));
    checkbox("copper", &showGeometry_);
    flowSameLine(checkboxWidth("field"));
    checkbox("field", &showField3d_);
    if (rec_.currentH) {
      flowSameLine(checkboxWidth("surface current"));
      checkbox("surface current", &showCurrent3d_);
    }
    flowSameLine(checkboxWidth("isosurface"));
    checkbox("isosurface", &showIso_);
    if (showIso_) {
      flowSameLine(px(110));
      ImGui::SetNextItemWidth(fitW(px(120)));
      sliderFloat("Isosurface level", "##iso", &isoLevel_, 0.05f, 2.0f, "level %.2f");
    }
    sameLineIfFits("Export for ParaView");
    if (smallButton("Export for ParaView"))
      exportVolume();
    float b = static_cast<float>(volBrightness_), d = static_cast<float>(density_);
    flowSameLine(px(110));
    ImGui::SetNextItemWidth(fitW(px(140)));
    if (sliderFloat("Brightness", "##vb", &b, -2.0f, 2.0f, "brightness %.1f"))
      volBrightness_ = b;
    flowSameLine(px(110));
    ImGui::SetNextItemWidth(fitW(px(140)));
    if (sliderFloat("Opacity", "##vd", &d, 0.5f, 40.0f, "opacity %.1f"))
      density_ = d;
  } else {
    coloured(ImGui::GetStyleColorVec4(ImGuiCol_Text),
             strf("%.4g GHz", rec_.volPhasors->frequencyHz(freq_) * 1e-9));
  }
  const ImVec2 p = ImGui::GetCursorScreenPos();
  const char* volCaption =
      "Drag to rotate, right-drag (or Shift-drag) to pan, mouse wheel to zoom, double-click to refit; or Tab "
      "to the view, then the arrow keys rotate, Shift+arrows pan, + and - zoom, Home refits. "
      "Brighter and more opaque = stronger field; the faintest level shown is 28 dB below full scale.";
  const float volCaptionH =
      ImGui::CalcTextSize(volCaption, nullptr, false, w).y + ImGui::GetStyle().ItemSpacing.y;
  volRect_ = {p.x, p.y, w, std::max(px(120), ImGui::GetContentRegionAvail().y - volCaptionH), false};
  if (gTree) {
    gTree->add({.id = controlId(ImGui::GetID("##volume")), // the view below: focus moves to it
                .role = viz::access::Role::Image,
                .name = strf(
                    "3D volume: the field around the board at %.4g GHz, animated. Brighter and more "
                    "opaque is stronger. Drag to rotate, right-drag or Shift-drag to pan, scroll to "
                    "zoom, double-click to refit; with the keyboard focus here, the arrow keys rotate, "
                    "Shift+arrows pan, + and - zoom, Home refits. The axis triad in the top-left corner (or "
                    "keys 1 to 6, 0 for isometric) snaps to the +X, -X, +Y, -Y, +Z, -Z and isometric views.",
                    rec_.volPhasors->frequencyHz(freq_) * 1e-9),
                .x = p.x,
                .y = p.y,
                .w = volRect_.w,
                .h = volRect_.h,
                .focusable = true});
  }
  // drag to rotate; right or middle drag, or Shift+drag, to pan; wheel to zoom; double-click to refit
  ImGui::SetNextItemAllowOverlap(); // the legends, the axis triad and the controls drawn over the view must
                                    // still receive their own clicks
  // a11y: the 3D view is described in words by its Image node; this only takes the mouse
  ImGui::InvisibleButton("##volume", {std::max(1.0f, volRect_.w), std::max(1.0f, volRect_.h)},
                         ImGuiButtonFlags_MouseButtonLeft | ImGuiButtonFlags_MouseButtonRight |
                             ImGuiButtonFlags_MouseButtonMiddle);
  serveRequest(controlId(ImGui::GetItemID())); // a screen reader's Focus on the view
  ImGuiIO& io = ImGui::GetIO();
  if (viewOwnsKeys()) { // the keyboard: arrows turn 15 degrees, Shift+arrows pan a tenth, +/- zoom, Home
                        // refits
    if (io.KeyShift) {
      const ImVec2 d = arrowStep(0.1f * volRect_.w);
      if (d.x != 0 || d.y != 0) {
        viz::panCamera(rec_.dv, cam_, d.x, d.y, volRect_.h);
        autoFit_ = false;
      }
    } else {
      const ImVec2 d = arrowStep(1.0f); // one step each way
      if (d.x != 0 || d.y != 0) {
        constexpr double turn = 15.0 * std::numbers::pi / 180.0;
        cam_.azimuth += turn * d.x;
        cam_.elevation = std::clamp(cam_.elevation + turn * d.y, -viz::kMaxElevation, viz::kMaxElevation);
        viewGoal_.reset();
        autoFit_ = false;
      }
    }
    if (const int z = zoomSteps(); z != 0) {
      cam_.distance = std::clamp(cam_.distance * std::pow(0.8, z), 0.25, 6.0);
      autoFit_ = false;
    }
    if (viewKey(ImGuiKey_Home))
      autoFit_ = true;
  }
  if (ImGui::IsItemActive()) {
    const bool pan = ImGui::IsMouseDragging(ImGuiMouseButton_Right, 0.0f) ||
                     ImGui::IsMouseDragging(ImGuiMouseButton_Middle, 0.0f) ||
                     (io.KeyShift && ImGui::IsMouseDragging(ImGuiMouseButton_Left, 0.0f));
    if (pan) {
      viz::panCamera(rec_.dv, cam_, io.MouseDelta.x, io.MouseDelta.y, volRect_.h);
      volRect_.dragging = true;
      autoFit_ = false;
    } else if (ImGui::IsMouseDragging(ImGuiMouseButton_Left, 0.0f)) {
      cam_.azimuth -= 0.008 * io.MouseDelta.x;
      cam_.elevation =
          std::clamp(cam_.elevation + 0.008 * io.MouseDelta.y, -viz::kMaxElevation, viz::kMaxElevation);
      viewGoal_.reset(); // the user took over from any glide
      volRect_.dragging = true;
      autoFit_ = false; // the user took the camera
    }
  }
  if (ImGui::IsItemHovered() && ImGui::IsMouseDoubleClicked(ImGuiMouseButton_Left))
    autoFit_ = true; // back to the framed view
  if (ImGui::IsItemHovered() && io.MouseWheel != 0) {
    cam_.distance = std::clamp(cam_.distance * std::pow(0.9, io.MouseWheel), 0.25, 6.0);
    autoFit_ = false;
  }
  // Axis triad: six labelled ends that snap the camera to the +/-X, +/-Y, +/-Z views, plus an isometric
  // button. The keys 1-6 and 0 do the same when no text field has focus.
  {
    const float arm = px(34), r = px(10);
    const ImVec2 centre{volRect_.x + arm + r + px(8), volRect_.y + arm + r + px(8)};
    ImDrawList* tdl = ImGui::GetWindowDrawList();
    auto ends = viz::axisTriad(cam_.azimuth, cam_.elevation);
    std::sort(ends.begin(), ends.end(), [](const auto& a, const auto& b) { return a.depth < b.depth; });
    const ImVec2 saved = ImGui::GetCursorScreenPos();
    for (const viz::AxisEnd& e : ends) { // far ends first so near ones sit on top
      const ImVec2 q{centre.x + static_cast<float>(e.x) * arm, centre.y + static_cast<float>(e.y) * arm};
      const char axisName[2] = {e.axis, 0};
      const ImU32 base = e.axis == 'X' ? pal.geoPort : e.axis == 'Y' ? pal.geoTop : pal.geoVia;
      const float fade = e.depth > 0 ? 1.0f : 0.55f;
      tdl->AddLine(centre, q, alpha(base, static_cast<int>(200 * fade)), e.plus ? 2.0f : 1.0f);
      ImGui::SetCursorScreenPos({q.x - r, q.y - r});
      const std::string id = std::string("##view") + viz::stdViewName(e.view);
      const bool hit = ImGui::InvisibleButton(id.c_str(), {2 * r, 2 * r});
      note(viz::access::Role::Button, strf("View from %s", viz::stdViewName(e.view)), "",
           "Snap the camera to look at the board from this side");
      const bool hot = ImGui::IsItemHovered();
      if (hot)
        ImGui::SetTooltip("View from %s (key %d)", viz::stdViewName(e.view), static_cast<int>(e.view) + 1);
      tdl->AddCircleFilled(q, r, alpha(base, static_cast<int>((e.plus ? 235 : 70) * fade)));
      if (hot || ImGui::IsItemFocused())
        tdl->AddCircle(q, r + 1.5f, pal.text, 0, 1.5f);
      if (e.plus || hot) {
        const std::string label = e.plus ? std::string(axisName) : std::string("-") + axisName;
        const ImVec2 ts = ImGui::CalcTextSize(label.c_str());
        tdl->AddText({q.x - ts.x / 2, q.y - ts.y / 2}, pal.legendText, label.c_str());
      }
      if (hit)
        viewGoal_ = viz::stdViewPose(e.view);
    }
    ImGui::SetCursorScreenPos({centre.x - arm - r, centre.y + arm + r + px(2)});
    if (smallButton("Iso", "Isometric view"))
      viewGoal_ = viz::stdViewPose(viz::StdView::Isometric);
    ImGui::SetCursorScreenPos(saved);
    if (!ImGui::GetIO().WantTextInput && ImGui::IsWindowFocused(ImGuiFocusedFlags_RootAndChildWindows)) {
      const viz::StdView keyed[6] = {viz::StdView::PlusX,  viz::StdView::MinusX, viz::StdView::PlusY,
                                     viz::StdView::MinusY, viz::StdView::PlusZ,  viz::StdView::MinusZ};
      for (int k = 0; k < 6; ++k)
        if (ImGui::IsKeyPressed(static_cast<ImGuiKey>(ImGuiKey_1 + k), false))
          viewGoal_ = viz::stdViewPose(keyed[k]);
      if (ImGui::IsKeyPressed(ImGuiKey_0, false))
        viewGoal_ = viz::stdViewPose(viz::StdView::Isometric);
    }
    if (viewGoal_) {
      autoFit_ = false;
      const viz::Pose next =
          viz::easePose({cam_.azimuth, cam_.elevation}, *viewGoal_, reduceMotion_ ? 1.0 : 0.25);
      cam_.azimuth = next.azimuth;
      cam_.elevation = next.elevation;
      if (std::abs(next.azimuth - viewGoal_->azimuth) < 1e-4 &&
          std::abs(next.elevation - viewGoal_->elevation) < 1e-4)
        viewGoal_.reset();
    }
  }
  // outline of the board on its copper plane and of the displayed box, projected with the same camera
  ImDrawList* dl = ImGui::GetWindowDrawList();
  const float sc = ImGui::GetIO().DisplayFramebufferScale.x;
  const auto& m = prepared_->model;
  auto line3 = [&](std::array<double, 3> a, std::array<double, 3> bpt, ImU32 col) {
    float ax, ay, bx, by;
    const auto w1 = static_cast<std::uint32_t>(std::max(1.0f, volRect_.w * sc)),
               h1 = static_cast<std::uint32_t>(std::max(1.0f, volRect_.h * sc));
    if (viz::projectPoint(rec_.dv, cam_, w1, h1, a, ax, ay) &&
        viz::projectPoint(rec_.dv, cam_, w1, h1, bpt, bx, by))
      dl->AddLine({volRect_.x + ax / sc, volRect_.y + ay / sc}, {volRect_.x + bx / sc, volRect_.y + by / sc},
                  col, 1.0f);
  };
  const std::array<double, 3> lo = rec_.dv.origin, hi = {rec_.dv.origin[0] + rec_.dv.extent[0],
                                                         rec_.dv.origin[1] + rec_.dv.extent[1],
                                                         rec_.dv.origin[2] + rec_.dv.extent[2]};
  for (int i = 0; i < 8; ++i)
    for (int a = 0; a < 3; ++a)
      if (!(i >> a & 1)) {
        std::array<double, 3> p0, p1;
        for (int c = 0; c < 3; ++c)
          p0[c] = p1[c] = (i >> c & 1) ? hi[c] : lo[c];
        p1[a] = hi[a];
        line3(p0, p1, pal.geoBox);
      }
  if (showIso_) {
    // The surface where the field magnitude equals the level: translucent triangles with a faint outline, the
    // same camera as everything else (no depth sort: the fill is translucent, so order does not matter much).
    refreshIsosurface();
    const auto w1 = static_cast<std::uint32_t>(std::max(1.0f, volRect_.w * sc)),
               h1 = static_cast<std::uint32_t>(std::max(1.0f, volRect_.h * sc));
    const viz::Rgb col = fieldColour(lightVolume_, true);
    const std::size_t stride =
        std::max<std::size_t>(1, isoMesh_.size() / 40000); // keep the frame time bounded
    for (std::size_t n = 0; n < isoMesh_.size(); n += stride) {
      ImVec2 q[3];
      bool ok = true;
      for (int v = 0; v < 3 && ok; ++v) {
        float qx, qy;
        const auto& vertex = isoMesh_[n].v[static_cast<std::size_t>(v)];
        ok = viz::projectPoint(rec_.dv, cam_, w1, h1, {vertex[0], vertex[1], vertex[2]}, qx, qy);
        q[v] = {volRect_.x + qx / sc, volRect_.y + qy / sc};
      }
      if (!ok)
        continue;
      dl->AddTriangleFilled(q[0], q[1], q[2], IM_COL32(col.r, col.g, col.b, 55));
      dl->AddTriangle(q[0], q[1], q[2], IM_COL32(col.r, col.g, col.b, 110), 1.0f);
    }
  }
  if (showCurrent3d_ && rec_.currentH) {
    const auto w1 = static_cast<std::uint32_t>(std::max(1.0f, volRect_.w * sc)),
               h1 = static_cast<std::uint32_t>(std::max(1.0f, volRect_.h * sc));
    drawCurrent(
        dl,
        [&](double gx, double gy, double gz, ImVec2& out) {
          float qx, qy;
          if (gx < rec_.dv.origin[0] || gx > rec_.dv.origin[0] + rec_.dv.extent[0] ||
              gy < rec_.dv.origin[1] || gy > rec_.dv.origin[1] + rec_.dv.extent[1] ||
              !viz::projectPoint(rec_.dv, cam_, w1, h1, {gx, gy, gz}, qx, qy))
            return false;
          out = {volRect_.x + qx / sc, volRect_.y + qy / sc};
          return true;
        },
        lightVolume_, static_cast<std::size_t>(-1));
  }
  if (showGeometry_) {
    // Copper, vias, the port and the board's thickness, drawn over the volume with the same camera (no depth
    // ordering against the field: the fills are translucent and big pours are outlined only).
    auto z0 = [&](const std::string& layerName) {
      for (std::size_t i = 0; i < snapshot_.stackup.size(); ++i)
        if (snapshot_.stackup[i].copper && snapshot_.stackup[i].name == layerName)
          return m.grid.edge(fdtd::Z, m.copperPlaneNode[i]);
      return 0.0;
    };
    double zTop = -1e9, zBottom = 1e9;
    for (std::size_t i = 0; i < snapshot_.stackup.size(); ++i)
      if (snapshot_.stackup[i].copper) {
        zTop = std::max(zTop, m.grid.edge(fdtd::Z, m.copperPlaneNode[i]));
        zBottom = std::min(zBottom, m.grid.edge(fdtd::Z, m.copperPlaneNode[i]));
      }
    const std::string topName = snapshot_.stackup.empty() ? "" : snapshot_.stackup.front().name;
    auto project = [&](double x, double y, double z, ImVec2& out) {
      float px, py;
      const auto w1 = static_cast<std::uint32_t>(std::max(1.0f, volRect_.w * sc)),
                 h1 = static_cast<std::uint32_t>(std::max(1.0f, volRect_.h * sc));
      if (!viz::projectPoint(rec_.dv, cam_, w1, h1, {x - m.originX, y - m.originY, z}, px, py))
        return false;
      out = {volRect_.x + px / sc, volRect_.y + py / sc};
      return true;
    };
    auto ring = [&](const std::vector<board::Point>& pts, double z, ImU32 line, ImU32 fill, bool filled) {
      std::vector<ImVec2> v;
      for (const auto& pt : pts) {
        ImVec2 q;
        if (!project(pt.x, pt.y, z, q))
          return;
        v.push_back(q);
      }
      if (filled && v.size() >= 3) {
        std::vector<std::array<double, 2>> flat;
        for (const ImVec2& q : v)
          flat.push_back({q.x, q.y});
        for (const auto& t : viz::triangulate(flat))
          dl->AddTriangleFilled(v[t[0]], v[t[1]], v[t[2]], fill);
      }
      dl->AddPolyline(v.data(), static_cast<int>(v.size()), line, ImDrawFlags_Closed, 1.3f);
    };
    // board body: outline at the top and bottom copper planes and the edges between them
    for (double z : {zBottom, zTop})
      ring(snapshot_.outline, z, pal.geoOutline, 0, false);
    for (const auto& pt : snapshot_.outline) {
      ImVec2 a, b;
      if (project(pt.x, pt.y, zBottom, a) && project(pt.x, pt.y, zTop, b))
        dl->AddLine(a, b, alpha(pal.geoOutline, 200), 1.0f);
    }
    // copper
    double bx0 = 1e9, bx1 = -1e9, by0 = 1e9, by1 = -1e9;
    for (const auto& pt : snapshot_.outline) {
      bx0 = std::min(bx0, pt.x);
      bx1 = std::max(bx1, pt.x);
      by0 = std::min(by0, pt.y);
      by1 = std::max(by1, pt.y);
    }
    const double boardArea = std::max((bx1 - bx0) * (by1 - by0), 1e-12);
    for (const auto& c : snapshot_.copper) {
      if (!env_.selection.includes(c.owner))
        continue;
      double x0 = 1e9, x1 = -1e9, y0 = 1e9, y1 = -1e9;
      for (const auto& pt : c.outer) {
        x0 = std::min(x0, pt.x);
        x1 = std::max(x1, pt.x);
        y0 = std::min(y0, pt.y);
        y1 = std::max(y1, pt.y);
      }
      const bool top = c.layer == topName, pour = (x1 - x0) * (y1 - y0) > 0.3 * boardArea;
      const ImU32 line = top ? pal.geoTop : alpha(pal.geoOther, 230);
      const ImU32 fill = top ? alpha(pal.geoTop, 90) : alpha(pal.geoOther, 50);
      ring(c.outer, z0(c.layer), line, fill, !pour);
    }
    for (const auto& v : snapshot_.vias) {
      ImVec2 a, b;
      if (project(v.x, v.y, zBottom, a) && project(v.x, v.y, zTop, b)) {
        dl->AddLine(a, b, alpha(pal.geoVia, 200), 1.5f);
        dl->AddCircleFilled(b, 2.0f, pal.geoVia, 8);
      }
    }
    for (const auto& pd : snapshot_.ports) {
      ImVec2 a, b;
      const bool vertical = !pd.layerB.empty();
      const double za = z0(pd.layer), zb2 = vertical ? z0(pd.layerB) : za;
      if (project(pd.a.x, pd.a.y, za, a) &&
          project(vertical ? pd.a.x : pd.b.x, vertical ? pd.a.y : pd.b.y, zb2, b)) {
        dl->AddLine(a, b, pal.geoPort, 3.0f);
        dl->AddCircleFilled(a, 5.0f, pal.geoPort, 12);
        dl->AddText({a.x + 8, a.y - 16}, pal.geoPortText, (std::string("port ") + pd.name).c_str());
      }
    }
  }
  {
    // Field legend (top right): sign by hue, strength by brightness and opacity, down to the faintest level
    // shown.
    const float barW = 230, x = volRect_.x + volRect_.w - barW - 24;
    const bool lightView = lightVolume_;
    const viz::Rgb dn = fieldColour(lightView, false), dp = fieldColour(lightView, true); // the theme's pair
    if (const auto lut = volumeLut(); !lut.empty()) {
      drawColourBar(
          dl, {x, volRect_.y + 8}, barW,
          ("Field magnitude, " + env_.settings.text("volume_colour_map")).c_str(),
          [lut](float t) {
            const float xx = std::clamp(t, 0.0f, 1.0f) * static_cast<float>(lut.size() - 1);
            return lut[static_cast<std::size_t>(std::lround(xx))];
          },
          "faint", "", "strong", "legendVolPos", legendOpen_[3]);
    } else {
      drawColourBar(
          dl, {x, volRect_.y + 8}, barW, "Positive field",
          [dn, dp, lightView](float t) {
            return lightView ? viz::volumeLight(t, dn, dp) : viz::luminous(t, dn, dp);
          },
          "faint", "", "strong", "legendVolPos", legendOpen_[3]);
      drawColourBar(
          dl,
          {x, volRect_.y + 8 +
                  (legendOpen_[3] ? ImGui::GetTextLineHeightWithSpacing() * 2 + 52
                                  : ImGui::GetTextLineHeightWithSpacing() + 12)},
          barW, "Negative field",
          [dn, dp, lightView](float t) {
            return lightView ? viz::volumeLight(-t, dn, dp) : viz::luminous(-t, dn, dp);
          },
          "faint", "", "strong", "legendVolNeg", legendOpen_[3]);
    }
    if (showGeometry_) {
      std::vector<LegendItem> items = {
          {LegendItem::Line, panelColours.saved.geoTop, "top copper"},
          {LegendItem::Line, panelColours.saved.geoOther, "bottom copper"},
          {LegendItem::Dot, panelColours.saved.geoVia, "via"},
          {LegendItem::Dot, panelColours.saved.geoPort, "port"},
          {LegendItem::Line, panelColours.saved.geoOutline, "board (outline and thickness)"}};
      if (showCurrent3d_ && currentScale_ > 0)
        items.push_back({LegendItem::Line, panelColours.saved.geoTop,
                         strf("surface current: field colours, full = %.2g A/m", currentScale_)});
      const float height = 16 + ImGui::GetTextLineHeightWithSpacing() * static_cast<float>(items.size() + 1);
      drawLegend(dl,
                 {volRect_.x + 8, volRect_.y + volRect_.h -
                                      (legendOpen_[4] ? height : ImGui::GetTextLineHeightWithSpacing() + 8) -
                                      8},
                 "Board", items, "legendVolBoard", legendOpen_[4]);
    }
  }
  ImGui::PushStyleColor(ImGuiCol_Text, pal.dim);
  wrapped(volCaption);
  ImGui::PopStyleColor();
}

void Ui::drawStatusBar() {
  if (button(settingsOpen_ ? "<< Hide settings" : "Settings >>"))
    settingsOpen_ = !settingsOpen_;
  ImGui::SameLine();
  if (screen_ == Screen::Preview) {
    std::string reason = blockedReason();
    if (reason.empty() && gateWaiting())
      reason = "Waiting for KiCad's checks of the board.";
    ImGui::BeginDisabled(!reason.empty());
    // Where the run goes: this GPU (default) or the farm. Shown only when the client role is on; the
    // choice is kept in the farm folder, never in the board's sidecar file.
    if (!runOnLoaded_) {
      runOn_ = farm::loadRunOn();
      runOnLoaded_ = true;
    }
    if (now_ - clientCheckedAt_ > 2.0) {
      clientCheckedAt_ = now_;
      clientOn_ = farm::clientEnabled();
    }
    const bool toFarm = clientOn_ && (runOn_ == "farm" || runOn_ == "farm-cpu");
    if (button(toFarm ? "Run on the farm" : "Run simulation", ImVec2(px(180), 0))) {
      if (toFarm)
        startFarmRun();
      else
        start();
    }
    ImGui::EndDisabled();
    if (clientOn_) {
      ImGui::BeginDisabled(gateWaiting()); // what waits goes where it was asked to go
      sameLineIfFits("Run on: This GPU");
      ImGui::SetNextItemWidth(fitW(px(170)));
      const char* current = runOn_ == "farm"       ? "Run on: the farm"
                            : runOn_ == "farm-cpu" ? "Run on: farm CPU"
                                                   : "Run on: This GPU";
      const bool runOnOpen = ImGui::BeginCombo("##runon", current);
      note(viz::access::Role::ComboBox, "Where the run goes",
           runOn_ == "farm"       ? "the farm"
           : runOn_ == "farm-cpu" ? "a farm CPU"
                                  : "this GPU",
           "Choose whether Run solves on this machine's GPU, sends the run to the job farm, or sends it to a "
           "farm worker's CPU.");
      if (runOnOpen) {
        for (const char* option : {"gpu", "farm", "farm-cpu"}) {
          const std::string o = option;
          const std::string label = o == "farm"       ? "The farm (any available device)"
                                    : o == "farm-cpu" ? "The farm, on a CPU (slower; keeps the GPUs free)"
                                                      : "This GPU";
          if (selectable(label, runOn_ == option)) {
            runOn_ = option;
            farm::saveRunOn(runOn_);
          }
        }
        ImGui::EndCombo();
      }
      ImGui::EndDisabled();
    }
    sameLineIfFits("Open run...");
    if (button("Open run..."))
      openRunPopup_ = true;
    drawGateWait();
    const char* status = reason.empty() ? "Ready." : reason.c_str();
    // Beside the buttons only if a fair part of it fits there: what is left of a full line would wrap it into
    // a column of single words.
    if (fitsOnLine(std::min(ImGui::CalcTextSize(status).x, px(200))))
      ImGui::SameLine();
    ImGui::PushTextWrapPos(0.0f);
    ImGui::TextColored(ImColor(reason.empty() ? pal.good : pal.warn), "%s", status);
    ImGui::PopTextWrapPos();
    noteStatus(reason.empty() ? "Ready." : reason, "run status");
  } else if (screen_ == Screen::Running) {
    const double elapsed =
        std::chrono::duration<double>(std::chrono::steady_clock::now() - runStart_).count();
    const double frac =
        std::min(0.99, progress_.load()); // the run's own: it knows how far the signal has fallen
    if (button("Stop", ImVec2(px(100), 0)))
      stop_ = true;
    ImGui::SameLine();
    char label[96];
    std::snprintf(label, sizeof label, "step %zu, about %.0f %%", static_cast<std::size_t>(steps_),
                  100 * frac);
    ImGui::ProgressBar(static_cast<float>(frac), ImVec2(px(280), 0), label);
    note(viz::access::Role::ProgressBar, "Simulation progress", label);
    noteStatus(spokenProgress(env_.settings.text("spoken_progress"), frac), "run status");
    ImGui::SameLine();
    char eta[128];
    std::snprintf(eta, sizeof eta, "elapsed %s, about %s left (estimate)", fmtTime(elapsed).c_str(),
                  fmtTime(frac > 0.02 ? elapsed * (1 - frac) / frac : estimate_.seconds).c_str());
    ImGui::TextUnformatted(eta);
    noteText(eta);
  } else {
    std::string runError, runWarning; // copies: the run thread writes them under the lock
    {
      std::scoped_lock lock(mu_);
      runError = runError_;
      runWarning = runWarning_;
    }
    if (!runError.empty()) {
      ImGui::TextColored(ImColor(pal.bad), "The run failed: %s", runError.c_str());
      noteStatus("The run failed: " + runError, "run status", true);
    } else {
      if (farmResult_) {
        ImGui::TextColored(ImColor(pal.good), "Fetched from the farm.");
        noteStatus("Fetched from the farm. Results are in " + runDir_.string(), "run status");
      } else {
        ImGui::TextColored(ImColor(pal.good), "Finished in %s.", fmtTime(runSeconds_).c_str());
        noteStatus("Finished in " + fmtTime(runSeconds_) + ". Results are in " + runDir_.string(),
                   "run status");
      }
      if (!runWarning.empty())
        coloured(ImColor(pal.warn), runWarning);
      coloured(ImColor(pal.accent), "Results: " + runDir_.string());
    }
    if (button("Open results folder"))
      app::openFolder(runDir_);
    sameLineIfFits("Copy path");
    if (button("Copy path"))
      ImGui::SetClipboardText(runDir_.string().c_str());
    sameLineIfFits("Open run...");
    if (button("Open run..."))
      openRunPopup_ = true;
    sameLineIfFits("Adjust settings and run again");
    if (button("Adjust settings and run again")) {
      farmResult_ = false;
      if (worker_.joinable())
        worker_.join();
      screen_ = Screen::Preview;
      dirty_ = true;
      lastEdit_ = -1;
    }
    if (gateWaiting()) { // a sweep asked for from here
      drawGateWait();
      coloured(ImColor(pal.warn), "Waiting for KiCad's checks of the board.");
    }
  }
  drawCardAlarms();
}

// See the header. Each alarm's text comes from app::cardGuardText, the one the headless run prints, so every
// path tells the person to switch the enclosure off and check the power plug.
void Ui::drawCardAlarms() {
  std::vector<sim::DeviceAlarm> alarms; // a copy: the run thread adds to them under the lock
  {
    std::scoped_lock lock(mu_);
    alarms = cardAlarms_;
  }
  for (const auto& a : alarms) { // drawn wrapped, recorded once, as a status line (not also as plain text)
    const std::string text = app::cardGuardText(a);
    ImGui::PushTextWrapPos(0.0f);
    ImGui::TextColored(ImColor(a.stop ? pal.bad : pal.warn), "%s", text.c_str());
    ImGui::PopTextWrapPos();
    noteStatus(text, a.stop ? "card guard stop" : "card guard warning", a.stop);
  }
}

// ---- frame -----------------------------------------------------------------------------------------------

// The Vulkan context the viewer's renderers share (not the solver's: its queue is used by the solver thread).
// Called with feedMutex_ held. Starts the solve on a thread of its own and returns at once. It runs on the
// CPU: on the graded grid the solve takes well under a second, which the GPU's fixed costs (buffers, batched
// sweeps, read-back) do not beat (measured 0.07 s against 0.38 s); the GPU solver stays for large uniform
// grids (fdtd_vk/gpu_line2d.hpp).
void Ui::startFeedSolve(const board::FeedReport& report, const std::string& key) {
  if (feedWorker_.joinable())
    feedWorker_.join(); // the previous one has finished (feedSolveRunning_ is false)
  feedSolveKey_ = key;
  feedSolveRunning_ = true;
  {
    std::scoped_lock lock(feedMutex_); // no other thread runs now (joined above); the lock says so
    feedSolve_ = {};
  }
  feedWorker_ = std::thread([this, report] {
    board::FeedSolve result = board::solveFeed(report);
    std::lock_guard<std::mutex> lock(feedMutex_);
    feedSolve_ = std::move(result);
    feedSolveRunning_ = false;
  });
}

vkcore::Context* Ui::renderContext() {
  if (!backend_.gpu ||
      (headless_ && !adaptive_)) // stills stay on the CPU reference; the benchmark uses the GPU
    return nullptr;
  if (!renderCtx_) {
    try {
      renderCtx_ = std::make_unique<vkcore::Context>();
    } catch (const std::exception& e) {
      std::fprintf(stderr, "3D and slice views on the CPU (no render context: %s)\n", e.what());
      backend_.gpu = false; // do not try again every frame
    }
  }
  return renderCtx_.get();
}

void Ui::frame(double now, std::uint32_t w, std::uint32_t h, std::vector<std::uint8_t>& rgba) {
  using Clock = std::chrono::steady_clock;
  // the drawing gives its threads back to the solve when no 3D view has been drawn on the CPU for 5 s
  // (another tab, the GPU draws it, or a paused view): 5 s, not 1, so a view that redraws only now and then
  // (paused, reduce motion, slow frames) does not take and give back every second (measured flapping,
  // 2026-12-21)
  if (drawShare_ > 0 && (!cpuSolveRunning_.load() || now - lastCpuVolumeAt_ > 5.0)) {
    drawShare_ = 0;
    shareFloor_ = 1; // the view may be smaller or simpler when it comes back
    if (cpuSolveRunning_.load()) {
      drawReserve_ = 0;
      std::fprintf(stderr, "CPU split: the 3D view is not drawn; the solve has all %d threads again\n",
                   core::threadBudget());
    }
  }
  const auto tStart = Clock::now();
  auto ms = [](Clock::time_point a, Clock::time_point b) {
    return std::chrono::duration<double, std::milli>(b - a).count();
  };
  now_ = now;
  syncPreferences();
  pollFarm();
  // Theme: the user's choice, with Auto following the system (checked about once a second: it is cheap but
  // not free).
  if (now - themeCheck_ > 1.0 || themeCheck_ > now) {
    themeCheck_ = now;
    const bool dark =
        viz::useDark(viz::parseThemeMode(env_.settings.text("ui_theme")), viz::systemPrefersDark());
    const viz::SystemAccess sys = viz::systemAccess();
    const bool hc = viz::resolve(viz::parseTri(env_.settings.text("high_contrast")), sys.highContrast);
    const bool motion = viz::resolve(viz::parseTri(env_.settings.text("reduce_motion")), sys.reduceMotion);
    if (motion && !reduceMotion_)
      paused_ = true; // reduce motion: start still; the user can press play
    reduceMotion_ = motion;
    // Keyboard focus ring: ImGui hides it after a mouse click unless asked to keep it (setting "focus_ring").
    ImGui::GetIO().ConfigNavCursorVisibleAlways = env_.settings.text("focus_ring") == "always";
    noColourOnly_ = viz::resolve(viz::parseTri(env_.settings.text("differentiate_without_color")),
                                 sys.differentiateWithoutColor);
    opaquePanels_ =
        hc || viz::resolve(viz::parseTri(env_.settings.text("reduce_transparency")), sys.reduceTransparency);
    const double text = viz::resolveTextScale(env_.settings.text("text_scale"), viz::systemTextScale());
    const std::string mode = fontMode(env_.settings);
    if (std::abs(text - textScale_) > 1e-3 ||
        mode != fontMode_) { // text size or font changed: rebuild the atlas
      textScale_ = text;
      fontMode_ = mode;
      fonts_ =
          buildFonts(ImGui::GetIO(), static_cast<float>(16 * textScale_), env_.pixelScale, mode == "system");
      soft_ = std::make_unique<viz::SoftImGui>(); // reads the new atlas
      if (onFontsChanged_)
        onFontsChanged_();
      themeApplied_ = false;
    }
    if (dark != dark_ || !themeApplied_ || hc != highContrast_) {
      dark_ = dark;
      highContrast_ = hc;
      themeApplied_ = true;
      ImGui::GetStyle() = ImGuiStyle(); // default sizes, then scaled with the text below
      if (dark_)
        ImGui::StyleColorsDark();
      else
        ImGui::StyleColorsLight();
      ImGuiStyle& st = ImGui::GetStyle();
      st.WindowRounding = 0;
      st.FrameRounding = 3;
      st.ItemSpacing = {8, 6};
      if (highContrast_) {
        const ImVec4 fg = dark_ ? ImVec4(1, 1, 1, 1) : ImVec4(0, 0, 0, 1);
        st.Colors[ImGuiCol_Text] = fg;
        st.Colors[ImGuiCol_Border] = fg;
        st.FrameBorderSize = 1;
        st.WindowBorderSize = 1;
      } else {
        st.FrameBorderSize = 0;
        st.WindowBorderSize = 1;
      }
      st.ScaleAllSizes(static_cast<float>(textScale_));
    }
  }
  pal = dark_ ? darkPalette() : lightPalette();
  if (highContrast_)
    pal = highContrast(pal, dark_);
  if (opaquePanels_)
    pal = opaque(pal);
  { // the slice and the 3D view follow the theme unless the user chose a panel in Settings, View
    auto panelLight = [&](const char* key) {
      const std::string v = env_.settings.text(key);
      return v == "follow" ? !dark_ : v == "light";
    };
    lightSlice_ = panelLight("slice_panel");
    lightVolume_ = panelLight("volume_panel");
  }
  ImGuiIO& io = ImGui::GetIO();
  if (headless_)
    io.DeltaTime = 1.0f / 60;
  if (finished_ && screen_ == Screen::Running) {
    if (worker_.joinable())
      worker_.join();
    screen_ = Screen::Done;
  }
  refreshPrepared(now);
  if (screen_ != Screen::Preview && rec_.phasors && !paused_)
    phase_ += 2 * 3.14159265358979 * animCyclesPerSecond_ * std::max(0.0, now - lastFrame_);
  lastFrame_ = now;
  // Jump to the best match once a result exists. The run thread replaces result_ under the lock at the end of
  // a run, so the check reads it under the lock too (it read it bare until 2026-12-20: a data race, found by
  // the lock annotations).
  fdtd::SParam1 shown;
  if (screen_ != Screen::Preview && !jumped_) {
    std::scoped_lock lock(mu_);
    shown = result_.s;
  }
  if (!shown.s11.empty() && rec_.phasors) {
    jumped_ = true;
    std::size_t best = 0;
    for (std::size_t i = 1; i < shown.s11.size(); ++i)
      if (std::abs(shown.s11[i]) < std::abs(shown.s11[best]))
        best = i;
    for (std::size_t i = 0; i < rec_.phasors->frequencies(); ++i)
      if (std::abs(rec_.phasors->frequencyHz(i) - shown.frequenciesHz[best]) <
          std::abs(rec_.phasors->frequencyHz(freq_) - shown.frequenciesHz[best]))
        freq_ = i;
  }

  sliceRect_ = {};
  volRect_ = {};
  access_.clear();
  gTree = accessWanted_ ? &access_ : nullptr;
  if (gPressAt && click_.phase == 0) { // a screen reader's press, its control now in view (serveRequest)
    click_ = {gPressAt->x, gPressAt->y, 1};
    gPressAt.reset();
  }
  if (gRequest.id != 0 && ++gRequest.frames > 30)
    gRequest = {};        // its control was not drawn (another tab, a closed section): nothing to press
  if (click_.phase > 0) { // a click asked for by an assistive technology: press, hold a frame, release
    io.AddMousePosEvent(click_.x, click_.y); // every frame: the backend also reports the real pointer
    if (click_.phase == 1)
      io.AddMouseButtonEvent(0, true);
    else if (click_.phase == 3)
      io.AddMouseButtonEvent(0, false);
    click_.phase = click_.phase == 3 ? 0 : click_.phase + 1;
  }
  io.ConfigFlags |= ImGuiConfigFlags_NavEnableKeyboard;
  // Draw lists use 16-bit indices: without this ImGui wraps them past 65535 vertices (a board with hundreds
  // of copper shapes) and triangles attach to the wrong points. SoftImGui honours the vertex offset.
  io.BackendFlags |= ImGuiBackendFlags_RendererHasVtxOffset; // Tab, arrows and Enter operate every control
  ImGui::NewFrame();
  const ImVec2 size = io.DisplaySize;
  // The field images are drawn under the UI layer, so the panels must not paint an opaque background over
  // them (the default window background is ~94 % opaque and made every render look nearly black). The frame
  // is cleared to the panel colour instead.
  ImGui::PushStyleColor(ImGuiCol_WindowBg, ImVec4(0, 0, 0, 0));
  ImGui::PushStyleColor(ImGuiCol_ChildBg, ImVec4(0, 0, 0, 0));
  ImGui::SetNextWindowPos({0, 0});
  ImGui::SetNextWindowSize(size);
  ImGui::Begin("##root", nullptr,
               ImGuiWindowFlags_NoDecoration | ImGuiWindowFlags_NoMove | ImGuiWindowFlags_NoSavedSettings |
                   ImGuiWindowFlags_NoBringToFrontOnFocus);
  if (settingsOpen_) {
    const float leftW = std::min(px(440), size.x * 0.42f);
    ImGui::BeginChild("##left", ImVec2(leftW, 0), ImGuiChildFlags_Borders | ImGuiChildFlags_NavFlattened);
    beginGroup(viz::access::Role::Group, "Settings");
    drawSettings();
    endGroup();
    ImGui::EndChild();
    ImGui::SameLine();
  }
  // Flattened: Tab and the arrow keys cross from one pane to the other. Without it they moved between the
  // panes as two unnamed items, and a pane's controls were reached only by pressing Space on it (2026-12-17).
  ImGui::BeginChild("##right", ImVec2(0, 0), ImGuiChildFlags_NavFlattened);
  beginGroup(viz::access::Role::Group, "Run and results");
  drawStatusBar();
  drawOpenRun();
  pollGate();
  drawGate();
  ImGui::Separator();
  if (gTree) // the tab strip; each tab names it as its parent (tabItem), the selected one's panel follows it
    gTree->add({.role = viz::access::Role::TabList, .name = "Views"});
  gTabList = gTree ? gTree->nodes().back().id : 0;
  if (ImGui::BeginTabBar("##tabs", ImGuiTabBarFlags_FittingPolicyScroll)) {
    if (tabItem("Preview", nullptr, pendingTab_ == "Preview" ? ImGuiTabItemFlags_SetSelected : 0)) {
      drawPreviewTab(ImGui::GetContentRegionAvail().x, ImGui::GetContentRegionAvail().y);
      endTabItem();
    }
    if (tabItem("Antenna", nullptr, pendingTab_ == "Antenna" ? ImGuiTabItemFlags_SetSelected : 0)) {
      drawAntennaTab(ImGui::GetContentRegionAvail().x, ImGui::GetContentRegionAvail().y);
      endTabItem();
    }
    if (tabItem("S11 plot", nullptr, pendingTab_ == "S11 plot" ? ImGuiTabItemFlags_SetSelected : 0)) {
      drawS11Tab(ImGui::GetContentRegionAvail().x, ImGui::GetContentRegionAvail().y);
      endTabItem();
    }
    if (tabItem("Field slice", nullptr, pendingTab_ == "Field slice" ? ImGuiTabItemFlags_SetSelected : 0)) {
      drawSliceTab(ImGui::GetContentRegionAvail().x, ImGui::GetContentRegionAvail().y);
      endTabItem();
    }
    if (tabItem("Far field", nullptr, pendingTab_ == "Far field" ? ImGuiTabItemFlags_SetSelected : 0)) {
      drawFarFieldTab(ImGui::GetContentRegionAvail().x, ImGui::GetContentRegionAvail().y);
      endTabItem();
    }
    if (probeAcc_ &&
        tabItem("Probes", nullptr, pendingTab_ == "Probes" ? ImGuiTabItemFlags_SetSelected : 0)) {
      drawProbesTab(ImGui::GetContentRegionAvail().x, ImGui::GetContentRegionAvail().y);
      endTabItem();
    }
    if (tabItem("3D volume", nullptr, pendingTab_ == "3D volume" ? ImGuiTabItemFlags_SetSelected : 0)) {
      drawVolumeTab(ImGui::GetContentRegionAvail().x, ImGui::GetContentRegionAvail().y);
      endTabItem();
    }
    if (tabItem("Farm", nullptr, pendingTab_ == "Farm" ? ImGuiTabItemFlags_SetSelected : 0)) {
      drawFarmTab(ImGui::GetContentRegionAvail().x, ImGui::GetContentRegionAvail().y);
      endTabItem();
    }
    ImGui::EndTabBar();
    pendingTab_.clear();
  }
  endGroup();
  ImGui::EndChild();
  ImGui::End();
  ImGui::PopStyleColor(2);
  ImGui::Render();

  const auto tLayout = Clock::now();
  const ImDrawData* dd = ImGui::GetDrawData();
  const float scale = dd->FramebufferScale.x;
  rgba.resize(static_cast<std::size_t>(w) * h * 4);
  {
    const std::uint32_t bg = pal.clear[0] | (std::uint32_t(pal.clear[1]) << 8) |
                             (std::uint32_t(pal.clear[2]) << 16) | (255u << 24);
    std::uint32_t* words = reinterpret_cast<std::uint32_t*>(rgba.data());
    std::fill(words, words + static_cast<std::size_t>(w) * h, bg);
  }
  if (sliceRect_.w > 4 && sliceRect_.h > 4 && rec_.phasors) { // the field image sits under the UI layer
    viz::FrameSpec spec;
    spec.lightTheme = lightSlice_;
    spec.negative = fieldColour(lightSlice_, false);
    spec.positive = fieldColour(lightSlice_, true);
    spec.canvasWidth = static_cast<std::uint32_t>(sliceRect_.w * scale);
    spec.canvasHeight = static_cast<std::uint32_t>(sliceRect_.h * scale);
    std::uint32_t fw = 0, fh = 0;
    std::vector<std::uint8_t> rgb;
    {
      std::lock_guard<std::mutex> lock(mu_);
      // view the board and a margin around it, not the whole free-space domain
      const auto& m = prepared_->model;
      double bx0 = 1e9, bx1 = -1e9, by0 = 1e9, by1 = -1e9;
      for (const auto& pt : snapshot_.outline) {
        bx0 = std::min(bx0, pt.x - m.originX);
        bx1 = std::max(bx1, pt.x - m.originX);
        by0 = std::min(by0, pt.y - m.originY);
        by1 = std::max(by1, pt.y - m.originY);
      }
      const double padX = 0.15 * (bx1 - bx0), padY = 0.15 * (by1 - by0);
      spec.cropU0 = std::max(0.0, bx0 - padX);
      spec.cropU1 = std::min(m.grid.length(fdtd::X), bx1 + padX);
      spec.cropV0 = std::max(0.0, by0 - padY);
      spec.cropV1 = std::min(m.grid.length(fdtd::Y), by1 + padY);
      {
        // user zoom and pan about the default view's centre
        const double cu = 0.5 * (spec.cropU0 + spec.cropU1) + slicePanU_,
                     cv = 0.5 * (spec.cropV0 + spec.cropV1) + slicePanV_;
        const double hu = 0.5 * (spec.cropU1 - spec.cropU0) / sliceZoom_,
                     hv = 0.5 * (spec.cropV1 - spec.cropV0) / sliceZoom_;
        spec.cropU0 = cu - hu;
        spec.cropU1 = cu + hu;
        spec.cropV0 = cv - hv;
        spec.cropV1 = cv + hv;
        // metres per logical pixel, for panning (the image is fitted inside the rectangle)
        sliceCrop_ = {spec.cropU0, spec.cropU1, spec.cropV0, spec.cropV1};
        sliceMPerPx_ = std::max(2 * hu / std::max(1.0f, sliceRect_.w), 2 * hv / std::max(1.0f, sliceRect_.h));
      }
      // Colour scale: the 90th percentile of |field| over the visible nodes, so the single cell that carries
      // the port current does not wash out the rest (the few brightest cells saturate instead).
      std::vector<float> mags;
      for (std::size_t b = 0; b < rec_.plane.nv; ++b)
        for (std::size_t a = 0; a < rec_.plane.nu; ++a) {
          const double u = m.grid.edge(rec_.plane.u, a), v = m.grid.edge(rec_.plane.v, b);
          if (u >= spec.cropU0 && u <= spec.cropU1 && v >= spec.cropV0 && v <= spec.cropV1)
            mags.push_back(std::abs(rec_.phasors->phasor(freq_, a + rec_.plane.nu * b)));
        }
      if (!mags.empty()) {
        const std::size_t nth = static_cast<std::size_t>(0.90 * static_cast<double>(mags.size() - 1));
        std::nth_element(mags.begin(), mags.begin() + static_cast<std::ptrdiff_t>(nth), mags.end());
        spec.colourScale = std::max(static_cast<double>(mags[nth]) * scaleFactor_, 1e-30);
        sliceScale_ = spec.colourScale;
      }
      if (headless_) { // a still image should show the field at its strongest moment, not at a zero crossing
        // dominant phase of the visible field: arg(sum X^2)/2, each cell's weight capped at the colour scale
        std::complex<double> sum = 0;
        for (std::size_t b = 0; b < rec_.plane.nv; ++b)
          for (std::size_t a = 0; a < rec_.plane.nu; ++a) {
            const double u = m.grid.edge(rec_.plane.u, a), v = m.grid.edge(rec_.plane.v, b);
            if (u < spec.cropU0 || u > spec.cropU1 || v < spec.cropV0 || v > spec.cropV1)
              continue;
            std::complex<double> x = rec_.phasors->phasor(freq_, a + rec_.plane.nu * b);
            const double mag = std::abs(x);
            if (mag > spec.colourScale)
              x *= spec.colourScale / mag;
            sum += x * x;
          }
        phase_ = -0.5 * std::arg(sum) + shotPhaseRad_.value_or(0.0);
      }
      if (!showFieldSlice_)
        spec.colourScale = 1e30; // field layer off: draws as an empty background
      if (!sliceTried_) {
        sliceTried_ = true;
        if (vkcore::Context* rc = renderContext()) {
          try {
            sliceRenderer_ = std::make_unique<viz::GpuSliceRenderer>(*rc, rec_.plane.nu, rec_.plane.nv);
          } catch (const std::exception& e) {
            std::fprintf(stderr, "slice view on the CPU (GPU renderer not used: %s)\n", e.what());
          }
        }
      }
      if (sliceRenderer_) { // the pixel mapping on the CPU (cheap), the shading on the GPU
        const viz::SliceMap map = viz::makeSliceMap(prepared_->model.grid, rec_.plane, spec);
        fw = map.width;
        fh = map.height;
        sliceRenderer_->setPhasors(rec_.phasors->re(freq_), rec_.phasors->im(freq_), mask_);
        rgb = sliceRenderer_->render(map, spec, phase_);
      } else {
        rgb = viz::renderFrame(prepared_->model.grid, rec_.plane, *rec_.phasors, freq_, phase_, spec, mask_,
                               fw, fh);
      }
    }
    const int ox = static_cast<int>(sliceRect_.x * scale), oy = static_cast<int>(sliceRect_.y * scale);
    for (std::uint32_t y = 0; y < fh && oy + y < h; ++y)
      for (std::uint32_t x = 0; x < fw && ox + x < w; ++x) {
        std::uint8_t* d = &rgba[((oy + y) * w + ox + x) * 4];
        const std::uint8_t* sPx = &rgb[(static_cast<std::size_t>(y) * fw + x) * 3];
        d[0] = sPx[0];
        d[1] = sPx[1];
        d[2] = sPx[2];
      }
  }
  const auto tSlice = Clock::now();
  if (volRect_.w > 4 && volRect_.h > 4 && rec_.volPhasors) { // the volume image sits under the UI layer too
    viz::RenderSpec rs;
    rs.logRangeDb = 28;
    rs.density = density_;
    rs.lightTheme = lightVolume_; // the viewport follows the theme: glow on dark, absorption on light
    rs.negative = fieldColour(lightVolume_, false);
    rs.positive = fieldColour(lightVolume_, true);
    rs.lut = volumeLut(); // magnitude view with a colour table, or empty for the signed two-colour view
    rs.emission = 1.6;
    rs.threshold = 0.08;
    const float scale2 = ImGui::GetIO().DisplayFramebufferScale.x;
    const int ox = static_cast<int>(volRect_.x * scale2), oy = static_cast<int>(volRect_.y * scale2);
    const int ow = static_cast<int>(volRect_.w * scale2), oh = static_cast<int>(volRect_.h * scale2);
    const std::uint64_t version = phasorVersion_.load();
    // Statistics and the camera fit cost several milliseconds: redo them only when the data or the frequency
    // changed (at most four times a second while the run is going).
    if ((statsVersion_ != version || statsFreq_ != freq_) &&
        (screen_ == Screen::Done || statsFreq_ != freq_ || now_ - statsTime_ > 0.25)) {
      std::lock_guard<std::mutex> lock(mu_);
      volMag_.resize(rec_.volPhasors->voxels());
      for (std::size_t v = 0; v < volMag_.size(); ++v)
        volMag_[v] = std::abs(rec_.volPhasors->phasor(freq_, v));
      auto sorted = volMag_;
      // dB scale: full colour at the 92nd percentile (the few strongest cells at the port would otherwise set
      // the scale 30 dB above the lobes), 28 dB of range below it; brightness slides that window
      const std::size_t nth = static_cast<std::size_t>(0.92 * static_cast<double>(sorted.size() - 1));
      std::nth_element(sorted.begin(), sorted.begin() + static_cast<std::ptrdiff_t>(nth), sorted.end());
      volMagScale_ = std::max(static_cast<double>(sorted[nth]), 1e-30);
      fitCam_ = cam_;
      viz::fitCamera(rec_.dv, volMag_, volMagScale_ / std::pow(10.0, volBrightness_), 22, fitCam_);
      if (headless_) { // a still image at the field's dominant phase
        std::complex<double> sum = 0;
        for (std::size_t v = 0; v < rec_.volPhasors->voxels(); ++v) {
          std::complex<double> x = rec_.volPhasors->phasor(freq_, v);
          const double m = std::abs(x);
          if (m > sorted[nth])
            x *= sorted[nth] / m;
          sum += x * x;
        }
        phase_ = -0.5 * std::arg(sum) + shotPhaseRad_.value_or(0.0);
      }
      statsVersion_ = version;
      statsFreq_ = freq_;
      statsTime_ = now_;
    }
    if (autoFit_) { // follow the activity, easing towards it so the view does not jump
      const double ease = reduceMotion_ ? 1.0 : 0.3; // reduce motion: jump straight there
      for (int a = 0; a < 3; ++a)
        cam_.target[a] += ease * (fitCam_.target[a] - cam_.target[a]);
      cam_.distance += ease * (fitCam_.distance - cam_.distance);
    }
    rs.colourScale = showField3d_ ? volMagScale_ / std::pow(10.0, volBrightness_) : 1e30; // off: empty volume
    // Render size: a fraction of the screen rectangle that adapts to the measured cost (target ~20 ms), so
    // the view stays above 24 fps even on a Retina screen. Still images (headless) render at full size.
    const double res = adaptive_ ? volRes_ : 1.0;
    rs.width = std::max<std::uint32_t>(16, static_cast<std::uint32_t>(ow * res));
    rs.height = std::max<std::uint32_t>(16, static_cast<std::uint32_t>(oh * res));
    // A colour-map view animates like the signed one (the colour follows the instantaneous field's size, so
    // it pulses at twice the frequency); paused, or in a still image, it shows the field's peak magnitude
    // |X|. A still at a set phase (--ui-phase) draws the instantaneous size instead.
    const bool staticMag = !rs.lut.empty() && (paused_ || headless_) && !shotPhaseRad_;
    // Reuse the last image if nothing that affects it changed (paused, camera still).
    const std::array<double, 20> key{
        static_cast<double>(freq_),
        staticMag ? 0.0 : phase_,
        cam_.azimuth,
        cam_.elevation,
        cam_.distance,
        cam_.target[0],
        cam_.target[1],
        cam_.target[2],
        volBrightness_,
        density_,
        static_cast<double>(rs.width),
        static_cast<double>(rs.height),
        static_cast<double>(statsVersion_),
        rs.colourScale,
        lightVolume_ ? 0.0 : 1.0,
        static_cast<double>(rs.negative.r << 16 | rs.negative.g << 8 | rs.negative.b),
        static_cast<double>(rs.positive.r << 16 | rs.positive.g << 8 | rs.positive.b),
        static_cast<double>(rs.lut.empty()
                                ? 0
                                : (rs.lut[rs.lut.size() / 2].r << 16 | rs.lut[rs.lut.size() / 2].g << 8 |
                                   rs.lut[rs.lut.size() / 2].b) +
                                      1),
        0,
        0};
    if (key != lastKey_ || volImg_.empty()) {
      const auto tRender = Clock::now();
      if (!renderTried_) {
        renderTried_ = true;
        std::string why;
        if (vkcore::Context* rc = renderContext()) {
          try {
            volRenderer_ = viz::makeVolumeRenderer(rc, rec_.dv, &why);
          } catch (const std::exception& e) {
            why = e.what();
          }
        }
        if (renderCtx_ || !why.empty())
          std::fprintf(stderr, "3D view: %s%s\n", volRenderer_ ? volRenderer_->name().c_str() : "CPU",
                       why.empty() ? "" : (" (GPU renderer not used: " + why + ")").c_str());
        if (volRenderer_ && volRenderer_->name() == "CPU")
          volRenderer_.reset();
      }
      if (volRenderer_) {
        {
          std::lock_guard<std::mutex> lock(mu_);
          if (renderVersion_ != statsVersion_ || renderFreq_ != freq_) { // new phasors: upload once
            volRenderer_->setPhasors(rec_.volPhasors->re(freq_), rec_.volPhasors->im(freq_));
            renderVersion_ = statsVersion_;
            renderFreq_ = freq_;
          }
        }
        volImg_ = volRenderer_->render(cam_, rs, phase_, staticMag);
      } else {
        {
          std::lock_guard<std::mutex> lock(mu_);
          if (!staticMag)
            viz::reconstruct(*rec_.volPhasors, freq_, phase_, volField_);
          else
            volField_ = volMag_; // the magnitude of the phasor: no sign, no phase
        }
        // beside a CPU solve the drawing takes its share of the budget, from the solver, only while it draws
        const bool shared = cpuSolveRunning_.load();
        if (shared && drawShare_ == 0) {
          drawShare_ = settledShare_;
          applyDrawMode(drawMode_);
          shareChangedAt_ = now;
          shareSettledClock_ =
              std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
          shareSamples_ = 0;
          std::fprintf(stderr, "CPU split: the 3D view takes %d thread%s from the solve\n", drawShare_,
                       drawShare_ == 1 ? "" : "s");
        }
        rs.threads = shared ? drawShare_ : 0;
        const auto tCpu = Clock::now();
        volImg_ = viz::renderVolume(rec_.dv, volField_, cam_, rs);
        if (shared) {
          lastCpuVolumeAt_ = now;
          if (adaptive_) { // stills and checks keep the starting share and mode
            adaptDrawShare(now, ms(tCpu, Clock::now()), static_cast<double>(rs.width) * rs.height);
            driveDrawMode();
          }
        }
      }
      volImgW_ = rs.width;
      volImgH_ = rs.height;
      lastKey_ = key;
      if (adaptive_) { // keep the render near 20 ms: time grows with the pixel count, i.e. with res squared
        const double took = ms(tRender, Clock::now());
        volRes_ = std::clamp(volRes_ * std::clamp(std::sqrt(16.0 / std::max(took, 1.0)), 0.8, 1.1), 0.2, 1.0);
      }
    }
    // nearest-neighbour blit of the (possibly smaller) image into the rectangle
    std::vector<std::size_t> srcX(static_cast<std::size_t>(std::max(ow, 0)));
    for (int x = 0; x < ow; ++x)
      srcX[static_cast<std::size_t>(x)] =
          static_cast<std::size_t>(x) * volImgW_ / static_cast<std::size_t>(ow) * 3;
    for (int y = 0; y < oh && oy + y >= 0 && oy + y < static_cast<int>(h); ++y) {
      const std::uint8_t* row =
          &volImg_[static_cast<std::size_t>(y) * volImgH_ / static_cast<std::size_t>(oh) * volImgW_ * 3];
      std::uint8_t* d = &rgba[(static_cast<std::size_t>(oy + y) * w + static_cast<std::size_t>(ox)) * 4];
      for (int x = 0; x < ow && ox + x < static_cast<int>(w); ++x, d += 4) {
        const std::uint8_t* sPx = row + srcX[static_cast<std::size_t>(x)];
        d[0] = sPx[0];
        d[1] = sPx[1];
        d[2] = sPx[2];
      }
    }
  }
  const auto tVolume = Clock::now();
  if (!gpuUi_)
    soft_->render(ImGui::GetDrawData(), rgba.data(), w, h);
  const auto tEnd = Clock::now();
  times_ = {ms(tStart, tLayout), ms(tLayout, tSlice), ms(tSlice, tVolume), ms(tVolume, tEnd),
            ms(tStart, tEnd)};
}

} // namespace ui
