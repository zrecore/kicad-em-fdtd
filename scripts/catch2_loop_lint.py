#!/usr/bin/env python3
"""Fails when a Catch2 section inside a loop would run on the loop's first pass only (docs/lessons.md 64).

Catch2 tells sections (GIVEN, WHEN, THEN, AND_GIVEN, AND_WHEN, AND_THEN, SECTION, DYNAMIC_SECTION, and their
CATCH_-prefixed forms) apart by their name and source line. A section met a second time with the same name at
the same place is the section already run, so it is skipped: in

    for (double dt : {1e-12, 2e-12}) {
      THEN("it is stable") { ... }      // runs for the first dt only
    }

every pass after the first silently checks nothing. The outermost section inside the loop body must therefore
carry the loop's value in its name, e.g. THEN("dt " << dt << ": it is stable"); a section nested inside it is
then on a unique path and may have a fixed name. A varying name on an inner section does not help: the fixed
outer section is complete after the first pass, so the inner ones are never reached again (checked against
Catch2 3.16.1, out/catch2-loops-20261229/mechanism).

The rules, for every loop (for, range-for, while, do; braced or not) that encloses a section:
  * loop: the first section inside the loop's body, on the way down to the section, names one of the loop's
    names. A loop's names are the variables its header declares or changes (the range-for declarator, also
    after an init statement; what a for statement's increment changes, else what its init declares; what a
    while or do condition declares or changes), the variables the body changes with ++, -- or a compound
    assignment, and the values the body declares or assigns from an initializer that uses a loop name
    (transitively); body statements count only
    above the section (a while loop that changes its variable after the section reads as novar). A constant
    in a condition (k < kMax), true and false are not loop names. Float detection reads the declared type
    and the literals: `auto` over a named container and type aliases are not seen as floating-point.
  * novar: a loop with no name at all (while (true), for (;;)) fails, unless the section is suppressed.
  * float: no section name inside a loop passes std::to_string a floating-point loop value (a double or float
    loop variable, or a body value whose type or initializer is floating): it prints 6 fixed decimals, so
    1e-12 and 0 both read 0.000000 and two passes share one name. Stream it instead (<< x).
  * dup: for a range-for over a braced list of number literals, the values as the name prints them must all
    differ: %f for std::to_string(x), %g (the stream default) for << x of a floating value, exact for
    integer literals into a variable that is not floating (a double x over {1000000, 1000001} streams 1e+06
    twice, so it is compared with %g). Streaming a floating value still collides at the 7th significant
    digit (1.0000001 and 1.0000002 both print 1).
  * alias: a #define whose body names a section macro (#define MY_THEN(x) THEN(x)) is a finding, since the
    sections used through it are not judged; suppress it with a reason if it is never used in a loop.
Lambdas are read as if their body were inline (a lambda defined inside a loop and called in it repeats its
sections).

It never passes silently (docs/lessons.md 16): a section the reader did not reach (an unusual function
header), a bracket with no partner or a ')' that closes nothing is a finding of its own (misread, unread); a
run that reads no file, or (the default run) finds no section under a loop, fails; a clean run prints what it
judged. Its count of sections under loops includes nested ones (a THEN inside an in-loop GIVEN counts too).

What it cannot see, and review must:
  * a computed value that repeats (WHEN("k / 2 = " << k / 2) for k = 0, 1) or a list it cannot read;
  * a section in a helper function or a lambda that is called more than once, from a loop or not: the call
    site is not followed (`--list-unchecked` names every section in a helper function or a lambda);
  * code the preprocessor removes is read as if present (both sides of an #ifdef are parsed);
  * a braceless do (do THEN("x") {} while (--n);): its condition is not read, so it reads as novar (loud).
A section the rules cannot judge but that is unique may carry `// catch2-loop-lint: ok <why>` in a comment on
one of its lines; the reason is required, and every suppression is counted in the summary.

  python3 scripts/catch2_loop_lint.py [FILE ...]   (default: every .cpp and .hpp under tests/ and fuzz/);
      exit 1 with one line per finding, else one summary line
  python3 scripts/catch2_loop_lint.py --selftest     the rules on built-in examples, good and bad
  python3 scripts/catch2_loop_lint.py --list-unchecked [FILE ...]   sections in helpers or lambdas
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SECTION_NAMES = ["GIVEN", "WHEN", "THEN", "AND_GIVEN", "AND_WHEN", "AND_THEN", "SECTION", "DYNAMIC_SECTION"]
# the plain macros and the CATCH_-prefixed ones (CATCH_CONFIG_PREFIX_ALL)
SECTIONS = set(_SECTION_NAMES) | {"CATCH_" + n for n in _SECTION_NAMES}
TEST_CASES = {
    "SCENARIO",
    "TEST_CASE",
    "TEMPLATE_TEST_CASE",
    "TEMPLATE_PRODUCT_TEST_CASE",
    "TEST_CASE_METHOD",
    "SCENARIO_METHOD",
    "TEMPLATE_LIST_TEST_CASE",
    "TEMPLATE_TEST_CASE_SIG",
    "METHOD_AS_TEST_CASE",
}
TEST_CASES |= {"CATCH_" + n for n in TEST_CASES}
CONTROL = {"for", "while", "do", "if", "switch", "try", "else", "return"}
# identifiers that carry no per-pass value: the name std::string("...") is still a fixed name
NOT_A_VALUE = {"std", "string", "string_view", "true", "false", "nullptr", "this"}
COMPOUND = {"+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="}
TYPE_END = {">", "&", "*", "&&", "auto"}  # a token that can end a type, before a declared name
SUPPRESS = re.compile(r"catch2-loop-lint:\s*ok\b[ \t:]*(.*)")

TOKEN = re.compile(
    r"""(?P<raw>(?:u8|u|U|L)?R"(?P<delim>[^()\\ \t\n]{0,16})\((?:.|\n)*?\)(?P=delim)")"""
    r"""|(?P<str>(?:u8|u|U|L)?"(?:\\.|[^"\\\n])*")"""
    r"""|(?P<chr>(?:u8|u|U|L)?'(?:\\.|[^'\\\n])*')"""
    r"""|(?P<lc>//[^\n]*)|(?P<bc>/\*(?:.|\n)*?\*/)"""
    r"""|(?P<pp>^[ \t]*\#(?:[^\n\\]|\\.|\\\n)*)"""
    r"""|(?P<id>[A-Za-z_]\w*)|(?P<num>\.?\d(?:[eEpP][+-]|[\w.'])*)"""
    r"""|(?P<op>::|->|<<=|>>=|<<|>>|\+\+|--|&&|\|\||[-+*/%&|^!<>=]=|[^\s])""",
    re.M,
)


class Tok:
    """One token: its text ('""' for any string literal), kind and 1-based line."""

    __slots__ = ("text", "kind", "line")

    def __init__(self, text, kind, line):
        """Stores the token's text, kind ('id', 'num', 'str', 'op', 'eof') and line."""
        self.text, self.kind, self.line = text, kind, line


def tokenize(src: str):
    """(tokens of C++ `src` with a final sentinel, {line: [// comment texts]}, [(line, text) of each #define
    whose body names a section macro]); preprocessor lines are dropped from the tokens."""
    out, comments, aliases, line, pos = [], {}, [], 1, 0
    for m in TOKEN.finditer(src):
        line += src.count("\n", pos, m.start())
        pos = m.start()
        kind = m.lastgroup if m.lastgroup != "delim" else "raw"
        if kind == "lc":
            comments.setdefault(line, []).append(m.group())
        elif kind == "pp":
            words = re.findall(r"[A-Za-z_]\w*", m.group().split("//", 1)[0])
            if words[:1] == ["define"] and set(words[2:]) & SECTIONS:
                aliases.append((line, m.group()))
        elif kind == "bc":
            continue
        elif kind in ("raw", "str", "chr"):
            out.append(Tok('""', "str", line))
        else:
            out.append(Tok(m.group(), kind, line))
    out.append(Tok("<eof>", "eof", line))
    return out, comments, aliases


def is_float_literal(text):
    """Whether number token `text` is a floating-point literal (1.5, 1e-12, .5f; not 0x1e)."""
    return not text.lower().startswith("0x") and ("." in text or "e" in text.lower())


def is_int_literal(text):
    """Whether number token `text` (a sign allowed in front) is an integer literal (7, -3, 0x1e, 1'000u)."""
    return not is_float_literal(text.lstrip("+-"))


def int_value(text):
    """The value of integer literal `text` (sign, digit separators, suffixes and base handled)."""
    t = re.sub(r"[uUlLzZ]+$", "", text.replace("'", ""))
    sign, t = (-1, t[1:]) if t[:1] == "-" else (1, t.lstrip("+"))
    if len(t) > 1 and t[0] == "0" and t[1].isdigit():
        return sign * int(t, 8)
    return sign * int(t, 0)


def literal_value(text):
    """The value of number token `text` (digit separators and suffixes dropped)."""
    return float(re.sub(r"[fFlLuU]+$", "", text.replace("'", "")))


class Loop:
    """A loop around the code being read: its line, the names that change from pass to pass, which of them are
    floating-point, and (a range-for over a list of number literals) its variable and the literals."""

    def __init__(self, line, names, floats, var=None, values=None):
        """`names`, `floats`: sets; `var`, `values`: the range-for variable and literal texts, or None."""
        self.line, self.names, self.floats, self.var, self.values = line, set(names), set(floats), var, values


class Section:
    """A section around the code being read: its line, its name's tokens [a, b) and identifiers."""

    def __init__(self, line, a, b, idents, suppressed):
        """`idents`: identifiers in the name that can carry a value; `suppressed`: a reasoned suppression."""
        self.line, self.a, self.b, self.idents, self.suppressed = line, a, b, idents, suppressed


class Lambda:
    """A lambda body (looked into as if inline)."""


class Function:
    """A function body: a test case (`test` true) or a helper."""

    def __init__(self, test):
        """`test`: the body belongs to SCENARIO, TEST_CASE or the like."""
        self.test = test


class Reader:
    """Reads one file's function bodies statement by statement and records sections a loop repeats."""

    def __init__(self, path, src):
        """Tokenizes `src` (the text of `path`)."""
        self.path = path
        self.toks, self.comments, self.aliases = tokenize(src)
        # the sentinel's index; padding after it lets a lookahead (toks[i + 2]) past an unclosed bracket read
        # 'eof' instead of raising, and every index the reader returns is clamped to it
        self.end = len(self.toks) - 1
        self.toks += [self.toks[-1]] * 8
        self.lines = src.split("\n")
        self.findings, self.unchecked, self.judged = [], [], set()
        self.in_loop = self.suppressed = 0

    def finding(self, line, kind, text):
        """Records one finding of `kind` at `line` (once per line and kind)."""
        if not any(f[0] == line and f[1] == kind for f in self.findings):
            self.findings.append((line, kind, f"{self.path}:{line}: {text}"))

    def misread(self, line, why):
        """Records that the reader lost its place at `line`: what follows may be judged wrongly."""
        self.finding(line, "misread", f"the lint lost its place here ({why}): fix the code or the lint")

    def match(self, i):
        """Index of the bracket closing the one at `i` (( [ {), else the sentinel and a finding."""
        pairs, depth = {"(": ")", "[": "]", "{": "}"}, []
        for j in range(i, len(self.toks)):
            t = self.toks[j]
            if t.text in pairs and t.kind == "op":
                depth.append(pairs[t.text])
            elif t.text in (")", "]", "}") and t.kind == "op":
                if not depth or depth.pop() != t.text:
                    break
                if not depth:
                    return j
        self.misread(self.toks[i].line, f"no partner for this '{self.toks[i].text}'")
        return self.end

    def idents(self, a, b):
        """The identifiers among tokens [a, b) that can carry a value."""
        return {t.text for t in self.toks[a:b] if t.kind == "id" and t.text not in NOT_A_VALUE}

    def parts(self, a, b, sep):
        """Tokens [a, b) split at top-level `sep` tokens, as (start, end) ranges."""
        out, depth, start = [], 0, a
        for j in range(a, b):
            t = self.toks[j].text
            if t in ("(", "[", "{"):
                depth += 1
            elif t in (")", "]", "}"):
                depth -= 1
            elif depth == 0 and t == sep:
                out.append((start, j))
                start = j + 1
        out.append((start, b))
        return out

    def changed(self, a, b, plain):
        """Names that tokens [a, b) change with ++, -- or a compound assignment (and with '=', if `plain`)."""
        out = set()
        for j in range(a, b):
            t = self.toks[j]
            if t.kind != "id":
                continue
            before = self.toks[j - 1].text if j > a else ""
            after = self.toks[j + 1].text if j + 1 < b else ""
            if (
                before in ("++", "--")
                or after in ("++", "--")
                or after in COMPOUND
                or (plain and after == "=")
            ):
                out.add(t.text)
        return out - NOT_A_VALUE

    def declarators(self, a, b):
        """What statement [a, b) declares or assigns: [(names, (init start, end), type tokens)]."""
        out, type_toks = [], []
        for p, q in self.parts(a, b, ","):
            eq = next((k for k in range(p, q) if self.toks[k].text == "=" and self.depth_at(p, k) == 0), None)
            if eq is not None:
                lhs = self.toks[p:eq]
                if lhs and lhs[-1].text == "]":
                    k = max(n for n, t in enumerate(lhs) if t.text == "[")
                    names, typ = {t.text for t in lhs[k:] if t.kind == "id"}, lhs[:k]
                elif lhs and lhs[-1].kind == "id":
                    names, typ = {lhs[-1].text}, lhs[:-1]
                else:
                    continue
                type_toks = typ or type_toks
                out.append((names - NOT_A_VALUE, (eq + 1, q), type_toks))
                continue
            for j in range(p + 2, q):  # Type name{init} or Type name(init)
                if self.toks[j].text in ("{", "(") and self.depth_at(p, j) == 0:
                    name, prev = self.toks[j - 1], self.toks[j - 2]
                    if name.kind == "id" and (prev.kind == "id" or prev.text in TYPE_END):
                        out.append(({name.text} - NOT_A_VALUE, (j + 1, self.match(j)), self.toks[p : j - 1]))
                    break
        return out

    def depth_at(self, a, k):
        """Bracket depth at token `k`, counted from `a`."""
        depth = 0
        for j in range(a, k):
            t = self.toks[j].text
            if t in ("(", "[", "{"):
                depth += 1
            elif t in (")", "]", "}"):
                depth -= 1
        return depth

    def floating(self, type_toks, a, b, floats):
        """Whether a value of type `type_toks` initialized by tokens [a, b) is floating-point."""
        if any(t.text in ("double", "float") for t in type_toks):
            return True
        if type_toks and not any(t.text == "auto" for t in type_toks):
            return False  # declared with another type (int, std::size_t): not floating whatever it holds
        lits = any(t.kind == "num" and is_float_literal(t.text) for t in self.toks[a:b])
        return lits or bool(self.idents(a, b) & floats)

    def header(self, kw, a, b):
        """The Loop of a `kw` (for, while) header, tokens [a, b) inside its parentheses; line set later."""
        semis = self.parts(a, b, ";")
        colon = self.parts(*semis[-1], ":")
        # range-for, also after an init statement (for (auto v = make(); const auto x : v)): the declarator
        if kw == "for" and len(semis) <= 2 and len(colon) == 2:
            (p, q), (r, s) = colon
            decl = self.toks[p:q]
            if any(t.text == "[" for t in decl):  # structured binding: the names in the brackets
                k = next(n for n, t in enumerate(decl) if t.text == "[")
                names, var = {t.text for t in decl[k:] if t.kind == "id"}, None
            else:
                ids = [t.text for t in decl if t.kind == "id"]
                names, var = ({ids[-1]} if ids else set()), (ids[-1] if ids else None)
            values = self.literal_list(r, s)
            floats = set()
            if any(t.text in ("double", "float") for t in decl) or (
                any(t.text == "auto" for t in decl) and values and any(is_float_literal(v) for v in values)
            ):
                floats = set(names)
            return Loop(0, names - NOT_A_VALUE, floats, var, values)
        if len(semis) >= 3:  # for (init; cond; step)
            (ia, ib), (ca, cb), (sa, sb) = semis[:3]
            decls = self.declarators(ia, ib)
            names = self.changed(sa, sb, True) | self.changed(ca, cb, False)
            if not names:  # the increment is in the body: what the init declares
                names = set().union(*(d[0] for d in decls)) if decls else set()
            floats = {n for d in decls for n in d[0] if self.floating(d[2], *d[1], set())}
            return Loop(0, names, floats & names)
        decls = [d for d in self.declarators(a, b) if d[2]]  # while (auto x = next()): x
        names = set().union(*(d[0] for d in decls)) if decls else set()
        names |= self.changed(a, b, False)
        floats = {n for d in decls for n in d[0] if self.floating(d[2], *d[1], set())}
        return Loop(0, names, floats)

    def literal_list(self, a, b):
        """The literal texts of a braced number list filling tokens [a, b) ({1e-12, 0.0, -1e-4}), or None."""
        if not (b - a >= 2 and self.toks[a].text == "{" and self.toks[b - 1].text == "}"):
            return None
        values = []
        for p, q in self.parts(a + 1, b - 1, ","):
            item = [t.text for t in self.toks[p:q]]
            if len(item) == 1 and self.toks[p].kind == "num":
                values.append(item[0])
            elif len(item) == 2 and item[0] in ("-", "+") and self.toks[p + 1].kind == "num":
                values.append(item[0] + item[1])
            else:
                return None
        return values

    def name_format(self, sec, var):
        """How the section's name prints `var`: '%f' (std::to_string(var)), '%g' (<< var) or None."""
        t = [x.text for x in self.toks[sec.a : sec.b]]
        for k in range(len(t)):
            if t[k : k + 4] == ["to_string", "(", var, ")"]:
                return "%f"
            if t[k : k + 2] == ["<<", var] and (k + 2 == len(t) or t[k + 2] == "<<"):
                return "%g"
        return None

    def check(self, sec, stack):
        """Records the findings for `sec`, a section met with `stack` around it."""
        self.judged.add(sec.line)
        in_test = any(isinstance(f, Function) and f.test for f in stack)
        if not in_test or any(isinstance(f, Lambda) for f in stack):
            self.unchecked.append(f"{self.path}:{sec.line}")
        loops = [(k, f) for k, f in enumerate(stack) if isinstance(f, Loop)]
        if not loops:
            return
        self.in_loop += 1
        if sec.suppressed:
            self.suppressed += 1
            return
        code = self.lines[sec.line - 1].strip()[:80]
        reported = False
        for k, f in loops:
            first = next((g for g in stack[k + 1 :] if isinstance(g, Section)), sec)
            if first is not sec:
                continue  # judged when that outer section was met
            if not reported and not f.names:
                reported = True
                self.finding(
                    sec.line,
                    "novar",
                    f"the loop at line {f.line} has no variable the lint can see change from pass to "
                    f"pass, so this section may run on its first pass only (name a per-pass value, or "
                    f"suppress it with a reason): {code}",
                )
            elif not reported and not sec.idents & f.names:
                reported = True
                self.finding(
                    sec.line,
                    "loop",
                    f"this section's name does not carry the value of the loop at line {f.line}, so it runs "
                    f"on that loop's first pass only: {code}",
                )
            if f.values and f.var:
                fmt = self.name_format(sec, f.var)
                # exact only for an integer variable: a double x over {1000000, 1000001} streams 1e+06 twice
                if fmt and f.var not in f.floats and all(is_int_literal(v) for v in f.values):
                    fmt, shown = "exact", [str(int_value(v)) for v in f.values]  # integers print exactly
                else:
                    shown = [fmt % literal_value(v) for v in f.values] if fmt else []
                if len(set(shown)) < len(shown):
                    self.finding(
                        sec.line,
                        "dup",
                        f"two values of the loop at line {f.line} print alike in this name ({fmt}: "
                        f"{', '.join(shown)}), so one pass is skipped: {code}",
                    )
        floats = set().union(*(f.floats for _, f in loops))
        t = self.toks
        for j in range(sec.a, sec.b):
            if (
                t[j].text == "to_string"
                and t[j + 1].text == "("
                and self.idents(j + 2, self.match(j + 1)) & floats
            ):
                self.finding(
                    sec.line,
                    "float",
                    "std::to_string of a floating-point loop value prints 6 fixed decimals (1e-12 and 0 "
                    f"both read 0.000000), so two passes can share a name; stream it (<< x): {code}",
                )
                break

    def block(self, i, stack):
        """Reads statements from `i` (just after '{') to the matching '}'; returns the index after it."""
        start = self.toks[i - 1].line
        while self.toks[i].text != "}" and self.toks[i].kind != "eof":
            i = self.statement(i, stack)
        if self.toks[i].kind == "eof":
            self.misread(start, "this block never closes")
        return min(i + 1, self.end)

    def statement(self, i, stack):
        """Reads one statement starting at `i`; returns the index after it."""
        t = self.toks[i]
        if t.text == "{" and t.kind == "op":
            return self.block(i + 1, stack)
        if t.text in ("for", "while") and self.toks[i + 1].text == "(":
            j = self.match(i + 1)
            loop = self.header(t.text, i + 2, j)
            loop.line = t.line
            return self.statement(min(j + 1, self.end), stack + [loop])
        if t.text == "do":
            body_end = self.match(i + 1) if self.toks[i + 1].text == "{" else i
            names = set()
            if self.toks[body_end + 1].text == "while" and self.toks[body_end + 2].text == "(":
                names = self.changed(body_end + 3, self.match(body_end + 2), False)
            j = self.statement(i + 1, stack + [Loop(t.line, names, set())])
            if self.toks[j].text == "while":
                j = min(self.match(j + 1) + 1, self.end)
            return j + 1 if self.toks[j].text == ";" else j
        if t.text in ("if", "switch"):
            j = i + 1
            if self.toks[j].text == "constexpr":
                j += 1
            j = self.statement(min(self.match(j) + 1, self.end), stack)
            if self.toks[j].text == "else":
                j = self.statement(j + 1, stack)
            return j
        if t.text == "try":
            j = self.statement(i + 1, stack)
            while self.toks[j].text == "catch":
                j = self.statement(min(self.match(j + 1) + 1, self.end), stack)
            return j
        if t.text in SECTIONS and self.toks[i + 1].text == "(":
            j = self.match(i + 1)
            sec = Section(
                t.line, i + 2, j, self.idents(i + 2, j), self.suppression(t.line, self.toks[j].line)
            )
            self.check(sec, stack)
            return self.statement(min(j + 1, self.end), stack + [sec])
        return self.expression(i, stack)

    def suppression(self, first, last):
        """Whether a // comment on lines first..last suppresses the section there (a reason is required)."""
        for line in range(first, last + 1):
            for c in self.comments.get(line, []):
                m = SUPPRESS.search(c)
                if m and m.group(1).strip():
                    return True
                if m:
                    self.finding(first, "reason", "a catch2-loop-lint suppression needs a reason after 'ok'")
        return False

    def expression(self, i, stack):
        """Reads an expression or declaration statement to its ';' (lambda bodies in it read as blocks)."""
        start, depth = i, 0
        while True:
            t = self.toks[i]
            if t.kind == "eof":
                return i
            if depth == 0 and i != start and (t.text in SECTIONS or t.text in CONTROL - {"return"}):
                return i  # a missing ';' (a macro statement): the next statement starts here
            if t.text in ("(", "["):
                depth += 1
            elif t.text in (")", "]"):
                depth -= 1
                if depth < 0:
                    self.misread(t.line, f"a '{t.text}' that closes nothing")
                    depth = 0
            elif t.text == "{":
                prev = self.toks[i - 1].text
                tail = [x.text for x in self.toks[max(start, i - 6) : i]]
                if prev in (")", "]", "mutable", "noexcept") or "->" in tail:
                    i = self.block(i + 1, stack + [Lambda()])
                else:
                    i = self.braced(i + 1, stack)
                continue
            elif t.text == "}":
                return i
            elif t.text == ";" and depth == 0:
                self.note_statement(start, i, stack)
                return i + 1
            i += 1

    def braced(self, i, stack):
        """Reads a braced initializer or local class body from `i` (after '{'); returns the index past '}'."""
        while self.toks[i].text != "}" and self.toks[i].kind != "eof":
            if self.toks[i].text == "{":
                prev = self.toks[i - 1].text
                if prev in (")", "]", "mutable", "noexcept"):
                    i = self.block(i + 1, stack + [Lambda()])
                else:
                    i = self.braced(i + 1, stack)
            elif self.toks[i].text in ("(", "["):
                close = self.match(i)
                i = min(self.expression_inside(i + 1, close, stack) + 1, self.end)
            else:
                i += 1
        return min(i + 1, self.end)

    def expression_inside(self, i, end, stack):
        """Reads tokens [i, end) for lambda bodies; returns `end`."""
        while i < end:
            if self.toks[i].text == "{":
                prev = self.toks[i - 1].text
                tail = [x.text for x in self.toks[max(0, i - 6) : i]]
                if prev in (")", "]", "mutable", "noexcept") or "->" in tail:
                    i = self.block(i + 1, stack + [Lambda()])
                else:
                    i = self.braced(i + 1, stack)
            else:
                i += 1
        return end

    def note_statement(self, a, b, stack):
        """Adds what statement [a, b) changes or derives from a loop name to the nearest loop's names (and its
        floating-point values to the loop's floats), if no section is in between."""
        for f in reversed(stack):
            if isinstance(f, Section):
                return
            if isinstance(f, Loop):
                f.names |= self.changed(a, b, False)
                for names, (ia, ib), typ in self.declarators(a, b):
                    if self.idents(ia, ib) & f.names:
                        f.names |= names
                    if self.floating(typ, ia, ib, f.floats):
                        f.floats |= names
                return

    def top(self, i, end):
        """Reads namespace-level tokens [i, end): function bodies are read as blocks, namespaces recursed."""
        while i < end:
            t = self.toks[i]
            if t.text == "{" and t.kind == "op":
                back = [x.text for x in self.toks[max(0, i - 8) : i]]
                close = self.match(i)
                k = i - 1  # namespace a::b {: walk back over the name to the keyword
                while k > 0 and (self.toks[k].kind == "id" or self.toks[k].text == "::"):
                    if self.toks[k].text == "namespace":
                        break
                    k -= 1
                scope = self.toks[k].text == "namespace" or "extern" in back[-2:]
                record = any(w in back[-4:] for w in ("struct", "class", "union")) and back[-1] != ")"
                if scope or record:  # namespace and class bodies hold more functions
                    self.top(i + 1, close)
                elif "->" in back and ")" in back:  # a trailing return type: auto f() -> int {
                    self.block(i + 1, [Function(False)])
                elif back and back[-1] in ("=", ",", "(", "{", "return"):
                    pass  # an initializer
                elif back and back[-1] not in (")", "const", "override", "noexcept", "final", "mutable"):
                    pass  # an enum body or a braced initializer: no statements
                else:
                    self.block(i + 1, [Function(self.is_test(i))])
                i = close + 1
            else:
                i += 1

    def is_test(self, brace):
        """Whether the body opening at `brace` belongs to a test case macro (SCENARIO, TEST_CASE, ...)."""
        j = brace - 1
        if self.toks[j].text != ")":
            return False
        depth = 0
        while j >= 0:
            t = self.toks[j].text
            if t == ")":
                depth += 1
            elif t == "(":
                depth -= 1
                if depth == 0:
                    return self.toks[j - 1].text in TEST_CASES
            j -= 1
        return False

    def run(self):
        """Reads the whole file; returns self (findings, unchecked sections and counts filled in)."""
        self.top(0, self.end)
        held = [
            t.line
            for k, t in enumerate(self.toks[: self.end])
            if t.kind == "id" and t.text in SECTIONS and self.toks[k + 1].text == "("
        ]
        missed = [line for line in held if line not in self.judged]
        if missed:
            self.finding(
                missed[0],
                "unread",
                f"the lint could not read this section ({len(missed)} in the file): "
                "an unusual function header or unbalanced brackets; fix the lint or the code",
            )
        for line, text in self.aliases:
            m = SUPPRESS.search(text.split("//", 1)[1]) if "//" in text else None
            if m and m.group(1).strip():
                self.suppressed += 1
            elif m:
                self.finding(line, "reason", "a catch2-loop-lint suppression needs a reason after 'ok'")
            else:
                self.finding(
                    line,
                    "alias",
                    "a section macro alias the lint cannot follow: sections used through it are not judged; "
                    "use the section macro itself, or suppress it with a reason",
                )
        self.findings.sort()
        return self


def lint_kinds(path, src):
    """The findings of source `src` (named `path` in the messages) as (line, kind, text)."""
    return Reader(path, src).run().findings


def lint(path, src):
    """([finding texts], [sections in helpers or lambdas]) of source `src` (named `path` in the messages)."""
    r = Reader(path, src).run()
    return [f[2] for f in r.findings], r.unchecked


def lint_files(paths):
    """Lints `paths`: (finding texts, unchecked sections, {files, in_loop, suppressed})."""
    findings, unchecked, counts = [], [], {"files": 0, "in_loop": 0, "suppressed": 0}
    for p in paths:
        rel = p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)
        r = Reader(rel, p.read_text(encoding="utf-8")).run()
        findings += [f[2] for f in r.findings]
        unchecked += r.unchecked
        counts["files"] += 1
        counts["in_loop"] += r.in_loop
        counts["suppressed"] += r.suppressed
    return findings, unchecked, counts


def gate(findings, counts, default_run):
    """Problems that fail a run besides the findings: nothing read, or (default run) no section in a loop."""
    out = list(findings)
    if counts["files"] == 0:
        out.append("catch2_loop_lint: no file was read: a check that analyzed nothing must fail (lessons 16)")
    elif default_run and counts["in_loop"] == 0:
        out.append(
            "catch2_loop_lint: no section under a loop was found in tests/: the reader is broken (lessons 16)"
        )
    return out


# Each example: (source, the (line, kind) findings it must give), lines counted from the string's first line.
EXAMPLES = [
    (  # a fixed THEN in a braced loop
        'SCENARIO("s") {\n  for (const double dt : {1.0, 2.0}) {\n    THEN("it holds") { REQUIRE(dt > 0); }\n'
        "  }\n}\n",
        [(3, "loop")],
    ),
    (  # the loop value in the name: fine, and the sections inside it may have fixed names
        'SCENARIO("s") {\n  for (const double dt : {1.0, 2.0}) {\n    GIVEN("dt " << dt) {\n'
        '      THEN("a") {}\n      THEN("b") {}\n    }\n  }\n}\n',
        [],
    ),
    (  # braceless nested loops, a name with only the inner value (the outer loop repeats it)
        'SCENARIO("s") {\n  for (const double dt : {1.0, 2.0})\n    for (const double ph : {0.0, 0.5}) {\n'
        '      GIVEN("phase " << ph) { THEN("t") {} }\n    }\n}\n',
        [(4, "loop")],
    ),
    (  # braceless nested loops with both values: fine
        'SCENARIO("s") {\n  for (const double dt : {1.0, 2.0})\n    for (const double ph : {0.0, 0.5})\n'
        '      GIVEN("dt " << dt << " phase " << ph) { THEN("t") {} }\n}\n',
        [],
    ),
    (  # a braceless loop whose body is the section itself
        'SCENARIO("s") {\n  for (int k = 0; k < 3; ++k)\n    THEN("fixed") { REQUIRE(k >= 0); }\n}\n',
        [(3, "loop")],
    ),
    (  # a fixed outer section with a varying inner one: still reported (the outer one completes on pass 1)
        'SCENARIO("s") {\n  for (int k = 0; k < 3; ++k) {\n    GIVEN("fixed") {\n'
        '      WHEN("k " << k) { THEN("t") {} }\n    }\n  }\n}\n',
        [(3, "loop")],
    ),
    (  # a section after the loop closed, and a loop inside a section: fine
        'SCENARIO("s") {\n  GIVEN("g") {\n    for (int k = 0; k < 3; ++k) { REQUIRE(k >= 0); }\n'
        '    THEN("after") {}\n  }\n}\n',
        [],
    ),
    (  # a std::string(...) name with literals only is a fixed name; while and do loops are loops too
        'SCENARIO("s") {\n  int n = 0;\n  while (n < 3) {\n    ++n;\n    THEN(std::string("fixed")) {}\n  }\n'
        '  do {\n    WHEN("n is " << n) {}\n    THEN("also fixed") {}\n  } while (--n > 0);\n}\n',
        [(5, "loop"), (9, "loop")],
    ),
    (  # a value declared from the loop variable carries the pass: fine; a suppression with a reason: fine
        'SCENARIO("s") {\n  for (std::size_t k = 0; k < cases.size(); ++k) {\n    const auto& c = cases[k];\n'
        "    GIVEN(c.name) {}\n  }\n  for (const auto& c : cases) {\n"
        '    THEN("t") {} // catch2-loop-lint: ok one case only\n  }\n}\n',
        [],
    ),
    (  # a lambda defined in the loop body and called there: its fixed section is reported
        'SCENARIO("s") {\n  for (const bool b : {false, true}) {\n    const auto f = [&](int x) {\n'
        '      THEN("inside") { REQUIRE(x == 1); }\n    };\n    f(b ? 1 : 1);\n  }\n}\n',
        [(4, "loop")],
    ),
    (  # loops and sections in comments and strings are not code; a structured binding names its parts
        '// for (int k = 0; k < 3; ++k) { THEN("x") {} }\nSCENARIO("s") {\n'
        '  const char* s = "for (;;) { THEN(\\"y\\") {} }";\n'
        '  for (const auto& [name, value] : table) {\n    WHEN(name) { THEN("t") {} }\n  }\n}\n',
        [],
    ),
    (  # a section in a helper function (listed as unchecked), and its loop is still a loop
        "namespace {\nvoid helper(int n) {\n  for (int k = 0; k < n; ++k)\n"
        '    THEN("in a helper") {}\n}\n}\n',
        [(4, "loop")],
    ),
    (  # a constructor's initializer list is not read: the section in its body is a finding of its own
        'struct S {\n  S() : x{1} {\n    THEN("t") {}\n  }\n  int x;\n};\n',
        [(3, "unread")],
    ),
    (  # a function with a trailing return type is read: its loop's fixed section is reported
        'auto helper() -> int {\n  for (int k = 0; k < 2; ++k)\n    THEN("t") {}\n  return 0;\n}\n',
        [(3, "loop")],
    ),
    (  # a REQUIRE with a lambda inside it, then a fixed section after the loop: fine
        'SCENARIO("s") {\n  for (int t = 0; t < 2; ++t) {\n'
        "    REQUIRE(std::all_of(v.begin(), v.end(), [](int h) { return h == 1; }));\n"
        '  }\n  THEN("t") {}\n}\n',
        [],
    ),
    (  # a stray ')' before a loop: the reader says it lost its place (line 1: the body's '{' finds no partner
        # either), then reads the loop
        'SCENARIO("s") {\n  int a = 1);\n  for (int k = 0; k < 2; ++k) {\n    THEN("fixed") {}\n  }\n}\n',
        [(1, "misread"), (2, "misread"), (4, "loop")],
    ),
    (  # an unclosed '(' in a for header: findings, not a traceback (1b65ed4 raised IndexError)
        'SCENARIO("s") {\n  for (int k = 0; k < 2; ++k {\n    THEN("fixed") {}\n  }\n}\n',
        [(1, "misread"), (2, "misread"), (3, "unread")],
    ),
    (  # an unclosed '(' in a section name: findings, not a traceback (1b65ed4 raised IndexError)
        'SCENARIO("s") {\n  for (int k = 0; k < 2; ++k) {\n    THEN("fixed" {}\n  }\n}\n',
        [(1, "misread"), (2, "misread"), (3, "loop"), (3, "misread")],
    ),
    (  # an unclosed '{' two sections deep: the body's '{' (line 1) is the one left open
        'SCENARIO("s") {\n  GIVEN("g") {\n    WHEN("w") {\n      THEN("t") {}\n  }\n}\n',
        [(1, "misread")],
    ),
    (  # a u8R raw string with a quote and a ')' in it, then a fixed THEN in a loop
        'SCENARIO("s") {\n  const char* r = u8R"x(a ) " b)x";\n  for (int k = 0; k < 2; ++k) {\n'
        '    THEN("fixed") {}\n  }\n}\n',
        [(4, "loop")],
    ),
    (  # the suppression's words inside a string are not a suppression
        'SCENARIO("s") {\n  for (int k = 0; k < 2; ++k) {\n'
        '    THEN("catch2-loop-lint: ok not a comment") {}\n  }\n}\n',
        [(3, "loop")],
    ),
    (  # a suppression needs a reason
        'SCENARIO("s") {\n  for (int k = 0; k < 2; ++k) {\n'
        '    THEN("t") {} // catch2-loop-lint: ok\n  }\n}\n',
        [(3, "loop"), (3, "reason")],
    ),
    (  # a value declared in the body counts only if its initializer uses a loop name
        'SCENARIO("s") {\n  for (int k = 0; k < 2; ++k) {\n    const std::string name = "fixed";\n'
        "    THEN(name) {}\n  }\n}\n",
        [(4, "loop")],
    ),
    (  # a constant in the condition is not a loop name
        'SCENARIO("s") {\n  int k = 0;\n  for (; k < kMax; ++k) {\n    THEN("max " << kMax) {}\n  }\n}\n',
        [(4, "loop")],
    ),
    (  # while (true): no loop variable, and a value from a call is not known to change
        'SCENARIO("s") {\n  while (true) {\n    const int v = next();\n    THEN("v " << v) {}\n'
        "    if (v > 3)\n      break;\n  }\n}\n",
        [(4, "novar")],
    ),
    (  # a while loop whose variable changes in the body, and a body value built from it: fine
        'SCENARIO("s") {\n  int n = 0;\n  while (n < 3) {\n    ++n;\n    const int v = n * 2;\n'
        '    THEN("v " << v) {}\n  }\n}\n',
        [],
    ),
    (  # std::to_string of a floating-point loop variable
        'SCENARIO("s") {\n  for (const double c : {1.5, 2.5}) {\n'
        '    WHEN("c " + std::to_string(c)) {}\n  }\n}\n',
        [(3, "float")],
    ),
    (  # std::to_string of a floating-point body value
        'SCENARIO("s") {\n  for (int k = 0; k < 2; ++k) {\n    const double x = 0.5 * k;\n'
        '    THEN("x " + std::to_string(x)) {}\n  }\n}\n',
        [(4, "float")],
    ),
    (  # std::to_string of an integer loop variable: fine
        'SCENARIO("s") {\n  for (int k = 0; k < 2; ++k) {\n    THEN("k " + std::to_string(k)) {}\n  }\n}\n',
        [],
    ),
    (  # two streamed values equal to 6 significant digits
        'SCENARIO("s") {\n  for (const double c : {1.0000001, 1.0000002}) {\n'
        '    THEN("c " << c) {}\n  }\n}\n',
        [(3, "dup")],
    ),
    (  # the original mesh_limits pattern: to_string of a float list holding 1e-12 and 0
        'SCENARIO("s") {\n  for (const double cell : {1e-12, 0.0, -1e-4}) {\n'
        '    WHEN("cell " + std::to_string(cell) + " m") {}\n  }\n}\n',
        [(3, "dup"), (3, "float")],
    ),
    (  # the same values streamed: fine
        'SCENARIO("s") {\n  for (const double cell : {1e-12, 0.0, -1e-4}) {\n    WHEN("cell " << cell) {}\n'
        "  }\n}\n",
        [],
    ),
    (  # a #define alias of a section macro: its uses cannot be judged, so the alias is a finding
        '#define MY_THEN(x) THEN(x)\nSCENARIO("s") {\n  for (int k = 0; k < 2; ++k) {\n'
        '    MY_THEN("fixed") {}\n  }\n}\n',
        [(1, "alias")],
    ),
    (  # the alias with a reasoned suppression: fine
        "#define MY_THEN(x) THEN(x) // catch2-loop-lint: ok only used outside loops\n"
        'SCENARIO("s") {\n  MY_THEN("t") {}\n}\n',
        [],
    ),
    (  # CATCH_-prefixed sections and test cases are read as the plain ones
        'CATCH_SCENARIO("s") {\n  for (int k = 0; k < 2; ++k) {\n    CATCH_THEN("fixed") {}\n  }\n}\n',
        [(3, "loop")],
    ),
    (  # integers stream exactly: 1000000 and 1000001 do not collide (%g would print 1e+06 for both)
        'SCENARIO("s") {\n  for (const int n : {1000000, 1000001}) {\n    THEN("n " << n) {}\n  }\n}\n',
        [],
    ),
    (  # integer literals into a double variable stream as doubles: 1e+06 twice
        'SCENARIO("s") {\n  for (const double x : {1000000, 1000001}) {\n    THEN("x " << x) {}\n  }\n}\n',
        [(3, "dup")],
    ),
    (  # floating literals into a double variable: 1e+06 twice
        'SCENARIO("s") {\n  for (const double x : {1e6, 1000001.0}) {\n    THEN("x " << x) {}\n  }\n}\n',
        [(3, "dup")],
    ),
    (  # equal integers do collide
        'SCENARIO("s") {\n  for (const int n : {7, 7}) {\n    THEN("n " << n) {}\n  }\n}\n',
        [(3, "dup")],
    ),
    (  # a range-for with an init statement: the element is the loop name
        'SCENARIO("s") {\n  for (auto v = make(); const auto x : v) {\n    THEN("x " << x) {}\n  }\n}\n',
        [],
    ),
    (  # a range-for with an init statement: the init's variable does not change per pass
        'SCENARIO("s") {\n  for (auto v = make(); const auto x : v) {\n    THEN("v " << v.size()) {}\n'
        "  }\n}\n",
        [(3, "loop")],
    ),
]


def selftest():
    """Runs EXAMPLES and the run gates; 0 when each gives exactly what it should, else 1 with the misses."""
    bad = 0
    for n, (src, want) in enumerate(EXAMPLES, 1):
        got = sorted((f[0], f[1]) for f in lint_kinds(f"example{n}", src))
        if got != sorted(want):
            bad += 1
            print(f"catch2_loop_lint selftest: example {n}: expected {sorted(want)}, got {got}")
    for name, n, want in (("helper", 11, ["helper:4"]), ("lambda", 9, ["lambda:4"])):
        _, unchecked = lint(name, EXAMPLES[n][0])
        if unchecked != want:
            bad += 1
            print(
                f"catch2_loop_lint selftest: the {name}'s section should be listed as unchecked: {unchecked}"
            )
    r = Reader("suppressed", EXAMPLES[8][0]).run()
    if (r.in_loop, r.suppressed) != (2, 1):
        bad += 1
        print(
            f"catch2_loop_lint selftest: expected 2 sections in loops, 1 suppressed; got {r.in_loop}, "
            f"{r.suppressed}"
        )
    if not gate([], {"files": 0, "in_loop": 0, "suppressed": 0}, False):
        bad += 1
        print("catch2_loop_lint selftest: a run that read no file must fail")
    if not gate([], {"files": 3, "in_loop": 0, "suppressed": 0}, True):
        bad += 1
        print("catch2_loop_lint selftest: a default run that found no section in a loop must fail")
    if gate([], {"files": 3, "in_loop": 0, "suppressed": 0}, False):
        bad += 1
        print("catch2_loop_lint selftest: named files with no loop are fine")
    print(f"catch2_loop_lint selftest: {len(EXAMPLES)} examples and 6 gate checks, {bad} wrong")
    return 1 if bad else 0


def main(argv):
    """Lints the given files (default: tests/ and fuzz/); 1 on a finding or a run that judged nothing."""
    if argv[:1] == ["--selftest"]:
        return selftest()
    list_unchecked = argv[:1] == ["--list-unchecked"]
    if list_unchecked:
        argv = argv[1:]
    files = [Path(a).resolve() for a in argv] or sorted(
        p
        for d in ("tests", "fuzz")
        if (ROOT / d).exists()
        for p in (ROOT / d).rglob("*")
        if p.suffix in (".cpp", ".hpp")
    )
    findings, unchecked, counts = lint_files(files)
    if list_unchecked:
        for u in unchecked:
            print(f"{u}: a section in a helper function or a lambda (check where and how often it is called)")
        return 0
    problems = gate(findings, counts, not argv)
    summary = (
        f"catch2_loop_lint: {counts['files']} files, {counts['in_loop']} sections under loops judged, "
        f"{counts['suppressed']} suppressed"
    )
    for p in problems:
        print(p)
    print(summary + (f", {len(problems)} problem(s)" if problems else ""))
    if problems:
        print(
            "catch2_loop_lint: put the loop's value in the outermost section's name inside the loop, "
            'streamed, e.g. THEN("dt " << dt << ": ..."); docs/lessons.md 64',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
