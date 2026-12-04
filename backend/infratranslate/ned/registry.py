"""Find and load bring-your-own NED YANG by namespace.

Customers supply NED packages from their own NSO install; nothing from a
Cisco NED is bundled with InfraTranslate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from ..yang.parser import parse_file
from ..yang.schema import ModuleSchema


@dataclass
class NedInfo:
    namespace: str
    module: str
    package: str  # e.g. cisco-iosxr-cli-7.69
    revision: Optional[str]
    file: Path


_NS_RE = re.compile(r"^\s*namespace\s+['\"]?([^'\";\s]+)", re.M)
_MOD_RE = re.compile(r"^\s*module\s+([\w.-]+)", re.M)


class NedRegistry:
    def __init__(self):
        self.neds: Dict[str, NedInfo] = {}
        self._loaded: Dict[str, ModuleSchema] = {}

    @classmethod
    def discover(cls, root: Path) -> "NedRegistry":
        """Index every tailf-ned-*.yang under root/<package>/src/yang by namespace."""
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
            reg.neds[ns.group(1)] = NedInfo(ns.group(1), mod.group(1), package,
                                            rev.group(1) if rev else None, f)
        return reg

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
