import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent.parent / "src" / "semantic_lab"
ALLOWED: dict[str, set[str]] = {
    "domain": set(),
    "rdf": {"domain"},
    "seed": {"domain"},
    "evals": {"domain"},
    "graph": {"domain"},
    "semantic": {"domain"},
    "agent": {"domain", "graph", "semantic"},
}


def source_module(node: ast.ImportFrom, path: Path, root: Path) -> str:
    """The absolute name of the module `node` imports from. `root` is the folder of the
    `semantic_lab` package, and each dot of a relative import after the first goes one package
    up from the one `path` is in."""
    if node.level == 0:
        return node.module or ""
    package = ("semantic_lab", *path.relative_to(root).parent.parts)
    kept = package[: len(package) - (node.level - 1)]
    return ".".join([*kept, *([node.module] if node.module else [])])


def imported_modules(path: Path, root: Path = SRC) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = source_module(node, path, root)
            names.append(module)
            if module == "semantic_lab":
                names += [f"semantic_lab.{alias.name}" for alias in node.names]
    return names


def top_level_modules() -> list[Path]:
    return sorted(path for path in SRC.glob("*.py") if path.name != "__init__.py")


def package_of(path: Path, root: Path = SRC) -> str | None:
    parts = path.relative_to(root).parts
    return parts[0] if len(parts) > 1 else None


def ours(module: str) -> str | None:
    parts = module.split(".")
    if parts[0] != "semantic_lab" or len(parts) < 2:
        return None
    return parts[1]


def layer_problems(root: Path) -> list[str]:
    """Each import of a layer package under `root` that `ALLOWED` does not give it."""
    problems = []
    for path in sorted(root.rglob("*.py")):
        package = package_of(path, root)
        if package is None:
            continue
        for module in imported_modules(path, root):
            target = ours(module)
            if target is None or target == package:
                continue
            if target == "commands":
                problems.append(f"{path.name} imports commands")
            elif package in ALLOWED and target not in ALLOWED[package]:
                problems.append(f"{path.name} ({package}) imports {target}")
    return problems


def test_each_layer_imports_only_what_the_table_allows() -> None:
    assert layer_problems(SRC) == []


def test_the_layer_guard_sees_through_a_relative_import(tmp_path: Path) -> None:
    (tmp_path / "agent" / "tools").mkdir(parents=True)
    (tmp_path / "agent" / "__init__.py").write_text("from ..rdf import turtle\n")
    (tmp_path / "agent" / "tools" / "sql.py").write_text(
        "from . import base\n"
        "from ..model import ToolSpec\n"
        "from ...domain.text import dumps\n"
        "from ... import pg\n"
        "from ...commands import ask\n"
        "from ...seed.load import tables_sql\n"
    )

    assert layer_problems(tmp_path) == [
        "__init__.py (agent) imports rdf",
        "sql.py (agent) imports pg",
        "sql.py imports commands",
        "sql.py (agent) imports seed",
    ]


def test_no_layer_package_imports_the_connection_helpers_or_the_probes() -> None:
    problems = []
    for path in sorted(SRC.rglob("*.py")):
        package = package_of(path)
        if package in (None, "commands"):
            continue
        for module in imported_modules(path):
            if ours(module) in ("pg", "bolt", "probes"):
                problems.append(f"{path.name} ({package}) imports {module}")
    assert problems == []


def test_top_level_modules_do_not_import_commands() -> None:
    modules = top_level_modules()
    assert {path.name for path in modules} >= {
        "bolt.py",
        "config.py",
        "pg.py",
        "probes.py",
        "redaction.py",
    }
    problems = [
        f"{path.name} imports {module}"
        for path in modules
        for module in imported_modules(path)
        if ours(module) == "commands"
    ]
    assert problems == []


def test_domain_imports_only_the_standard_library() -> None:
    problems = []
    for path in sorted((SRC / "domain").rglob("*.py")):
        for module in imported_modules(path):
            root = module.split(".")[0]
            if root not in sys.stdlib_module_names and root != "semantic_lab":
                problems.append(f"{path.name} imports {module}")
    assert problems == []


def test_only_the_loader_of_the_seed_package_imports_a_third_party_module() -> None:
    problems = []
    for path in sorted((SRC / "seed").rglob("*.py")):
        if path.name == "load.py":
            continue
        for module in imported_modules(path):
            root = module.split(".")[0]
            if root in sys.stdlib_module_names:
                continue
            if module == "semantic_lab.domain" or module.startswith("semantic_lab.domain."):
                continue
            if module == "semantic_lab.seed" or module.startswith("semantic_lab.seed."):
                continue
            problems.append(f"{path.name} imports {module}")
    assert problems == []


def httpx_problems(root: Path) -> list[str]:
    """Each module under `root / "agent"` that imports httpx, save `agent/ollama.py` itself."""
    provider = root / "agent" / "ollama.py"
    problems = []
    for path in sorted((root / "agent").rglob("*.py")):
        if path == provider:
            continue
        for module in imported_modules(path, root):
            if module.split(".")[0] == "httpx":
                problems.append(f"{path.relative_to(root)} imports {module}")
    return problems


def test_inside_the_agent_package_only_ollama_imports_httpx() -> None:
    assert httpx_problems(SRC) == []


def test_the_httpx_guard_exempts_the_provider_and_no_other_module_named_ollama(
    tmp_path: Path,
) -> None:
    (tmp_path / "agent" / "tools").mkdir(parents=True)
    (tmp_path / "agent" / "ollama.py").write_text("import httpx\n")
    (tmp_path / "agent" / "tools" / "ollama.py").write_text("import httpx\n")

    assert httpx_problems(tmp_path) == ["agent/tools/ollama.py imports httpx"]


LOOP_AND_VOCABULARY = ("model.py", "loop.py", "trace.py", "prompt.py", "answer.py")
# What of `agent/` they may import: one another and the tool type, never a provider or a tool.
AGENT_MODULES_ALLOWED = (
    "semantic_lab.agent.model",
    "semantic_lab.agent.loop",
    "semantic_lab.agent.trace",
    "semantic_lab.agent.prompt",
    "semantic_lab.agent.answer",
    "semantic_lab.agent.tools.base",
)


def imported_names(path: Path, root: Path) -> list[str]:
    """Each module imported, and each name taken from a package of ours as `package.name`."""
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = source_module(node, path, root)
            if module.startswith("semantic_lab"):
                names += [f"{module}.{alias.name}" for alias in node.names]
            else:
                names.append(module)
    return names


def vocabulary_problems(root: Path) -> list[str]:
    """Each import of the loop and its vocabulary under `root / "agent"` that is neither the
    standard library, `domain/` nor one of `AGENT_MODULES_ALLOWED`."""
    problems = []
    for name in LOOP_AND_VOCABULARY:
        path = root / "agent" / name
        if not path.exists():
            continue
        for module in imported_names(path, root):
            if module.split(".")[0] in sys.stdlib_module_names:
                continue
            if module.startswith("semantic_lab.domain."):
                continue
            if any(module.startswith(f"{allowed}.") for allowed in AGENT_MODULES_ALLOWED):
                continue
            if module in AGENT_MODULES_ALLOWED:
                continue
            problems.append(f"{name} imports {module}")
    return problems


def test_the_loop_and_its_vocabulary_import_only_the_standard_library_domain_and_agent() -> None:
    assert {path.name for path in (SRC / "agent").glob("*.py")} >= set(LOOP_AND_VOCABULARY)
    assert vocabulary_problems(SRC) == []


def test_the_vocabulary_guard_refuses_a_provider_and_a_tool_in_the_loop(tmp_path: Path) -> None:
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "loop.py").write_text(
        "from semantic_lab.agent import ollama, trace\n"
        "from semantic_lab.agent.tools import sql\n"
        "import semantic_lab.agent.profiles\n"
        "from semantic_lab.agent.tools.base import ToolError\n"
        "from semantic_lab.domain.values import json_safe\n"
    )

    assert vocabulary_problems(tmp_path) == [
        "loop.py imports semantic_lab.agent.ollama",
        "loop.py imports semantic_lab.agent.tools.sql",
        "loop.py imports semantic_lab.agent.profiles",
    ]


def test_the_vocabulary_guard_sees_through_a_relative_import(tmp_path: Path) -> None:
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "loop.py").write_text(
        "from . import ollama, trace\n"
        "from .tools import sql\n"
        "from .tools.base import ToolError\n"
        "from ..domain.text import dumps\n"
        "from ..graph import query\n"
    )

    assert vocabulary_problems(tmp_path) == [
        "loop.py imports semantic_lab.agent.ollama",
        "loop.py imports semantic_lab.agent.tools.sql",
        "loop.py imports semantic_lab.graph.query",
    ]
