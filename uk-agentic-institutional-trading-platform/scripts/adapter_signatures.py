#!/usr/bin/env python3
"""Print the public method signatures of adapter modules (developer aid)."""

from __future__ import annotations

import ast
import sys
from pathlib import Path


def describe(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    print(f"===== {path}")
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name.startswith("_"):
            continue
        print(f"class {node.name}({', '.join(ast.unparse(b) for b in node.bases)})")
        for item in node.body:
            if isinstance(item, ast.Assign) and any(
                getattr(t, "id", "") in ("limitations", "operations", "broker_id") for t in item.targets
            ):
                print("   ", ast.unparse(item)[:900])
            if isinstance(item, ast.FunctionDef) and not item.name.startswith("_"):
                args = ast.unparse(item.args)
                returns = f" -> {ast.unparse(item.returns)}" if item.returns else ""
                doc = (ast.get_docstring(item) or "").strip()
                print(f"  def {item.name}({args}){returns}")
                if doc:
                    limit = int(sys.argv[1]) if sys.argv[1].isdigit() else 500
                    print("      | " + doc[:limit].replace("\n", "\n      | "))


if __name__ == "__main__":
    paths = [arg for arg in sys.argv[1:] if not arg.isdigit()]
    for arg in paths:
        describe(Path(arg))
