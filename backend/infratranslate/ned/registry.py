"""Find and load bring-your-own NED YANG by namespace.

Customers supply NED packages from their own NSO install; nothing from a
Cisco NED is bundled with InfraTranslate.

Several versions of one NED (cisco-ios-cli-6.109 and 6.116) share a YANG
namespace. All are kept in ``all``; ``neds`` holds the one used per
namespace: a package the caller asks for, else the newest version.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from ..yang.parser import parse_file
from ..yang.schema import ModuleSchema


@dataclass
class NedInfo:
    namespace: str
    module: str
    package: str  # e.g. cisco-iosxr-cli-7.69
    revision: Optional[str]
    file: Path


_VERSION_RE = re.compile(r"-(\d+(?:\.\d+)*)$")


def version_key(info: "NedInfo") -> Tuple:
    """Order NED versions: numeric package version (6.109 > 6.99), then revision."""
    m = _VERSION_RE.search(info.package)
    nums = tuple(int(x) for x in m.group(1).split(".")) if m else ()
    return (nums, info.revision or "", info.package)


class UnknownNedError(ValueError):
    pass


_NS_RE = re.compile(r"^\s*namespace\s+['\"]?([^'\";\s]+)", re.M)
_MOD_RE = re.compile(r"^\s*module\s+([\w.-]+)", re.M)


class NedRegistry:
    def __init__(self):
        self.all: List[NedInfo] = []           # every NED package found
        self.neds: Dict[str, NedInfo] = {}     # the one in use per namespace
        self._loaded: Dict[str, ModuleSchema] = {}

    @classmethod
    def discover(cls, root: Path, use: Optional[Iterable[str]] = None) -> "NedRegistry":
        """Index every tailf-ned-*.yang under root/<package>/src/yang.

        ``use`` names packages to prefer over the newest version of their NED;
        an unknown name, or two for one namespace, raises UnknownNedError.
        """
        reg = cls()
        for f in sorted(Path(root).glob("*/src/yang/tailf-ned-*.yang")):
            head = f.read_text(encoding="utf-8", errors="replace")[:4000]
            ns, mod = _NS_RE.search(head), _MOD_RE.search(head)
            if not ns or not mod:
                continue
            # Skip the -meta/-oper/-stats/-id companions: the config tree is the main module.
            if re.search(r"-(meta|oper|stats|id|secrets|loginscripts)$", mod.group(1)):
                continue
            package = f.parents[2].name
            rev = re.search(r"revision\s+([\d-]+)", head)
            reg.all.append(NedInfo(ns.group(1), mod.group(1), package,
                                   rev.group(1) if rev else None, f))
        for info in sorted(reg.all, key=version_key):
            reg.neds[info.namespace] = info  # newest wins
        reg.use(use or ())
        return reg

    def use(self, packages: Iterable[str]) -> None:
        """Pin specific packages, each replacing the default for its namespace."""
        by_name = {i.package: i for i in self.all}
        pinned: Dict[str, str] = {}
        for name in packages:
            info = by_name.get(name)
            if info is None:
                raise UnknownNedError(f"no NED package {name!r} in the library")
            if info.namespace in pinned:
                raise UnknownNedError(f"{pinned[info.namespace]} and {name} are versions of the "
                                      "same NED: choose one")
            pinned[info.namespace] = name
            self.neds[info.namespace] = info
            self._loaded.pop(info.namespace, None)

    def versions(self, namespace: str) -> List[NedInfo]:
        """Every package for a namespace, newest first."""
        return sorted((i for i in self.all if i.namespace == namespace),
                      key=version_key, reverse=True)

    def get(self, namespace: str) -> Optional[ModuleSchema]:
        if namespace not in self.neds:
            return None
        if namespace not in self._loaded:
            self._loaded[namespace] = ModuleSchema(parse_file(self.neds[namespace].file))
        return self._loaded[namespace]

    def info(self, namespace: str) -> Optional[NedInfo]:
        return self.neds.get(namespace)

    def short_name(self, namespace: str) -> str:
        info = self.neds.get(namespace)
        if info:
            return re.sub(r"-cli-[\d.]+$", "", info.package)  # cisco-iosxr, cisco-ios
        return re.sub(r"[^\w]+", "_", namespace).strip("_")

    def namespaces(self) -> List[str]:
        return list(self.neds)
