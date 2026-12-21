"""The native solver backend refuses what it cannot express, and nothing is
left out quietly.

It used to leave such a constraint out and return values that broke it:
`self.a in [3, 7, 200]` was ignored on the default backend. Membership, gapped
domains and a conditional unique are now translated (test_native_features.py
covers every documented feature); these tests keep the ones that are refused.
"""
import pytest

pytest.importorskip("dv_solve")

from zuspec.dataclasses import constraint, dataclass, implies, rand, randomize_with
from zuspec.be.py.solver._core_solve import RandomizationError
from zuspec.be.py.solver.backend.native_backend import (
    NativeSolverBackend, UnsupportedConstraintError, _build_native_problem)
from zuspec.be.py.solver.backend.registry import get_backend
from zuspec.be.py.solver.core.constraint_system import ConstraintSystem
from zuspec.be.py.solver.core.constraints import (
    CompareConstraint, ConstantConstraint, ImplicationConstraint, UniqueConstraint,
    VariableRefConstraint)
from zuspec.be.py.solver.core.domain import IntDomain
from zuspec.be.py.solver.core.variable import Variable
from zuspec.ir.core.expr import CmpOp

_NATIVE = NativeSolverBackend()
pytestmark = pytest.mark.skipif(not _NATIVE.available, reason="dv-solve library not found")


@dataclass
class InSet:
    a: rand(domain=(0, 255)) = 0

    @constraint
    def c(self):
        assert self.a in [3, 7, 200]


@dataclass
class IfElse:
    mode: rand(domain=(0, 1)) = 0
    addr: rand(domain=(0, 255)) = 0

    @constraint
    def c(self):
        if self.mode == 1:
            assert self.addr < 10
        else:
            assert self.addr > 200


@dataclass
class Implies:
    mode: rand(domain=(0, 1)) = 0
    addr: rand(domain=(0, 255)) = 0

    @constraint
    def c(self):
        assert implies(self.mode == 1, self.addr % 4 == 0)


def test_membership_holds():
    for seed in range(1, 21):
        obj = InSet()
        _NATIVE.randomize(obj, seed=seed)
        assert obj.a in (3, 7, 200)


@dataclass
class PowerOfVar:
    a: rand(domain=(0, 7)) = 0
    b: rand(domain=(0, 255)) = 0

    @constraint
    def c(self):
        assert self.b == 2 ** self.a


def test_power_with_a_variable_exponent_is_refused_every_time():
    for _ in range(2):                  # a refused class must not be cached
        obj = PowerOfVar()
        with pytest.raises(RandomizationError, match="exponent that is not a constant"):
            _NATIVE.randomize(obj, seed=1)
        assert obj.b == 0               # and no value is written


def test_if_else_and_implication_hold():
    seen = set()
    for seed in range(1, 101):
        o = IfElse()
        _NATIVE.randomize(o, seed=seed)
        assert o.addr < 10 if o.mode == 1 else o.addr > 200
        seen.add(o.mode)
        p = Implies()
        _NATIVE.randomize(p, seed=seed)
        assert p.mode == 0 or p.addr % 4 == 0
    assert seen == {0, 1}


def _system(*domains):
    s = ConstraintSystem()
    vs = [Variable(f"v{i}", IntDomain(d, 8, False)) for i, d in enumerate(domains)]
    for v in vs:
        s.add_variable(v)
    return s, vs


def _solve(system):
    from dv_solve.ctx import SolveCtx, SOLVE_OK
    pb, ids = _build_native_problem(system)
    buf, _ = pb.finalize()
    ctx = SolveCtx(buf)
    vals = []
    for seed in range(1, 31):
        ctx.reset()
        assert ctx.solve(seed=seed) == SOLVE_OK
        vals.append({n: ctx.get_value(i) for n, i in ids.items()})
    return vals


def test_domain_with_gaps_holds():
    s, _ = _system([(0, 3), (10, 12)])
    assert {v["v0"] for v in _solve(s)} <= {0, 1, 2, 3, 10, 11, 12}


def test_unique_under_a_condition_holds():
    s, (a, b, c) = _system(*[[(0, 3)]] * 3)
    when = CompareConstraint(VariableRefConstraint(a), CmpOp.Eq, ConstantConstraint(1))
    s.add_constraint(ImplicationConstraint(when, UniqueConstraint([b, c])))
    vals = _solve(s)
    assert all(v["v0"] != 1 or v["v1"] != v["v2"] for v in vals)
    # the condition does not hold always, and then b == c is allowed
    assert any(v["v0"] != 1 for v in vals)


# ---- the shared frontend: both backends -------------------------------------


@dataclass
class InRange:
    a: rand(domain=(0, 255)) = 0

    @constraint
    def c(self):
        assert self.a in range(5, 9)


@dataclass
class Returns:
    a: rand(domain=(0, 255)) = 0

    @constraint
    def c(self):
        return self.a % 4 == 0


@pytest.fixture(params=["python", "native"])
def backend(request):
    return get_backend(request.param)


@pytest.mark.parametrize("cls, why", [(Returns, "use 'assert expr'")])
def test_frontend_refuses_what_it_cannot_parse(backend, cls, why):
    with pytest.raises(RandomizationError, match=why):
        backend.randomize(cls(), seed=1)


def test_inline_membership_holds():
    for seed in range(1, 11):
        obj = IfElse()
        with randomize_with(obj, seed=seed):
            assert obj.addr in range(5, 9)
        assert 5 <= obj.addr < 9 and obj.addr < 10 and obj.mode == 1


def test_inline_constraint_is_refused():
    obj = IfElse()
    with pytest.raises(RandomizationError, match="(?i)unsupported|not an integer"):
        with randomize_with(obj, seed=1):
            assert obj.addr == "x"
