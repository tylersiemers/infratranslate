from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


@dataclass
class Finding:
    rule: str  # stable id, e.g. NSO001
    severity: str  # high | medium | low | info
    template: str
    message: str
    line: int = 0
    nso_source: str = ""
    suggestion: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)
