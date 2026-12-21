"""Native C solver back-end.

Translates the constraint AST produced by ``ConstraintSystemBuilder`` into
calls to the C ``SolveProblemBuilder`` API, compiles with ``SolveCtx``, and
reads back the solution.
"""
from __future__ import annotations

import ctypes as _ctypes
import math
import weakref
from typing import Any, Dict, List, Optional, Tuple

from zuspec.ir.core.expr import BinOp, UnaryOp, BoolOp, CmpOp

from ..core.constraint import Constraint
from ..core.constraints import (
    ConstantConstraint, VariableRefConstraint, BinaryOpConstraint,
    UnaryOpConstraint, BoolOpConstraint, CompareConstraint,
    CompareChainConstraint, ImplicationConstraint, InConstraint,
    UniqueConstraint, SextConstraint, CbitConstraint, SignedViewConstraint,
)

# ------------------------------------------------------------------ #
# BinOp mapping: Python IR enum  →  C BIN_* int                      #
# Must match the BinOp enum in zsp_problem.h                         #
# ------------------------------------------------------------------ #
_BINOP_MAP = {
    BinOp.Add:    0,   # BIN_ADD
    BinOp.Sub:    1,   # BIN_SUB
    BinOp.Mult:   2,   # BIN_MUL
    BinOp.Div:    3,   # BIN_DIV
    BinOp.Mod:    4,   # BIN_MOD
    BinOp.BitAnd: 5,   # BIN_BAND
    BinOp.BitOr:  6,   # BIN_BOR
    BinOp.BitXor: 7,   # BIN_BXOR
    BinOp.LShift: 8,   # BIN_LSHIFT
    BinOp.RShift: 9,   # BIN_RSHIFT
    BinOp.Eq:     10,  # BIN_EQ
    BinOp.NotEq:  11,  # BIN_NEQ
    BinOp.Lt:     12,  # BIN_LT
    BinOp.LtE:    13,  # BIN_LTE
    BinOp.Gt:     14,  # BIN_GT
    BinOp.GtE:    15,  # BIN_GTE
    BinOp.And:    16,  # BIN_AND
    BinOp.Or:     17,  # BIN_OR
}

_CMPOP_TO_BINOP = {
    CmpOp.Eq:    10,
    CmpOp.NotEq: 11,
    CmpOp.Lt:    12,
    CmpOp.LtE:   13,
    CmpOp.Gt:    14,
    CmpOp.GtE:   15,
}

_UNARYOP_MAP = {
    UnaryOp.USub:   0,  # UN_NEG
    UnaryOp.Not:    1,  # UN_NOT
    UnaryOp.Invert: 2,  # UN_INVERT
}


from .native_emit import UnsupportedConstraintError, _refuse  # noqa: F401  (re-exported)




def bench_native_loop(cls, n, seed=1):
    """Run *n* solves of *cls* in a tight native loop.

    Returns ``(elapsed_ns, n_ok, solutions)`` where each solution is a
    dict mapping field names to values.  The compile cost is excluded
    from the timing.

    This is the benchmark-specific fast path: one Python call for N
    randomizations.
    """
    import time
    from .._core_solve import _extract_struct_type, RandomizationError
    from ..frontend.constraint_system_builder import ConstraintSystemBuilder
    from dv_solve.builder import SolveProblemBuilder
    from dv_solve.ctx import SolveCtx, SOLVE_OK

    # Build
    struct_type = _extract_struct_type(cls(
        **{f["name"]: f.get("default", 0)
           for f in __import__("zuspec.dataclasses", fromlist=["extract_rand_fields"]).extract_rand_fields(cls)}
    ))
    builder = ConstraintSystemBuilder()
    system = builder.build_from_struct(struct_type)

    pb, var_map = _build_native_problem(system)
    problem_bytes, _sz = pb.finalize()

    # Identify field-only variables (exclude compiler temps)
    import zuspec.dataclasses as zdc
    field_names = [f["name"] for f in zdc.extract_rand_fields(cls)]
    ordered_fields = [f for f in field_names if f in var_map]
    n_vars = len(ordered_fields)
    var_ids = (_ctypes.c_uint32 * n_vars)(*(var_map[f] for f in ordered_fields))

    # Compile once
    try:
        ctx = SolveCtx(problem_bytes)
    except Exception as exc:
        raise RuntimeError(
            f"Native compile failed ({exc}); "
            "this constraint set may require features not yet supported "
            "by the C solver."
        ) from exc

    # Timed loop
    t0 = time.perf_counter_ns()
    # Adaptive shave: skip for small problems, scale with var count
    if n_vars <= 3:
        shave = 0
    elif n_vars <= 8:
        shave = n_vars * 2
    else:
        shave = min(n_vars * 4, 100)
    n_ok, raw = ctx.solve_n(n, var_ids, n_vars, base_seed=seed,
                            max_shave_iters=shave)
    elapsed = time.perf_counter_ns() - t0

    # Convert to dicts
    solutions = [dict(zip(ordered_fields, vals)) for vals in raw]

    ctx.destroy()
    return elapsed, n_ok, solutions


class NativeSolverBackend:
    """Back-end that drives the native C constraint solver."""

    @property
    def name(self) -> str:
        return "native"

    @property
    def available(self) -> bool:
        try:
            from dv_solve.lib import _load_lib
            return _load_lib() is not None
        except Exception:
            return False

    def randomize(
        self,
        obj: Any,
        seed: Optional[int] = None,
        timeout_ms: Optional[int] = 1000,
    ) -> None:
        from .._core_solve import _extract_struct_type, RandomizationError

        cls = obj.__class__
        entry = _cached_entry(cls, obj)
        if entry is None:
            struct_type = _extract_struct_type(obj)
            system, used = _build_system(struct_type, obj)
            entry = _Prepared(system)
            _store_entry(cls, obj, used, entry)
        entry.solve_into(obj, seed)

    def solve_system(self, obj: Any, system, seed: Optional[int] = None) -> None:
        """Solve a ConstraintSystem built for *obj* (randomize_with's class
        and inline constraints) and write the solution into *obj*."""
        _Prepared(system).solve_into(obj, seed, keep_handle=False)

    def randomize_with(
        self,
        obj: Any,
        with_block: Any,
        seed: Optional[int] = None,
        timeout_ms: Optional[int] = 1000,
    ) -> None:
        raise NotImplementedError(
            "use zuspec.be.py.solver.api.randomize_with; it builds the system "
            "and calls solve_system")


class _Recording(dict):
    """A dict that notes which keys were read (the bound values a class's
    constraints actually use, for the cache key)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.read = set()

    def __getitem__(self, k):
        self.read.add(k)
        return super().__getitem__(k)

    def get(self, k, default=None):
        self.read.add(k)
        return super().get(k, default)

    def __contains__(self, k):
        self.read.add(k)
        return super().__contains__(k)


def _build_system(struct_type, obj):
    """The ConstraintSystem of *obj*, with its non-rand fields folded in as
    constants; and the bound paths read (None when the result depends on
    more than those, so it must not be reused)."""
    from .._core_solve import RandomizationError
    from ..frontend.constraint_system_builder import ConstraintSystemBuilder, BuildError
    builder = ConstraintSystemBuilder()
    p = builder.expr_parser
    p.bound_values = _Recording(p.bound_values)
    p.list_values = _Recording(p.list_values)
    try:
        system = builder.build_from_struct(struct_type, obj=obj)
    except BuildError as exc:
        # Mirror the Python backend: the activity runner recognizes a
        # RandomizationError for actions with nothing to randomize.
        raise RandomizationError(
            f"Native solver: failed to build constraint system: {exc}") from exc
    if p.resource_pools or p.used_pool_values or p._lock_fields:
        return system, None
    used = tuple(sorted(("v", k) for k in p.bound_values.read if k in p.bound_values)) \
        + tuple(sorted(("l", k) for k in p.list_values.read if k in p.list_values))
    return system, used


def _bound_key(obj, used):
    """The values of *used* paths on *obj*, or None if one cannot be read."""
    from .._core_solve import _getattr_dotted
    key = []
    for kind, path in used:
        if kind == "v":
            v = _getattr_dotted(obj, path)
            if v is None and ".t." in f".{path}.":
                v = _getattr_dotted(obj, path.replace(".t.", ".").replace(".t", "", 1)
                                    if path.endswith(".t") else path.replace(".t.", "."))
        else:
            cur = obj
            for part in path.split("."):
                cur = getattr(cur, part, None)
            v = tuple(x for x in cur if isinstance(x, int)) if isinstance(cur, list) else None
        if v is None:
            return None
        key.append(v)
    return tuple(key)


# cls -> (used bound paths, {their values: _Prepared}); used None: not cached
_entries: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _cached_entry(cls, obj):
    got = _entries.get(cls)
    if got is None or got[0] is None:
        return None
    key = _bound_key(obj, got[0])
    return None if key is None else got[1].get(key)


def _store_entry(cls, obj, used, entry):
    if used is None:
        _entries[cls] = (None, {})
        return
    key = _bound_key(obj, used)
    if key is None:
        return
    got = _entries.get(cls)
    if got is None or got[0] != used:
        got = _entries[cls] = (used, {})
    if len(got[1]) < 256:
        got[1][key] = entry


class _Prepared:
    """A ConstraintSystem compiled for dv-solve, solved per call. With randc
    variables each object keeps its own handle, so that its randc values
    cycle (IEEE 1800 18.4.2) as SystemVerilog's do."""

    def __init__(self, system):
        from .._core_solve import RandomizationError
        from dv_solve.handle import SolveHandle
        try:
            pb, var_map = _build_native_problem(system)
            self.buf = pb.finalize_bytes()
        except UnsupportedConstraintError as exc:
            raise RandomizationError(f"Native solver: {exc}") from exc
        except Exception as exc:
            raise RandomizationError(f"Native solver: failed to build problem: {exc}") from exc
        from .native_emit import _var_shape
        self.system = system
        self.var_map = var_map
        n = len(var_map)
        self.spec = [None] * n
        for name, vid in var_map.items():
            width, signed, _ = _var_shape(system.variables[name])
            self.spec[vid] = (width, signed)
        self.randc = bool(system.randc_variables)
        self._handle = None
        self._per_obj: Dict[int, Any] = {}
        self._SolveHandle = SolveHandle

    def _handle_for(self, obj, keep_handle):
        if not keep_handle:
            return self._SolveHandle(self.buf, self.spec)
        if not self.randc:
            if self._handle is None:
                self._handle = self._SolveHandle(self.buf, self.spec)
            return self._handle
        h = self._per_obj.get(id(obj))
        if h is None:
            h = self._per_obj[id(obj)] = self._SolveHandle(self.buf, self.spec)
            try:
                weakref.finalize(obj, self._per_obj.pop, id(obj), None)
            except TypeError:
                pass        # not weak-referenceable: kept for the process
        return h

    def solve_into(self, obj, seed, keep_handle=True):
        from .._core_solve import RandomizationError, _apply_solution
        from dv_solve.handle import RANDOMIZE_OK, RANDOMIZE_UNSAT
        import random as _random
        if seed is None:
            seed = _random.getrandbits(64)
        rc, values, _ = self._handle_for(obj, keep_handle).randomize(seed)
        if rc != RANDOMIZE_OK:
            why = "no solution exists (UNSAT)" if rc == RANDOMIZE_UNSAT else f"error {rc}"
            raise RandomizationError(f"No solution found (native: {why})")
        _apply_solution(obj, {name: values[vid] for name, vid in self.var_map.items()},
                        self.system)


def _build_native_problem(system):
    """Translate a ConstraintSystem into a SolveProblemBuilder: (builder,
    var_map). See native_emit."""
    from .native_emit import build_problem
    return build_problem(system)
