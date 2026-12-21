"""ConstraintSystem -> dv-solve problem, with the meaning the constraints have
as Python.

Constraints are Python expressions, so integers do not wrap. dv-solve sizes
expressions as SystemVerilog does (32-bit constants, arithmetic that wraps at
the expression's width, unsigned when one operand is). So each top-level
constraint is evaluated as signed at a width ``W`` wide enough for every value
it can take: bounds are computed from the variables' domains, and ``W`` is 64,
or the next multiple of 64 when that is not enough. Every variable and constant
is read as a ``W``-bit signed value.

What this module cannot express it refuses (``UnsupportedConstraintError``),
naming the construct; it never leaves a constraint out.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from zuspec.ir.core.expr import BinOp, BoolOp, CmpOp, UnaryOp

from ..core.variable import VarKind
from ..core.constraints import (
    BinaryOpConstraint, BitSliceConstraint, BoolOpConstraint, CbitConstraint,
    CompareChainConstraint, CompareConstraint, ConstantConstraint,
    ImplicationConstraint, InConstraint, SextConstraint, SignedViewConstraint,
    UnaryOpConstraint, UniqueConstraint, VariableRefConstraint,
)

# dv_solve.problem operator codes (kept here so that importing this module
# does not need the library).
_ADD, _SUB, _MUL = 0, 1, 2
_BAND, _BOR, _BXOR, _SHL = 5, 6, 7, 8
_DIV, _MOD = 3, 4
_EQ, _NE, _LT, _LE, _GT, _GE = 10, 11, 12, 13, 14, 15
_AND, _OR, _ASHR = 16, 17, 18
# Only the operators up to BIN_ASHR: a problem image (SolveHandle) refuses the
# explicit signed and unsigned ones (BIN_ULT.. BIN_LSHR). With every operand
# signed, the plain ones are signed (SystemVerilog's rules).
_NEG, _NOT, _INV = 0, 1, 2

_ARITH = {BinOp.Add: _ADD, BinOp.Sub: _SUB, BinOp.Mult: _MUL,
          BinOp.BitAnd: _BAND, BinOp.BitOr: _BOR, BinOp.BitXor: _BXOR,
          BinOp.LShift: _SHL, BinOp.RShift: _ASHR, BinOp.ARShift: _ASHR}
_CMP = {CmpOp.Eq: _EQ, CmpOp.NotEq: _NE, CmpOp.Lt: _LT, CmpOp.LtE: _LE,
        CmpOp.Gt: _GT, CmpOp.GtE: _GE}
_BIN_CMP = {BinOp.Eq: CmpOp.Eq, BinOp.NotEq: CmpOp.NotEq, BinOp.Lt: CmpOp.Lt,
            BinOp.LtE: CmpOp.LtE, BinOp.Gt: CmpOp.Gt, BinOp.GtE: CmpOp.GtE}

# A shift by more than this many bits would need an expression wider than
# anything a constraint means; refused rather than truncated.
_MAX_SHIFT = 512


class UnsupportedConstraintError(Exception):
    """The native backend cannot express something the problem asks for.

    Nothing may be left out of the native problem quietly: the solver would
    then return values that break the user's constraint. ``randomize`` reports
    this as a ``RandomizationError``.
    """


def _refuse(constraint, why: str):
    raise UnsupportedConstraintError(
        f"the native solver backend does not support {why}: {constraint!r}. "
        "Set ZSP_SOLVER_BACKEND=python to use the Python solver.")


def _signed_bits(lo: int, hi: int) -> int:
    """Bits of the smallest signed type holding lo..hi."""
    n = 1
    while lo < -(1 << (n - 1)) or hi > (1 << (n - 1)) - 1:
        n += 1
    return n


def _var_shape(var) -> Tuple[int, bool, List[Tuple[int, int]]]:
    """(width, signed, intervals) of a variable as dv-solve declares it."""
    ivs = [(int(a), int(b)) for a, b in var.domain.intervals]
    if not ivs:
        _refuse(var.domain, f"an empty domain (variable {var.name!r})")
    lo, hi = ivs[0][0], ivs[-1][1]
    signed = bool(getattr(var.domain, "signed", False)) or lo < 0
    width = int(getattr(var.domain, "width", 0) or 0)
    need = _signed_bits(lo, hi) if signed else max(1, hi.bit_length())
    return max(width, need), signed, ivs


class _Problem:
    """Builds one dv-solve problem from a ConstraintSystem."""

    def __init__(self, pb, system, max_width: int):
        self.pb = pb
        self.system = system
        self.max_width = max_width
        self.ids: Dict[str, int] = {}
        self.shape: Dict[str, Tuple[int, bool]] = {}
        self.W = 64

    # ---- variables -----------------------------------------------------
    def declare(self):
        pb = self.pb
        for name, var in self.system.variables.items():
            width, signed, ivs = _var_shape(var)
            if width > self.max_width:
                _refuse(var.domain, f"a {width}-bit variable ({name!r})")
            vid = len(self.ids)
            lo, hi = ivs[0][0], ivs[-1][1]
            if width > 64 or hi >= (1 << 64) or lo < -(1 << 63):
                pb.add_var(vid, width, signed, -(1 << 63) if signed else 0, (1 << 63) - 1)
                narrowed = True
            else:
                # Bounds are 64-bit patterns: 2**64 - 1 of a u64 is -1.
                wrap = lambda v: v - (1 << 64) if v >= (1 << 63) else v
                pb.add_var(vid, width, signed, wrap(lo), wrap(hi))
                narrowed = len(ivs) > 1
            self.ids[name] = vid
            self.shape[name] = (width, signed)
            if getattr(var, "kind", None) == VarKind.RANDC:
                pb.set_var_kind(vid, 2)                  # VAR_RANDC
            if narrowed:
                full = (-(1 << (width - 1)), (1 << (width - 1)) - 1) if signed \
                    else (0, (1 << width) - 1)
                if ivs != [full]:
                    self._with_width(ivs)
                    self.pb.add_constraint(self._in_ranges(self.var(name), ivs))
        return dict(self.ids)

    def distributions(self):
        for name, var in self.system.variables.items():
            d = var.distribution
            if d is None:
                continue
            per = getattr(d, "per_value", None) or [True] * len(d.ranges)
            entries = []
            for r, w, pv in zip(d.ranges, d.weights, per):
                lo, hi = (r, r) if isinstance(r, int) else r
                if not (-(1 << 63) <= lo <= hi < (1 << 63)):
                    _refuse(d, f"a distribution over values past 64 bits ({name!r})")
                entries.append({"lo": lo, "hi": hi, "weight": int(w), "is_per_value": bool(pv)})
            self.pb.add_dist(self.ids[name], entries)

    # ---- width ---------------------------------------------------------
    def _with_width(self, *bounds_lists):
        lo = min([0] + [a for ivs in bounds_lists for a, _ in ivs])
        hi = max([0] + [b for ivs in bounds_lists for _, b in ivs])
        self.W = self._round(_signed_bits(lo, hi))

    def _round(self, bits: int) -> int:
        w = 64 if bits <= 64 else (bits + 63) // 64 * 64
        if w > self.max_width:
            raise UnsupportedConstraintError(
                f"the native solver backend does not support a constraint whose values "
                f"need {bits} bits (at most {self.max_width})")
        return w

    def bounds(self, c, acc: List[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
        """Value range of c as an integer (None: c is a condition); every
        intermediate range is appended to acc."""
        r = self._bounds(c, acc)
        if r is not None:
            acc.append(r)
        return r

    def _as_int_bounds(self, c, acc):
        r = self.bounds(c, acc)
        return (0, 1) if r is None else r

    def _bounds(self, c, acc):
        B = self._as_int_bounds
        if isinstance(c, ConstantConstraint):
            return (int(c.value), int(c.value))
        if isinstance(c, VariableRefConstraint):
            name = c.variable.name
            if name not in self.ids:
                _refuse(c, "a reference to an unknown variable")
            ivs = c.variable.domain.intervals
            return (int(ivs[0][0]), int(ivs[-1][1]))
        if isinstance(c, BinaryOpConstraint):
            if c.op in _BIN_CMP or c.op in (BinOp.And, BinOp.Or):
                self.bounds(c.left, acc), self.bounds(c.right, acc)
                return None
            a, b = B(c.left, acc), B(c.right, acc)
            m = max(abs(a[0]), abs(a[1]))
            if c.op == BinOp.Add:
                return (a[0] + b[0], a[1] + b[1])
            if c.op == BinOp.Sub:
                return (a[0] - b[1], a[1] - b[0])
            if c.op == BinOp.Mult:
                p = [x * y for x in a for y in b]
                return (min(p), max(p))
            if c.op in (BinOp.Div, BinOp.FloorDiv):
                return (-m, m)
            if c.op == BinOp.Mod:
                n = max(abs(b[0]), abs(b[1]))
                return (-n, n)
            if c.op in (BinOp.BitAnd, BinOp.BitOr, BinOp.BitXor):
                k = max(_signed_bits(*a), _signed_bits(*b))
                return (-(1 << (k - 1)), (1 << (k - 1)) - 1)
            if c.op == BinOp.LShift:
                s = max(b[1], 0)
                if s > _MAX_SHIFT:
                    _refuse(c, f"a shift by up to {s} bits")
                return (-(m << s), m << s)
            if c.op in (BinOp.RShift, BinOp.ARShift):
                return (min(a[0], 0), max(a[1], 0))
            if c.op == BinOp.Exp:
                e = self._const(c.right)
                if e is None or not 0 <= e <= 64:
                    _refuse(c, "'**' with an exponent that is not a constant 0..64")
                p = [a[0] ** e, a[1] ** e, 0 if a[0] <= 0 <= a[1] else a[0] ** e]
                return (min(p), max(p))
            _refuse(c, f"the operator {c.op}")
        if isinstance(c, UnaryOpConstraint):
            if c.op == UnaryOp.Not:
                self.bounds(c.operand, acc)
                return None
            a = B(c.operand, acc)
            if c.op == UnaryOp.USub:
                return (-a[1], -a[0])
            if c.op == UnaryOp.UAdd:
                return a
            if c.op == UnaryOp.Invert:
                return (-a[1] - 1, -a[0] - 1)
            _refuse(c, f"the operator {c.op}")
        if isinstance(c, (BoolOpConstraint, CompareConstraint, CompareChainConstraint,
                          ImplicationConstraint, InConstraint, UniqueConstraint)):
            for s in self._children(c):
                self.bounds(s, acc)
            return None
        if isinstance(c, (SextConstraint, SignedViewConstraint)):
            n = self._sext_bits(c)
            self.bounds(c.value if isinstance(c, SextConstraint) else c.inner, acc)
            return (-(1 << (n - 1)), (1 << (n - 1)) - 1)
        if isinstance(c, CbitConstraint):
            self.bounds(c.expr, acc)
            return (0, 1)
        if isinstance(c, BitSliceConstraint):
            hi, lo = self._slice(c)
            return (0, (1 << (hi - lo + 1)) - 1)
        _refuse(c, type(c).__name__)

    def _children(self, c):
        if isinstance(c, BoolOpConstraint):
            return list(c.values)
        if isinstance(c, CompareConstraint):
            return [c.left, c.right]
        if isinstance(c, CompareChainConstraint):
            return [c.left] + list(c.comparators)
        if isinstance(c, ImplicationConstraint):
            return [c.condition, c.then_constraint] + (
                [c.else_constraint] if c.else_constraint is not None else [])
        if isinstance(c, InConstraint):
            return [VariableRefConstraint(c.variable)]
        if isinstance(c, UniqueConstraint):
            return [VariableRefConstraint(v) for v in c.unique_variables]
        return []

    @staticmethod
    def _const(c) -> Optional[int]:
        if isinstance(c, ConstantConstraint):
            return int(c.value)
        if isinstance(c, UnaryOpConstraint) and c.op == UnaryOp.USub \
                and isinstance(c.operand, ConstantConstraint):
            return -int(c.operand.value)
        return None

    def _sext_bits(self, c) -> int:
        if isinstance(c, SignedViewConstraint):
            n = int(c.width)
        else:
            n = self._const(c.bits)
            if n is None:
                _refuse(c, "sext() with a bit count that is not a constant")
        if n < 1:
            _refuse(c, f"sext() to {n} bits")
        return n

    def _slice(self, c) -> Tuple[int, int]:
        hi, lo = max(c.lower, c.upper), min(c.lower, c.upper)
        width, _ = self.shape.get(c.variable.name, (0, False))
        if c.variable.name not in self.ids:
            _refuse(c, "a slice of an unknown variable")
        if lo < 0 or hi >= width:
            _refuse(c, f"a slice [{hi}:{lo}] of a {width}-bit variable")
        return hi, lo

    # ---- expressions at width W ----------------------------------------
    def const(self, v: int) -> int:
        if self.W == 64:
            return self.pb.expr_const(v, True, 64)
        return self.pb.expr_const_wide(v, self.W, True)

    def var(self, name: str) -> int:
        width, signed = self.shape[name]
        ref = self.pb.expr_var(self.ids[name])
        if width == self.W and signed:
            return ref
        return self.pb.expr_cast(ref, self.W, True)

    def _in_ranges(self, x: int, ivs) -> int:
        if all(a == b for a, b in ivs):
            return self.pb.expr_in_set(x, [self.const(a) for a, _ in ivs])
        return self.pb.expr_in_ranges(x, [(self.const(a), self.const(b)) for a, b in ivs])

    def _floor_mod(self, a: int, b: int) -> int:
        """Python's a % b from the truncating one (sign of a): add b when the
        remainder is not 0 and its sign differs from b's."""
        pb = self.pb
        r = pb.expr_binary(_MOD, a, b)
        zero = self.const(0)
        fix = pb.expr_binary(_AND, pb.expr_binary(_NE, r, zero),
                             pb.expr_binary(_NE, pb.expr_binary(_LT, r, zero),
                                            pb.expr_binary(_LT, b, zero)))
        return pb.expr_ite(fix, pb.expr_binary(_ADD, r, b), r)

    def as_int(self, c) -> int:
        ref, is_bool = self.emit(c)
        if is_bool:
            return self.pb.expr_ite(ref, self.const(1), self.const(0))
        return ref

    def as_bool(self, c) -> int:
        ref, is_bool = self.emit(c)
        if is_bool:
            return ref
        return self.pb.expr_binary(_NE, ref, self.const(0))

    def emit(self, c) -> Tuple[int, bool]:
        """(expression, whether it is a condition)."""
        pb = self.pb
        if isinstance(c, ConstantConstraint):
            return self.const(int(c.value)), False
        if isinstance(c, VariableRefConstraint):
            return self.var(c.variable.name), False
        if isinstance(c, BinaryOpConstraint):
            if c.op in _BIN_CMP:
                return pb.expr_binary(_CMP[_BIN_CMP[c.op]], self.as_int(c.left),
                                      self.as_int(c.right)), True
            if c.op in (BinOp.And, BinOp.Or):
                return pb.expr_binary(_AND if c.op == BinOp.And else _OR,
                                      self.as_bool(c.left), self.as_bool(c.right)), True
            if c.op == BinOp.Exp:
                e = self._const(c.right)
                a = self.as_int(c.left)
                r = self.const(1)
                for _ in range(e):
                    r = pb.expr_binary(_MUL, r, a)
                return r, False
            a, b = self.as_int(c.left), self.as_int(c.right)
            if c.op == BinOp.Mod:                        # Python %: sign of the divisor
                return self._floor_mod(a, b), False
            if c.op in (BinOp.Div, BinOp.FloorDiv):      # Python //: rounds down
                return pb.expr_binary(_DIV, pb.expr_binary(_SUB, a, self._floor_mod(a, b)),
                                      b), False
            op = _ARITH.get(c.op)
            if op is None:
                _refuse(c, f"the operator {c.op}")
            return pb.expr_binary(op, a, b), False
        if isinstance(c, UnaryOpConstraint):
            if c.op == UnaryOp.Not:
                return pb.expr_unary(_NOT, self.as_bool(c.operand)), True
            if c.op == UnaryOp.UAdd:
                return self.as_int(c.operand), False
            if c.op == UnaryOp.USub:
                return pb.expr_unary(_NEG, self.as_int(c.operand)), False
            if c.op == UnaryOp.Invert:
                return pb.expr_unary(_INV, self.as_int(c.operand)), False
            _refuse(c, f"the operator {c.op}")
        if isinstance(c, BoolOpConstraint):
            refs = [self.as_bool(v) for v in c.values]
            op = _AND if c.op == BoolOp.And else _OR
            r = refs[0]
            for x in refs[1:]:
                r = pb.expr_binary(op, r, x)
            return r, True
        if isinstance(c, CompareConstraint):
            if c.op not in _CMP:
                _refuse(c, f"the operator {c.op}")
            return pb.expr_binary(_CMP[c.op], self.as_int(c.left), self.as_int(c.right)), True
        if isinstance(c, CompareChainConstraint):
            parts = [c.left] + list(c.comparators)
            refs = []
            for op, l, r in zip(c.ops, parts, parts[1:]):
                if op not in _CMP:
                    _refuse(c, f"the operator {op}")
                refs.append(pb.expr_binary(_CMP[op], self.as_int(l), self.as_int(r)))
            out = refs[0]
            for x in refs[1:]:
                out = pb.expr_binary(_AND, out, x)
            return out, True
        if isinstance(c, ImplicationConstraint):
            cond = self.as_bool(c.condition)
            out = pb.expr_binary(_OR, pb.expr_unary(_NOT, cond), self.as_bool(c.then_constraint))
            if c.else_constraint is not None:
                out = pb.expr_binary(_AND, out,
                                     pb.expr_binary(_OR, cond, self.as_bool(c.else_constraint)))
            return out, True
        if isinstance(c, InConstraint):
            if not c.ranges:
                return pb.expr_binary(_EQ, self.const(0), self.const(1)), True
            return self._in_ranges(self.var(c.variable.name), c.ranges), True
        if isinstance(c, UniqueConstraint):
            # Under a condition: every pair differs. (A top-level unique is
            # an all-different in _Problem.constraints.)
            vs = [self.var(v.name) for v in c.unique_variables]
            out = None
            for i in range(len(vs)):
                for j in range(i + 1, len(vs)):
                    ne = pb.expr_binary(_NE, vs[i], vs[j])
                    out = ne if out is None else pb.expr_binary(_AND, out, ne)
            return out, True
        if isinstance(c, (SextConstraint, SignedViewConstraint)):
            n = self._sext_bits(c)
            v = self.as_int(c.value if isinstance(c, SextConstraint) else c.inner)
            if n >= self.W:
                return v, False
            low = pb.expr_cast(pb.expr_extract(v, n - 1, 0), n, True)
            return pb.expr_cast(low, self.W, True), False
        if isinstance(c, CbitConstraint):
            return pb.expr_ite(self.as_bool(c.expr), self.const(1), self.const(0)), False
        if isinstance(c, BitSliceConstraint):
            hi, lo = self._slice(c)
            bits = pb.expr_extract(pb.expr_var(self.ids[c.variable.name]), hi, lo)
            return pb.expr_cast(bits, self.W, True), False
        _refuse(c, type(c).__name__)

    # ---- constraints ---------------------------------------------------
    def constraints(self):
        for c in self.system.constraints:
            if isinstance(c, UniqueConstraint):
                names = [v.name for v in c.unique_variables]
                unknown = [n for n in names if n not in self.ids]
                if unknown:
                    _refuse(c, f"unique over unknown variables {unknown}")
                if len({self.shape[n] for n in names}) == 1:
                    self.pb.add_all_different([self.ids[n] for n in names])
                    continue
            acc: List[Tuple[int, int]] = []
            self.bounds(c, acc)
            self._with_width(acc)
            self.pb.add_constraint(self.as_bool(c))


def build_problem(system):
    """Translate a ConstraintSystem into a SolveProblemBuilder.

    Returns (builder, var_map) where var_map maps every variable name to its
    dv-solve id.
    """
    from dv_solve.builder import SolveProblemBuilder
    from dv_solve.lib import max_width
    pb = SolveProblemBuilder()
    p = _Problem(pb, system, max_width())
    var_map = p.declare()
    p.distributions()
    p.constraints()
    return pb, var_map
