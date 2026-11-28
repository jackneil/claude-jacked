"""Read a pytest INI file as pytest 9 reads it: with the rules of iniconfig 2.3.0.

pytest reads ``pytest.ini``, ``tox.ini`` and ``setup.cfg`` with
``iniconfig.IniConfig(path)`` (``_pytest.config.findpaths._parse_ini_config``),
which keeps an inline comment in its value (``strip_inline_comments=False``).
jacked does not depend on iniconfig, so this module follows the rules of its
``_parse.py`` (MIT, Holger Krekel and others). ``configparser`` reads some
files in a different way: it merges a ``[DEFAULT]`` section into each
section, and it accepts a name or a section two times. So a file that pytest
reads one way gave another set of test files (round 3 of the Task 2 fixes).

The rules:

- A line whose first character that is not white space is ``#`` or ``;``
  is a comment. A blank line is nothing.
- ``[name]`` starts the section ``name``. A ``#`` or ``;`` and the text
  after it are removed from a section line first.
- ``name = value`` (or ``name: value``) is a value. The text of the value
  keeps an inline comment.
- A line that starts with white space continues the last value, on a new
  line of the value.
- A value before the first section, a name or a section two times, an
  empty section name and a line of another form make the file unreadable
  (``IniError``), as they make pytest stop.
"""

from __future__ import annotations

#: The characters that start a comment.
COMMENT_CHARS = "#;"


class IniError(ValueError):
    """An INI file that iniconfig, and so pytest, refuses. The message is one line."""


def read_ini(text: str) -> dict[str, dict[str, str]]:
    """The sections of the INI text ``text``, each with its names and values.

    >>> read_ini("[pytest]\\npython_files = check_*.py  # tests.py\\n")
    {'pytest': {'python_files': 'check_*.py  # tests.py'}}
    >>> read_ini("[DEFAULT]\\npython_files = tests.py\\n[pytest]\\n")
    {'DEFAULT': {'python_files': 'tests.py'}, 'pytest': {}}
    >>> read_ini("[pytest]\\npython_files =\\n    check_*.py\\n    # tests.py\\n    a_*.py\\n")
    {'pytest': {'python_files': 'check_*.py\\na_*.py'}}
    """
    sections: dict[str, dict[str, str]] = {}
    section: str | None = None
    last: str | None = None
    for number, line in enumerate(text.splitlines(True), start=1):
        name, data = _line(line, number)
        if name is not None and data is not None:
            if section is None:
                raise IniError(f"line {number}: a value comes before the first section")
            if name in sections[section]:
                raise IniError(f"line {number}: the name {name!r} is in the section {section!r} two times")
            sections[section][name] = data
            last = name
        elif name is not None:
            if not name:
                raise IniError(f"line {number}: the section name is empty")
            if name in sections:
                raise IniError(f"line {number}: the section {name!r} is in the file two times")
            sections[name] = {}
            section, last = name, None
        elif data is not None:
            if section is None or last is None:
                raise IniError(f"line {number}: a continuation line has no value to continue")
            value = sections[section][last]
            sections[section][last] = f"{value}\n{data}" if value else data
    return sections


def _line(line: str, number: int) -> tuple[str | None, str | None]:
    """One line: (name, value) for a value, (name, None) for a section, (None, text) for a continuation.

    (None, None) is a blank line or a comment.

    >>> _line("[pytest] ; the section\\n", 1), _line("  more\\n", 2), _line("# note\\n", 3), _line("a: b=c\\n", 4)
    (('pytest', None), (None, 'more'), (None, None), ('a', 'b=c'))
    """
    if line.lstrip()[:1] in COMMENT_CHARS:  # also a blank line: its first character is ""
        return None, None
    line = line.rstrip()
    if line[0] == "[":
        head = line
        for char in COMMENT_CHARS:
            head = head.split(char)[0].rstrip()
        if head[-1] == "]":
            return head[1:-1], None
        return None, line.strip()
    if line[0].isspace():
        return None, line.strip()
    name, equals, value = line.partition("=")
    if not equals or ":" in name:
        name, colon, value = line.partition(":")
        if not colon:
            raise IniError(f"line {number}: the line is not a section, a value or a comment")
    return name.strip(), value.strip()
