"""One class per constraint feature documented in zuspec-dataclasses
(docs/constraints.rst), each with its constraint written as Python
(test_native_features.py)."""

from typing import List
import zuspec.dataclasses as zdc
from zuspec.dataclasses import constraint, dataclass, rand, implies

C = {}
def case(chk):
    def d(cls): C[cls.__name__] = (cls, chk); return cls
    return d

@case(lambda o: o.x in range(5, 9))
@dataclass
class InRange:
    x: rand(domain=(0, 255)) = 0
    @constraint
    def c(self): assert self.x in range(5, 9)

@case(lambda o: o.t in [0, 1, 2, 5, 7])
@dataclass
class InList:
    t: rand(domain=(0, 15)) = 0
    @constraint
    def c(self): assert self.t in [0, 1, 2, 5, 7]

@case(lambda o: o.t not in [0, 1, 2])
@dataclass
class NotIn:
    t: rand(domain=(0, 3)) = 0
    @constraint
    def c(self): assert self.t not in [0, 1, 2]

@case(lambda o: o.mode != 1 or o.a in [3, 9])
@dataclass
class InUnderIf:
    mode: rand(domain=(0, 1)) = 0
    a: rand(domain=(0, 15)) = 0
    @constraint
    def c(self):
        if self.mode == 1:
            assert self.a in [3, 9]

@case(lambda o: o.addr & 3 == 0 and o.flags & 1 == 1)
@dataclass
class Slices:
    addr: rand(domain=(0, 255)) = 0
    flags: rand(domain=(0, 15)) = 0
    @constraint
    def c(self):
        assert self.addr[1:0] == 0
        assert self.flags[0] == 1

@case(lambda o: o.t in (0, 1, 2, 3))
@dataclass
class Dist:
    t: rand(domain=(0, 3)) = 0
    @constraint
    def c(self): zdc.dist(self.t, {0: 40, 1: 30, 2: 20, 3: 10})

@case(lambda o: len(set(o.v)) == 4)
@dataclass
class Unique:
    v: List[zdc.u8] = zdc.rand(size=4)
    @constraint
    def c(self):
        for i in range(4): assert self.v[i] < 6
        assert zdc.unique(self.v)

@case(lambda o: all(o.v[i] < o.v[i+1] for i in range(3)))
@dataclass
class Ascending:
    v: List[zdc.u8] = zdc.rand(size=4)
    @constraint
    def c(self): assert zdc.ascending(self.v)

@case(lambda o: sum(o.v) == 20)
@dataclass
class Sum:
    v: List[zdc.u8] = zdc.rand(size=4)
    @constraint
    def c(self): assert zdc.sum(self.v) == 20

@case(lambda o: o.t != 1 or 16 <= o.addr < 128)
@dataclass
class Implies:
    t: rand(domain=(0, 3)) = 0
    addr: rand(domain=(0, 255)) = 0
    @constraint
    def c(self): assert implies(self.t == 1, self.addr in range(16, 128))

@case(lambda o: o.a - o.b < 0)
@dataclass
class SubNeg:
    a: rand(domain=(0, 255)) = 0
    b: rand(domain=(0, 255)) = 0
    @constraint
    def c(self): assert self.a - self.b < 0

@case(lambda o: o.a + o.b == 300)
@dataclass
class AddWide:
    a: rand(domain=(0, 255)) = 0
    b: rand(domain=(0, 255)) = 0
    @constraint
    def c(self): assert self.a + self.b == 300

@case(lambda o: o.a * o.b > 60000 and (o.a + 1) * (o.b + 1) < 70000)
@dataclass
class Nested:
    a: rand(domain=(0, 255)) = 0
    b: rand(domain=(0, 255)) = 0
    @constraint
    def c(self):
        assert self.a * self.b > 60000
        assert (self.a + 1) * (self.b + 1) < 70000

@case(lambda o: o.x * o.y == 3_000_000_000)
@dataclass
class Big:
    x: zdc.u32 = zdc.rand()
    y: zdc.u32 = zdc.rand()
    @constraint
    def c(self):
        assert self.x > 40000
        assert self.y > 40000
        assert self.x * self.y == 3_000_000_000

@case(lambda o: (o.x - 2**32 if o.x >= 2**31 else o.x) < -5)
@dataclass
class SignedView:
    x: zdc.u32 = zdc.rand()
    @constraint
    def c(self): assert zdc.signed(self.x) < -5

@case(lambda o: (o.x - 256 if o.x & 128 else o.x) == -3)
@dataclass
class Sext:
    x: zdc.u8 = zdc.rand()
    @constraint
    def c(self): assert zdc.sext(self.x, 8) == -3

@case(lambda o: (1 if o.a > o.b else 0) + (1 if o.b > 5 else 0) == 2)
@dataclass
class Cbit:
    a: rand(domain=(0, 15)) = 0
    b: rand(domain=(0, 15)) = 0
    @constraint
    def c(self): assert zdc.cbit(self.a > self.b) + zdc.cbit(self.b > 5) == 2

@case(lambda o: o.x < -100)
@dataclass
class SignedField:
    x: zdc.i16 = zdc.rand()
    @constraint
    def c(self): assert self.x < -100

@case(lambda o: o.a != o.b)
@dataclass
class Randc:
    a: zdc.u8 = zdc.randc(domain=(0, 3))
    b: zdc.u8 = zdc.rand(domain=(0, 3))
    @constraint
    def c(self): assert self.a != self.b


@case(lambda o: o.a < o.limit and o.limit == 10)
@dataclass
class StateField:
    limit: zdc.u8 = 10
    a: rand(domain=(0, 255)) = 0
    @constraint
    def c(self): assert self.a < self.limit

@case(lambda o: o.x >= 2**63 + 5)
@dataclass
class U64:
    x: zdc.u64 = zdc.rand()
    @constraint
    def c(self): assert self.x >= 2**63 + 5

@case(lambda o: o.a + o.b == 2**64 + 7)
@dataclass
class U64Sum:
    a: zdc.u64 = zdc.rand()
    b: zdc.u64 = zdc.rand()
    @constraint
    def c(self): assert self.a + self.b == 2**64 + 7

@case(lambda o: o.q == o.a // o.b and o.r == o.a % o.b and o.a < 0 and o.b > 0)
@dataclass
class FloorDiv:
    a: zdc.i8 = zdc.rand()
    b: zdc.i8 = zdc.rand()
    q: zdc.i8 = zdc.rand()
    r: zdc.i8 = zdc.rand()
    @constraint
    def c(self):
        assert self.a < 0
        assert self.b > 0
        assert self.q == self.a // self.b
        assert self.r == self.a % self.b
