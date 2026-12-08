"""AST quality gate enforcing readable names, shallow nesting, and punctuation rules."""

from __future__ import annotations

import ast
from pathlib import Path

SRC_PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "kindle_desk_hub"

BANNED_SHORT_NAMES = {
    "ea",
    "nf",
    "sr",
    "ev",
    "bi",
    "cw",
    "gb",
    "gm",
    "d0",
    "d1",
    "m0",
    "m1",
    "xt",
    "xv",
    "yt",
    "vf",
    "va",
    "ka",
    "tx",
    "hq",
    "ic",
    "bf",
}


def compute_max_nesting(node: ast.AST, current_depth: int = 0) -> int:
    """Compute maximum control-flow nesting depth inside a function AST node."""
    nesting_types = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)
    deepest = current_depth
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        next_depth = current_depth + 1 if isinstance(child, nesting_types) else current_depth
        deepest = max(deepest, compute_max_nesting(child, next_depth))
    return deepest


def test_source_modules_pass_ast_quality_and_punctuation_gates() -> None:
    """Enforce module docstrings, descriptive names, shallow nesting, and zero em/en dashes."""
    python_files = sorted(SRC_PACKAGE_DIR.glob("*.py"))
    assert len(python_files) >= 6

    for module_path in python_files:
        source_text = module_path.read_text(encoding="utf-8")
        assert "\u2014" not in source_text, f"Em dash found in {module_path.name}"
        assert "\u2013" not in source_text, f"En dash found in {module_path.name}"

        tree = ast.parse(source_text, filename=str(module_path))
        assert ast.get_docstring(tree), f"Missing module docstring in {module_path.name}"

        for ast_node in ast.walk(tree):
            if isinstance(ast_node, ast.Name) and ast_node.id in BANNED_SHORT_NAMES:
                raise AssertionError(f"Banned terse variable '{ast_node.id}' in {module_path.name}")
            if isinstance(ast_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nesting = compute_max_nesting(ast_node)
                assert nesting <= 3, f"Function '{ast_node.name}' in {module_path.name} has nesting depth {nesting} > 3"
