# pylint: disable=C0114,C0115,C0116
"""No function reads a module's name that it has made its own.

A name a function binds anywhere (an assignment, a for loop, a local
import) is that function's own on every line of it. So in a function as
long as web.command, a new branch that says `calls = [...]` makes every
other branch's `calls.greeting_settings()` fail with UnboundLocalError,
though they meant the calls module. This reads every function in Flash
and fails for a name that is the module's (an import, a def, a class or
a module setting) and that the function reads where none of its own
bindings of that name is sure to have run yet: every branch of every
command, including those a test never sends."""

import ast
from pathlib import Path

FLASH = Path(__file__).resolve().parent.parent / "flash"

COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp,
                  ast.GeneratorExp)


def _module_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0]
                         for a in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) \
                else [node.target]
            for target in targets:
                names.update(n.id for n in ast.walk(target)
                             if isinstance(n, ast.Name))
    return names


class _Flow:
    """Which of NAMES a function reads where it has not surely bound them
    yet, read statement by statement: a name is bound after a branch only
    if every way through it binds it, and a way that returns, raises,
    breaks or continues does not come out the other side."""

    def __init__(self, function, names: set[str]):
        self.names = names
        self.found: list[tuple[str, int]] = []
        self.hidden: list[set[str]] = []   # comprehension targets
        args = function.args
        bound = {a.arg for a in args.posonlyargs + args.args
                 + args.kwonlyargs}
        bound |= {a.arg for a in (args.vararg, args.kwarg) if a}
        self._block(function.body, frozenset(bound))

    # Statements: each takes what is bound before it, and gives back what
    # is bound after it, or None when nothing comes after it.

    def _block(self, statements, bound):
        for statement in statements:
            if bound is None:
                return None
            bound = self._statement(statement, bound)
        return bound

    @staticmethod
    def _both(*ways):
        ways = [w for w in ways if w is not None]
        if not ways:
            return None
        return frozenset.intersection(*ways)

    def _statement(self, s, bound):
        if isinstance(s, (ast.Return, ast.Raise)):
            for child in ast.iter_child_nodes(s):
                self._expr(child, bound)
            return None
        if isinstance(s, (ast.Break, ast.Continue)):
            return None
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef,
                          ast.ClassDef)):
            for expr in getattr(s, "decorator_list", []):
                self._expr(expr, bound)
            if isinstance(s, ast.ClassDef):
                for expr in s.bases + [k.value for k in s.keywords]:
                    self._expr(expr, bound)
            else:
                for expr in s.args.defaults + [
                        d for d in s.args.kw_defaults if d]:
                    self._expr(expr, bound)
            return bound | {s.name}
        if isinstance(s, (ast.Import, ast.ImportFrom)):
            return bound | {(a.asname or a.name).split(".")[0]
                            for a in s.names}
        if isinstance(s, ast.If):
            bound = self._expr(s.test, bound)
            return self._both(self._block(s.body, bound),
                              self._block(s.orelse, bound))
        if isinstance(s, (ast.For, ast.AsyncFor)):
            bound = self._expr(s.iter, bound)
            self._block(s.body, self._expr(s.target, bound))
            # The loop may not run at all: only its else and what came
            # before it are sure.
            after = self._block(s.orelse, bound)
            return bound if after is None else after
        if isinstance(s, ast.While):
            bound = self._expr(s.test, bound)
            self._block(s.body, bound)
            after = self._block(s.orelse, bound)
            return bound if after is None else after
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                bound = self._expr(item.context_expr, bound)
                if item.optional_vars is not None:
                    bound = self._expr(item.optional_vars, bound)
            return self._block(s.body, bound)
        if isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
            body = self._block(s.body, bound)
            done = self._block(s.orelse, body) if body is not None else None
            ways = [done]
            for handler in s.handlers:
                start = bound
                if handler.type is not None:
                    start = self._expr(handler.type, start)
                if handler.name:
                    start = start | {handler.name}
                ways.append(self._block(handler.body, start))
            after = self._both(*ways)
            final = self._block(s.finalbody, bound)
            if after is None or final is None:
                return None
            return after | (final - bound)
        if isinstance(s, (ast.Global, ast.Nonlocal)):
            return bound | set(s.names)
        if isinstance(s, ast.Match):
            bound = self._expr(s.subject, bound)
            ways = [bound]   # no case may match
            for case in s.cases:
                start = bound | {n.name for n in ast.walk(case.pattern)
                                 if isinstance(n, (ast.MatchAs,
                                                   ast.MatchStar))
                                 and n.name}
                ways.append(self._block(case.body, start))
            return self._both(*ways)
        # Any other statement: its expressions, values before targets.
        if isinstance(s, ast.AugAssign):
            bound = self._expr(s.value, bound)
            self._read(s.target, bound)
            return self._expr(s.target, bound)
        if isinstance(s, (ast.Assign, ast.AnnAssign)):
            if s.value is not None:
                bound = self._expr(s.value, bound)
            targets = s.targets if isinstance(s, ast.Assign) else [s.target]
            for target in targets:
                bound = self._expr(target, bound)
            return bound
        for child in ast.iter_child_nodes(s):
            bound = self._expr(child, bound)
        return bound

    # Expressions: reads checked against what is bound, stores added.

    def _read(self, node, bound):
        if isinstance(node, ast.Name) and node.id in self.names \
                and node.id not in bound \
                and not any(node.id in h for h in self.hidden):
            self.found.append((node.id, node.lineno))

    def _expr(self, node, bound):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                self._read(node, bound)
                return bound
            if any(node.id in h for h in self.hidden):
                return bound
            return bound | {node.id}
        if isinstance(node, ast.Lambda):
            for expr in node.args.defaults:
                bound = self._expr(expr, bound)
            return bound
        if isinstance(node, COMPREHENSIONS):
            bound = self._expr(node.generators[0].iter, bound)
            self.hidden.append({n.id for g in node.generators
                                for n in ast.walk(g.target)
                                if isinstance(n, ast.Name)})
            for index, generator in enumerate(node.generators):
                if index:
                    bound = self._expr(generator.iter, bound)
                for cond in generator.ifs:
                    bound = self._expr(cond, bound)
            for part in ("elt", "key", "value"):
                if getattr(node, part, None) is not None:
                    bound = self._expr(getattr(node, part), bound)
            self.hidden.pop()
            return bound
        if isinstance(node, ast.NamedExpr):
            bound = self._expr(node.value, bound)
            return bound | {node.target.id}
        if isinstance(node, ast.BoolOp):
            # Only the first part surely runs.
            after = self._expr(node.values[0], bound)
            for part in node.values[1:]:
                self._expr(part, after)
            return after
        if isinstance(node, ast.IfExp):
            bound = self._expr(node.test, bound)
            return self._both(self._expr(node.body, bound),
                              self._expr(node.orelse, bound))
        for child in ast.iter_child_nodes(node):
            bound = self._expr(child, bound)
        return bound


def _own(function) -> set[str]:
    """The names FUNCTION binds in its own scope, less those it declares
    global or nonlocal."""

    own: set[str] = set()
    declared: set[str] = set()
    todo = list(function.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            declared.update(node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef)):
            own.add(node.name)
            continue
        elif isinstance(node, (ast.Lambda, *COMPREHENSIONS)):
            continue
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            own.update((a.asname or a.name).split(".")[0]
                       for a in node.names)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx,
                                                           ast.Load):
            own.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            own.add(node.name)
        elif isinstance(node, ast.NamedExpr):
            own.add(node.target.id)
        todo.extend(ast.iter_child_nodes(node))
    return own - declared


def clashes(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    module = _module_names(tree)
    label = (path.relative_to(FLASH.parent) if FLASH in path.parents
             else path.name)
    found = []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = _own(function) & module
        if not names:
            continue
        seen = set()
        for name, line in _Flow(function, names).found:
            if name not in seen:
                seen.add(name)
                found.append(f"{label}:{line} {function.name}() reads "
                             f"{name!r}, its own local there")
    return found


def test_no_function_reads_a_module_name_it_has_made_local():
    found = [c for path in sorted(FLASH.rglob("*.py")) for c in clashes(path)]
    assert found == [], "\n".join(found)  # nosec B101


SAMPLE = """\
from . import calls, servers


def command(name):
    if name == "call-greeting":
        return calls.greeting_settings()
    if name == "dev-info":
        calls = [1, 2]
        return {"calls": calls}


def later_branch(name):
    if name == "dev-info":
        servers = []
        return servers
    if name == "servers":
        return servers.listed()


def fine(name, path):
    import calls
    if name:
        return calls.greeting_settings()
    with open(path) as f:
        servers = f.read()
    try:
        where = servers.split()
    except ValueError:
        where = []
    if where:
        found = 1
    elif name is None:
        found = 2
    else:
        raise ValueError(name)
    return [calls for calls in where], found
"""


def test_the_check_finds_a_command_that_hides_a_module(tmp_path):
    sample = tmp_path / "sample_clash.py"
    sample.write_text(SAMPLE, encoding="utf-8")
    found = clashes(sample)
    assert found == [  # nosec B101
        "sample_clash.py:6 command() reads 'calls', its own local there",
        "sample_clash.py:17 later_branch() reads 'servers', its own "
        "local there",
    ]
