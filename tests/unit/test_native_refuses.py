"""The native solver backend refuses what it cannot express.

It used to leave such a constraint out and return values that broke it:
`self.a in [3, 7, 200]` was ignored on the default backend.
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


def test_membership_is_refused_by_name_every_time():
    obj = InSet()
    for _ in range(2):                  # a refused class must not be cached
        with pytest.raises(RandomizationError, match="does not support InConstraint"):
            _NATIVE.randomize(obj, seed=1)
    assert obj.a == 0                   # and no value is written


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


def test_domain_with_gaps_is_refused():
    s, _ = _system([(0, 3), (10, 12)])
    with pytest.raises(UnsupportedConstraintError, match="domain with gaps"):
        _build_native_problem(s)


def test_unique_under_a_condition_is_refused():
    s, (a, b, c) = _system(*[[(0, 3)]] * 3)
    when = CompareConstraint(VariableRefConstraint(a), CmpOp.Eq, ConstantConstraint(1))
    s.add_constraint(ImplicationConstraint(when, UniqueConstraint([b, c])))
    with pytest.raises(UnsupportedConstraintError, match="unique inside"):
        _build_native_problem(s)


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


@pytest.mark.parametrize("cls, why", [(InRange, "unsupported constraint in 'c'"),
                                      (Returns, "use 'assert expr'")])
def test_frontend_refuses_what_it_cannot_parse(backend, cls, why):
    with pytest.raises(RandomizationError, match=why):
        backend.randomize(cls(), seed=1)


def test_inline_constraint_is_refused():
    obj = IfElse()
    with pytest.raises(RandomizationError, match="(?i)unsupported"):
        with randomize_with(obj, seed=1):
            assert obj.addr in range(5, 9)
