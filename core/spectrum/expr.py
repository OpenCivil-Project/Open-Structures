"""
Restricted math-expression evaluator for user-defined spectrum formulas.

Never uses eval()/exec(). The expression is parsed with `ast`, every node is
checked against a whitelist and turned into a closure. Only numbers, the
names handed in by the caller, a few constants and a few math functions are
allowed. Anything else (attribute access, strings, lambdas, comprehensions,
imports, subscripts ...) raises ExprError at compile time.
"""
import ast
import math
import operator


class ExprError(ValueError):
    """Raised for any invalid or un-evaluable expression."""


MAX_LEN = 500

_FUNCS = {
    "sqrt": math.sqrt, "exp": math.exp,
    "log": math.log, "ln": math.log, "log10": math.log10,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "atan": math.atan,
    "abs": abs, "min": min, "max": max, "pow": math.pow,
}
CONSTANTS = {"pi": math.pi, "e": math.e, "inf": math.inf}
RESERVED = set(_FUNCS) | {"T", "inf"}        # pi and e may be redefined by the user

_BIN = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_CMP = {
    ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
    ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne,
}


def _build(node, names):
    """Turn an AST node into a function env(dict) -> value."""
    if isinstance(node, ast.Expression):
        return _build(node.body, names)

    if isinstance(node, ast.Constant):
        v = node.value
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ExprError("Only numbers are allowed as literals.")
        v = float(v)
        return lambda env: v

    if isinstance(node, ast.Name):
        nm = node.id
        if nm in names:                       # user parameter / T (may shadow pi, e)
            return lambda env: env[nm]
        if nm in CONSTANTS:
            v = CONSTANTS[nm]
            return lambda env: v
        raise ExprError(f"Unknown name '{nm}'.")

    if isinstance(node, ast.BinOp):
        op = _BIN.get(type(node.op))
        if op is None:
            raise ExprError("Operator not allowed (use + - * / ** %).")
        l, r = _build(node.left, names), _build(node.right, names)
        return lambda env: op(l(env), r(env))

    if isinstance(node, ast.UnaryOp):
        op = _UN.get(type(node.op))
        if op is None:
            raise ExprError("Unary operator not allowed.")
        a = _build(node.operand, names)
        return lambda env: op(a(env))

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS:
            raise ExprError("Only these functions are allowed: "
                            + ", ".join(sorted(_FUNCS)) + ".")
        if node.keywords:
            raise ExprError("Keyword arguments are not allowed.")
        fn = _FUNCS[node.func.id]
        args = [_build(a, names) for a in node.args]
        if not args:
            raise ExprError(f"{node.func.id}() needs an argument.")
        return lambda env: fn(*[a(env) for a in args])

    if isinstance(node, ast.Compare):
        parts = [_build(node.left, names)] + [_build(c, names) for c in node.comparators]
        ops = []
        for o in node.ops:
            f = _CMP.get(type(o))
            if f is None:
                raise ExprError("Comparison operator not allowed.")
            ops.append(f)

        def cmp(env):
            vals = [p(env) for p in parts]
            return all(f(vals[i], vals[i + 1]) for i, f in enumerate(ops))
        return cmp

    if isinstance(node, ast.IfExp):
        t, a, b = _build(node.test, names), _build(node.body, names), _build(node.orelse, names)
        return lambda env: a(env) if t(env) else b(env)

    raise ExprError(f"'{type(node).__name__}' is not allowed in an expression.")


class Expr:
    """Compiled expression. Call with a dict of variable values."""

    def __init__(self, src, names):
        if isinstance(src, (int, float)) and not isinstance(src, bool):
            src = repr(float(src))
        if not isinstance(src, str):
            raise ExprError("Expression must be text or a number.")
        src = src.strip().replace("^", "**")
        if not src:
            raise ExprError("Expression is empty.")
        if len(src) > MAX_LEN:
            raise ExprError("Expression is too long.")
        try:
            tree = ast.parse(src, mode="eval")
        except SyntaxError as exc:
            raise ExprError(f"Syntax error: {exc.msg}.") from None
        self.src = src
        self._fn = _build(tree, set(names))

    def __call__(self, env):
        try:
            v = self._fn(env)
        except ZeroDivisionError:
            raise ExprError("Division by zero.") from None
        except OverflowError:
            raise ExprError("Numeric overflow.") from None
        except ValueError as exc:
            raise ExprError(f"Math domain error ({exc}).") from None
        return float(v)


def check_param_name(name):
    if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
        raise ExprError(f"'{name}' is not a valid parameter name.")
    if name in RESERVED:
        raise ExprError(f"'{name}' is reserved (T, inf and function names).")
