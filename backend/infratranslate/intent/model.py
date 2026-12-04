"""Intent model for device configuration.

A vendor-CLI-shaped tree of commands and modes with generator-neutral
values (expression IR) and conditions (guards). Generators read only this:
they never see template XML.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Union

from .expr import Guard, Interp


@dataclass
class Word:
    text: str


@dataclass
class Value:
    interp: Interp
    leaf: Any = None  # NED schema node this value fills (for typing sample inputs)


@dataclass
class Glue:
    """Tokens joined without spaces, e.g. 'TenGigE' + key -> 'TenGigE0/0/0/1'."""

    parts: List["Token"]


@dataclass
class Opt:
    """Tokens present only when extra guards hold (inline in a one-line command)."""

    guards: List[Guard]
    tokens: List["Token"]


Token = Union[Word, Value, Glue, Opt]


@dataclass
class Line:
    tokens: List[Token]
    guards: List[Guard] = field(default_factory=list)  # cumulative, outermost first
    kind: str = "cmd"  # cmd | mode | group (group: no text, only scopes guards)
    negate: bool = False
    children: List["Line"] = field(default_factory=list)
    exit_cmd: Optional[str] = None
    replace: bool = False  # NSO tags="replace": subtree must end up exactly like this
    explain: List[str] = field(default_factory=list)
    confidence: float = 1.0
    schema_path: str = ""
    source_line: int = 0

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()


@dataclass
class DeviceIntent:
    """Everything one template renders for one NED (device type)."""

    ned_namespace: str
    ned_name: str
    lines: List[Line]
