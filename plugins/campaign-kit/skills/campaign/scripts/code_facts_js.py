"""The reader of JavaScript and TypeScript for code_facts, without a parser: strings, comments and regexes are
blanked, then brackets are matched. Imports no kit file but code_model. Standard library only, Python 3.9+."""
from __future__ import annotations

import re
import sys
from bisect import bisect_left
from collections import Counter, namedtuple
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from code_model import (SILENCER, Function, Spot, constant_spot, function_kind, is_magic, is_test_path, label,
                        line_matches, url_spots)

_NEAR, _FAR = 80, 400  # how many characters before a position are looked at
_LEXEME = re.compile(  # a quote after a word, `.`, `)` or `}` is an apostrophe in JSX text; `://` is a URL
    r"(?P<comment>(?<!:)//[^\n]*|/\*(?:.*?\*/|.*))|(?P<string>(?<![\w.)}])(?:\"(?:\\.|[^\"\\\n])*\""
    r"|'(?:\\.|[^'\\\n])*'))|(?P<slash>/(?![*>]))|(?P<tick>`)|(?P<open>\{)|(?P<close>\})", re.S)
_REGEX_AHEAD = re.compile(r"(?:^|[=(,:;!&|?{\[+\-*%^>]|\}\s*\n"  # not `~`: page text holds `~/folder`
                          r"|\b(?:return|typeof|case|in|of|delete|void|throw|new|else|do))\s*$")
_REGEX_BODY = re.compile(r"(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])*/")
_TEMPLATE_TEXT = re.compile(r"(?:\\.|[^`\\$]|\$(?!\{))*", re.S)
_OPENER = {")": "(", "]": "[", "}": "{"}
_JSX = re.compile(r"(?P<open>\{)|(?P<close>\})|(?P<end></(?:[A-Za-z][\w.:-]*)?\s*>)|(?P<empty>/>)|(?P<gt>(?<!=)>)"
                  r"|(?P<start><(?=>|[A-Za-z][\w.:-]*[\s/>{])(?![\w.]*\s+extends\b))")
_ELEMENT_AHEAD = re.compile(r"(?:^|[(\[{}?:=,&|;>]|\b(?:return|default|else|yield))$")  # else `<` compares or types
_LEAVES = (("close", "code"), ("empty", "tag"), ("end", "children"))  # (token, mode it ends)

_CALLABLE = re.compile(r"(?<![\w$.#])(#?[A-Za-z_$][\w$]*)\s*(?:<[^<>()]*(?:<[^<>()]*>[^<>()]*)*>)?\s*\(")
_ARROW = re.compile(r"=>\s*(?=[{(])")
_CLASS = re.compile(r"\bclass\s+([A-Za-z_$][\w$]*)[^{};]*\{")
_KEYWORDS = frozenset("if for while switch catch function return await with".split())
_FUNCTION_WORD = re.compile(r"\bfunction\s*\*?$")
_MODIFIER = re.compile(r"(?:\b(?:public|private|protected|static|async|get|set|override|readonly|abstract)|\*)$")
_TYPE_STOP = re.compile(r"[{};]|=(?!>)")
_DECLARATION_LINE = re.compile(  # a new line that declares something, so no part of a return type
    r"\n\s*(?:(?:export|default|declare|public|private|protected|static|abstract|override|async|get|set)\s+)*"
    r"(?:(?:function|class|interface|const|let|var|type|enum)\b|(?!import\b)#?[A-Za-z_$][\w$]*\??\s*(?:<[^()]*>)?\()")
_UNFINISHED = (":", "|", "&", "<", ",", "(", "=")  # a type that ends so goes on to the next line
_RETURN_TYPE = re.compile(r"\)\s*:[^()=;]*$")
_LAST_WORD = re.compile(r"[A-Za-z_$][\w$]*$")
_DECLARED = re.compile(
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)(?:\s*:[^=;]*(?:=>[^=;]*)*)?\s*=\s*(?:async\s+)?"
    r"(?:(?:React\.)?[A-Za-z_$][\w$]*(?:<[^()]*>)?\(\s*(?:async\s+)?)*(?:<[^()]*>)?$")  # memo(, useCallback(
_ASSIGNED = re.compile(r"([A-Za-z_$][\w$]*)\??\s*[:=]\s*(?:async\s+)?$")
_DESCRIBE = re.compile(r"\bdescribe(?:\.\w+)*\s*(?:<[^()]*>)?$")  # what stands before the `(` of a suite
_AFTER_COMMA = re.compile(r",\s*(?:async\s+)?$")
_DECISION = re.compile(r"(?<![\w$.])(?:(?:if|while|for(?:\s+await)?)\s*\(|catch\s*[({])|\bcase\b(?!\s*:)"
                       r"|&&|\|\||\?\?(?!=)|\?(?![.?])(?!\s*[:,)\]])(?!\s*</)")
_IMPORT = re.compile(r"(?<![\w$.])(?:(?:import|require)\s*\(\s*|import\s*"
                     r"|(?:import|export)(?!\s+type\b)[\w\s{}*,$]*?\bfrom\s*)(?=[\"'`])")
_ENV = re.compile(r"(?<![\w$.])(?:process\.env|import\.meta\.env)\b")
_JS_NUMBER = re.compile(r"(?<![\w$.])(?:0[xXoObB][\da-fA-F_]+"
                        r"|(?:\d[\d_]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?![\w$])")
_JS_CONSTANT = re.compile(
    r"^(?:export\s+)?const\s+([A-Z][A-Z0-9_]*)\s*(?::[^=\n]+)?=\s*"
    r"(\"[^\"\n]*\"|'[^'\n]*'|`[^`\n]*`|-?(?:0[xXoObB][\da-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?))"
    r"[ \t]*(?:as[ \t]+const[ \t]*)?;?[ \t]*$", re.M)
# (what stands before a number, what stands after it) when it is an index, a size or a word of JSX prose
_JS_EXEMPT = tuple((re.compile(before), re.compile(after)) for before, after in (
    (r"[\w$)\]]\s*(?:\?\.)?\[\s*-?$", r"\s*\]"),
    (r"(?i:digest)\w*(?:\([^()]*\))?\s*\.(?:slice|substr|substring)\((?:[^()]*,)?\s*-?$", r""),
    (r"\b(?:round|group|token_\w+)\((?:[^()]*,)?\s*-?$", r"\s*[,)]"),
    (r"\b(?!(?:return|case|yield|await|of|in|else|throw)\b)[A-Za-z]+[ \t]+$", r""),
    (r"", r"[ \t]+(?!(?:as|in|of|instanceof|satisfies)\b)[A-Za-z]"),
))
# start: where the function begins; body, end: its body's brackets; opening: its parameter list (all offsets)
_Span = namedtuple("_Span", "start body end opening params name")


def _wipe(out: List[str], start: int, end: int) -> None:
    out[start:end] = [char if char == "\n" else " " for char in out[start:end]]


def _template(source: str, out: List[str], at: int) -> Tuple[int, bool]:
    """Wipe template text from `at`: where it stops, and whether a `${` opens code there."""
    end = _TEMPLATE_TEXT.match(source, at).end()
    code = source.startswith("${", end)
    _wipe(out, at, end + code)  # the `$` too, never its brace
    return end, code


def _regex_literal(source: str, out: List[str], at: int) -> int:
    """`at` is just past a `/`: wipe the body of a regex that starts there; where the scan goes on."""
    ahead = _REGEX_AHEAD.search("".join(out[max(0, at - _NEAR):at - 1]))
    regex = ahead and _REGEX_BODY.match(source, at)
    if not regex:
        return at
    _wipe(out, at, regex.end() - 1)
    return regex.end()


def _blank(source: str) -> Tuple[str, list, list]:
    """The script with the inside of strings, templates, comments and regexes turned into spaces,
    then the (start, end) offsets of its comments and of its strings."""
    out, comments, strings = list(source), [], []
    braces: List[bool] = []  # for each open brace: did the `${` of a template open it
    at = 0
    while found := _LEXEME.search(source, at):
        kind, start, at = found.lastgroup, found.start(), found.end()
        if kind == "comment":
            comments.append((start, at))
            _wipe(out, start, at)
        elif kind == "string":
            strings.append((start + 1, at - 1))
            _wipe(out, start + 1, at - 1)
        elif kind == "slash":
            at = _regex_literal(source, out, at)
        elif kind == "open":
            braces.append(False)
        elif kind == "tick" or (braces and braces.pop()):  # template text follows
            end, code = _template(source, out, at)
            strings.append((at, end))
            braces.extend([True] * code)
            at = end + 1 + code
    return "".join(out), comments, strings


def _pairs(text: str) -> dict:
    """Offset of each opening bracket -> offset of its closing one; ValueError when they do not balance."""
    waiting: List[Tuple[str, int]] = []
    pairs = {}
    for found in re.finditer(r"[()\[\]{}]", text):
        bracket = found.group()
        if bracket in _OPENER and waiting and waiting[-1][0] == _OPENER[bracket]:
            pairs[waiting.pop()[1]] = found.start()
        else:
            waiting.append((bracket, found.start()))
            if bracket in _OPENER:
                break
    if waiting:
        raise ValueError("brackets do not balance at line %d" % (text.count("\n", 0, waiting[-1][1]) + 1))
    return pairs


def _without_jsx_text(text: str) -> str:
    """The script with the brackets between JSX tags blanked: there a `)` or a `[` is a word of the page."""
    out, at = list(text), 0
    modes = ["code"]  # innermost last: "code" (also in braces), "tag" inside `<...>`, "children" between tags
    for found in _JSX.finditer(text):
        if modes[-1] == "children":
            out[at:found.start()] = [" " if char in "()[]" else char for char in out[at:found.start()]]
        at = found.end()
        _follow(modes, found.lastgroup, text, found.start())
    return "".join(out)


def _follow(modes: List[str], kind: str, text: str, at: int) -> None:
    """Where the scan stands after the token `kind` at `at`."""
    mode = modes[-1]
    if kind == "open" or (kind == "start" and _opens_element(text, at, mode)):
        modes.append("code" if kind == "open" else "tag")
    elif (kind, mode) == ("gt", "tag"):
        modes[-1] = "children"
    elif (kind, mode) in _LEAVES and len(modes) > 1:
        modes.pop()


def _opens_element(text: str, at: int, mode: str) -> bool:
    if mode != "code":
        return mode == "children"
    return bool(_ELEMENT_AHEAD.search(text[max(0, at - _FAR):at].rstrip()))


def _matched(text: str) -> Tuple[str, dict]:
    """The text and its bracket pairs; when they do not balance, once more with the JSX text blanked."""
    try:
        return text, _pairs(text)
    except ValueError:
        text = _without_jsx_text(text)
        return text, _pairs(text)


def _starts_declaration(text: str, start: int, end: int) -> bool:
    """Whether a new line between the two declares something: the signature before it has no body."""
    return any(not text[:found.start()].rstrip().endswith(_UNFINISHED)
               for found in _DECLARATION_LINE.finditer(text, start, end))


def _count_params(inside: str) -> int:
    depth, kept = 0, []
    for char in inside.replace("=>", "  "):
        depth += (char in "([{<") - (char in ")]}>")
        kept.append("\0" if char == "," and depth <= 0 else char)  # NUL marks the end of a parameter
    parts = "".join(kept).split("\0")
    return sum(1 for part in parts if part.strip() and not re.match(r"\s*(?:\.\.\.|this\s*:)", part))


def _number(text: str) -> float:
    try:
        return int(text.replace("_", ""), 0)
    except ValueError:
        return float(text.replace("_", ""))


class _Script:
    def __init__(self, source: str) -> None:
        self.source = source
        text, self.comments, self.strings = _blank(source)
        self.text, self.pairs = _matched(text)
        self.openings = {closing: opening for opening, closing in self.pairs.items()}
        self.breaks = [found.start() for found in re.finditer("\n", source)]
        self.spans = sorted([*self.declared(), *self.arrows()])

    def line(self, at: int) -> int:
        return bisect_left(self.breaks, at) + 1

    def declared(self) -> Iterator[_Span]:
        """`function` and class or object methods."""
        for found in _CALLABLE.finditer(self.text):
            word, start = found.group(1), found.start()
            head = self.text[:start].rstrip()
            if _FUNCTION_WORD.search(head[-_NEAR:]):
                start = head.rfind("function")
            elif word != "function" and (word in _KEYWORDS or not self.is_member(start, head)):
                continue
            opening = found.end() - 1
            body = self.body_after(self.pairs[opening])
            if body is not None:
                yield self.span(start, body, opening, "" if word == "function" else word)

    def is_member(self, start: int, head: str) -> bool:
        """Whether `name(` stands where a method is declared, not where something is called."""
        if not head or head[-1] in "{};," or _MODIFIER.search(head[-_NEAR:]):
            return True
        return "\n" in self.text[len(head):start] and (head[-1].isalnum() or head[-1] in "_$)]\"'`")

    def body_after(self, closing: int) -> Optional[int]:
        """The `{` of the body after a parameter list, past any return type; None for a mere declaration."""
        at = len(self.text) - len(self.text[closing + 1:].lstrip())
        if not self.text.startswith(":", at):
            return at if self.text.startswith("{", at) else None
        while True:
            found = _TYPE_STOP.search(self.text, at + 1)
            if not found or found.group() != "{" or _starts_declaration(self.text, at, found.start()):
                return None
            if self.text[:found.start()].rstrip()[-1] not in ":|&<,":
                return found.start()
            at = self.pairs[found.start()]  # a type literal, not the body

    def arrows(self) -> Iterator[_Span]:
        for found in _ARROW.finditer(self.text):
            head = self.text[:found.start()].rstrip()
            typed = _RETURN_TYPE.search(head, max(0, len(head) - _FAR))
            bare = _LAST_WORD.search(head, max(0, len(head) - _NEAR))
            if head.endswith(")") or typed:
                opening = self.openings[len(head) - 1 if head.endswith(")") else typed.start()]
                yield self.span(opening, found.end(), opening, "")
            elif bare:
                start = bare.start()
                yield _Span(start, found.end(), self.pairs[found.end()], start, 1, self.name_before(start))

    def span(self, start: int, body: int, opening: int, name: str) -> _Span:
        params = _count_params(self.text[opening + 1:self.pairs[opening]])
        return _Span(start, body, self.pairs[body], opening, params, name or self.name_before(start))

    def name_before(self, start: int) -> str:
        head = self.text[max(0, start - _FAR):start]
        found = _DECLARED.search(head) or _ASSIGNED.search(head)
        return found.group(1) if found else "<arrow>"

    def is_suite(self, start: int) -> bool:
        """Whether the function at `start` is a callback of describe(), whatever the other arguments hold."""
        if not _AFTER_COMMA.search(self.text, max(0, start - _NEAR), start):
            return False
        at = start - 1
        while at >= 0 and self.text[at] not in "([{":
            at = self.openings.get(at, at) - 1  # over a whole bracketed argument
        if at < 0 or self.text[at] != "(":
            return False
        head = self.text[:at].rstrip()
        if head.endswith(")"):  # describe.each(table)(
            head = head[:self.openings[len(head) - 1]].rstrip()
        elif head.endswith("`"):  # describe.each`table`(
            head = head[:head.rfind("`", 0, -1)].rstrip()
        return bool(_DESCRIBE.search(head, max(0, len(head) - _NEAR)))

    def functions(self, path: str) -> Iterator[Function]:
        owners = [(c.start(), self.pairs[c.end() - 1], c.group(1)) for c in _CLASS.finditer(self.text)]
        owners = sorted(owners + [(s.start, s.end, s.name) for s in self.spans])
        scores: Counter = Counter()  # body offset -> decisions of that function alone
        for found in _DECISION.finditer(self.text):
            scores[max((s.body for s in self.spans if s.body <= found.start() < s.end), default=None)] += 1
        for span in self.spans:
            outer = [name for start, end, name in owners if start < span.start and span.end <= end]
            first = self.line(span.start)
            yield Function(".".join(outer + [span.name]), first, self.line(span.end) - first + 1,
                           1 + scores[span.body], span.params, function_kind(path, span.name, self.is_suite(span.start)))

    def imports(self) -> Iterator[Spot]:
        for found in _IMPORT.finditer(self.text):
            quote = found.end()
            closing = self.text.find(self.text[quote], quote + 1)
            module = self.source[quote + 1:closing]
            if closing > 0 and module and not re.search(r"[\s$]", module):
                yield Spot(self.line(found.start()), module)

    def numbers(self) -> Iterator[Spot]:
        for found in _JS_NUMBER.finditer(self.text):
            at = found.start()
            inside = any(s.body <= at < s.end for s in self.spans)
            if not inside or any(s.opening <= at < s.body for s in self.spans):  # the latter: a default
                continue
            before, after = self.text[max(0, at - _NEAR):at], self.text[found.end():found.end() + _NEAR]
            if any(left.search(before) and right.match(after) for left, right in _JS_EXEMPT):
                continue
            value = _number(found.group())
            if is_magic(value, found.group()):
                yield Spot(self.line(at), repr(value))

    def constants(self) -> Iterator[Spot]:
        for found in _JS_CONSTANT.finditer(self.text):
            raw = self.source[found.start(2):found.end(2)]
            if "${" not in raw:
                value = raw[1:-1] if raw[0] in "\"'`" else _number(raw)
                yield from constant_spot(self.line(found.start()), found.group(1), value)

    def spots(self, path: str) -> dict:
        spots = {"silencer": [Spot(line, label(m)) for start, end in self.comments
                              for line, m in line_matches(SILENCER, self.source[start:end], self.line(start))]}
        if not is_test_path(path):
            urls = [url for start, end in self.strings for url in url_spots(self.line(start), self.source[start:end])]
            spots.update({"env-read": [Spot(line, m.group()) for line, m in line_matches(_ENV, self.text)],
                          "magic-number": self.numbers(), "outside-url": urls, "same-constant": self.constants()})
        return spots


def read_script(path: str, source: str):
    script = _Script(source)
    return script.functions(path), script.imports(), script.spots(path)
