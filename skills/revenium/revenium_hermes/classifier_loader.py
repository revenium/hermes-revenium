"""Load plugins/revenium-classifier/ as a subpackage of this plugin.

The directory name keeps its hyphen because legacy installs enable it by that
name in plugins.enabled, and a hyphen cannot appear in an import statement.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


def load_classifier_package(classifier_dir: Path, parent_package: str) -> ModuleType:
    name = f"{parent_package}.revenium_classifier" if parent_package else "revenium_classifier"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, classifier_dir / "__init__.py", submodule_search_locations=[str(classifier_dir)],
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the classifier from {classifier_dir}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return module
