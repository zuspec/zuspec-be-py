"""The native solver backend enforces what the class says, or hands over."""
import pytest

pytest.importorskip("dv_solve")

from zuspec.dataclasses import constraint, dataclass, rand
import zuspec.be.py.solver.backend.native_backend as nb
from zuspec.be.py.solver.backend.python_backend import PythonSolverBackend


@dataclass
class IfOnly:
    mode: rand(domain=(0, 1)) = 0
    addr: rand(domain=(0, 255)) = 0

    @constraint
    def c(self):
        if self.mode == 1:
            assert self.addr < 10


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


@pytest.fixture
def native(monkeypatch):
    """The native backend; falling back to the Python one is a failure."""
    from dv_solve.lib import _load_lib
    if _load_lib() is None:
        pytest.skip("native solver library not available")

    def no_fallback(*_a, **_k):
        raise AssertionError("fell back to the Python solver")
    monkeypatch.setattr(PythonSolverBackend, "randomize", no_fallback)
    return nb.NativeSolverBackend()


@pytest.mark.parametrize("cls,els", [(IfOnly, False), (IfElse, True)])
def test_implication(native, cls, els):
    obj, modes = cls(), set()
    # Solutions are drawn uniformly, and mode == 1 has 10 of IfOnly's 266.
    for seed in range(1, 301):
        native.randomize(obj, seed, 1000)
        modes.add(obj.mode)
        if obj.mode:
            assert obj.addr < 10
        elif els:
            assert obj.addr > 200
    assert modes == {0, 1}
