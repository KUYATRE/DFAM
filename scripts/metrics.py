"""Inventory Python source, dependency cycles and review thresholds (run from root)."""
import argparse
import ast
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
from statistics import mean

from radon.visitors import ComplexityVisitor


def inventory():
    files = {}
    for pattern in ("*.py", "app/**/*.py", "utils/**/*.py", "process_logs/**/*.py",
                    "tests/**/*.py", "benchmarks/**/*.py", "scripts/**/*.py"):
        for path in sorted(Path().glob(pattern)):
            files[path] = path.read_text(encoding="utf-8-sig")
    return files


def dependencies(tree, modules):
    """Project uses absolute imports. Include function-level imports as well."""
    result = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        elif isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        else:
            continue
        result.update(modules & set(names))
    return sorted(result)


def measure():
    files = inventory()
    sources = {p.with_suffix("").as_posix().replace("/", "."): p for p in files
               if p.parts[0] not in {"tests", "benchmarks", "scripts"}}
    graph, classes, functions, scores = {}, {}, {}, {}
    for module, path in sources.items():
        tree = ast.parse(files[path])
        graph[module] = dependencies(tree, sources.keys())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            name = f"{path.as_posix()}:{node.lineno} {node.name}"
            size = node.end_lineno - node.lineno + 1
            if isinstance(node, ast.ClassDef):
                classes[name] = size
            else:
                functions[name] = size
                scores[name] = ComplexityVisitor.from_ast(node).functions[0].complexity
    try:
        tuple(TopologicalSorter(graph).static_order())
        cycle = []
    except CycleError as error:
        cycle = error.args[1]
    lines = {p.as_posix(): len(src.splitlines()) for p, src in files.items()}
    totals = dict(files=len(files), lines=sum(lines.values()), program_files=len(sources),
                  program_lines=sum(lines[p.as_posix()] for p in sources.values()),
                  main=lines["main.py"], classes=len(classes), functions=len(functions),
                  max_class=max(classes.values()), max_function=max(functions.values()),
                  mean_function=round(mean(functions.values()), 2),
                  max_cc=max(scores.values()), mean_cc=round(mean(scores.values()), 2),
                  cc_over_10=sum(v > 10 for v in scores.values()))
    return dict(totals=totals, cycle=cycle, dependencies=graph, files=lines,
                classes=classes, functions=functions, complexity=scores)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    report = measure()
    if args.output:
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    baseline = json.loads(args.compare.read_text(encoding="utf-8"))["totals"] if args.compare else {}
    for key, value in report["totals"].items():
        change = f" ({value - baseline[key]:+.2f})" if key in baseline else ""
        print(f"{key}: {value}{change}")
    for key, threshold in (("files", 500), ("classes", 300), ("functions", 50), ("complexity", 10)):
        values = report[key]
        large = sorted((size, name) for name, size in values.items() if size > threshold)
        print(f"{key} > {threshold}: {len(large)}")
        for size, name in reversed(large):
            print(f"{size:5} {name}")
    if report["cycle"]:
        raise SystemExit("Import cycle: " + " -> ".join(report["cycle"]))
    print("No project import cycles")


if __name__ == "__main__":
    main()
