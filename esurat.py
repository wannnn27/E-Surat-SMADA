"""Compatibility facade for legacy ``esurat`` imports."""

from __future__ import annotations

import sys

from backend import api as blueprints
from backend import *
from backend import __all__

__path__: list[str] = []

for _module_name, _module in tuple(sys.modules.items()):
    if _module_name == "backend" or _module_name.startswith("backend."):
        _legacy_name = "esurat" + _module_name[len("backend") :]
        sys.modules.setdefault(_legacy_name, _module)
        if _module_name.count(".") == 1:
            globals()[_module_name.rsplit(".", 1)[-1]] = _module

sys.modules.setdefault("esurat.blueprints", blueprints)
for _name in ("admin", "auth", "public", "system"):
    _module = sys.modules.get(f"backend.api.{_name}")
    if _module is not None:
        sys.modules.setdefault(f"esurat.blueprints.{_name}", _module)
