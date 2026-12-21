# Native backend coverage: plan and status

Goal: every constraint feature documented in zuspec-dataclasses
(`docs/constraints.rst`) solves on the native (dv-solve) backend, with the
meaning it has as Python, and nothing is dropped quietly: what is not handled is
refused by name.

Harness: one class per documented feature, solved over 20 seeds on each
backend and checked against the constraint evaluated in Python
(`tests/unit/test_native_features.py` once written; scratch version first).

## Baseline (2026-12-21, be-py 34c1322)

| Feature | native | python |
|---|---|---|
| `x in range(a, b)` | front end fails | front end fails |
| `x in [..]` | refused | ok |
| `x not in [..]` | ok | ok |
| `in` under `if` | refused | fails |
| `addr[1:0]`, `flags[0]` | refused | fails |
| `zdc.dist` | front end fails (dict lost in IR) | same |
| `zdc.unique/ascending/sum(arr)` | front end fails | same |
| `implies(c, x in range(..))` | front end fails | same |
| `a - b < 0` (u8) | ok | wrong UNSAT |
| `a + b == 300` (u8) | ok | ok |
| nested `(a+1)*(b+1) < 70000` | ok | 16/20 wrong UNSAT |
| `x * y == 3e9` (u32) | compile error | UNSAT |
| `zdc.signed`, `zdc.sext` | refused | fails (unary minus) |
| `zdc.cbit` | refused | ok |
| `i16 x < -100` | ok | fails (unary minus) |
| randc | ok | ok |
| `randomize_with` | NotImplementedError | ok |

## Semantics

Constraints are Python expressions, so they mean what Python computes: integers
do not wrap. The native backend evaluates them as signed at 64 bits (wider when
a field needs it), so no sum or product of fields wraps where Python's would
not. Bit slices, `sext`, `signed` and `cbit` keep their stated meanings.

## Items

- [x] A1 zuspec-dataclasses: `ast.Dict` becomes `ExprDict`, not the string
      `'<Dict>'` (data_model_factory.py fallback).
- [x] A2 zuspec-dataclasses: `**` was converted to `+` (`2**64` meant
      `2 + 64`); now `BinOp.Exp`, and an unknown operator is an error.
- [x] B1 front end: `x in range(a, b)` (kept as intervals), `not in` over a
      range.
- [x] B2 front end: `zdc.unique/ascending/descending/sum(array)`.
- [x] B3 front end: `zdc.dist` to `Variable.distribution`, plus membership
      (SystemVerilog's dist limits the variable to the listed values).
- [x] B4 front end: a non-rand field in a constraint reads its value
      (SystemVerilog state variable).
- [x] C1-C6 native: membership, gapped and enum domains, bit slices, `sext`,
      `signed`, `cbit`, distributions (`add_dist`), conditional `unique`.
- [x] C7 native: Python integer semantics (`native_emit.py`): each
      constraint at a signed width from interval bounds (64, 128, ...);
      floor `//` and `%`; no clamped temporaries.
- [x] C8 native: `x * y == 3e9` (u32) solves (at 128 bits).
- [x] C9 `randomize_with` uses the selected backend, and its statements go
      through the class-constraint converter (if/elif/else were wrong: the
      else branch was added unconditionally; caller variables were dropped).
- [x] C10 native randc cycles per object (a `SolveHandle` per object).
- [x] C11 native reads values at their width (u64, wide) and writes arrays
      and nested fields back (`_apply_solution`).
- [x] D tests: `tests/unit/test_native_features.py` (both backends),
      `test_native_refuses.py` updated.
- [x] E zuspec-dataclasses tests: 98 failures before, 5 after (94 fixed);
      the 4 others fail on the committed code too. The new one,
      test_rt_runner_phase5 cross-action constraint (`a1.addr != a2.addr`
      across traversals), was dropped with a warning and is now refused by
      name; the test now expects that. zuspec-be-sv, -be-sw, -ir-core:
      same results as the committed code.

Python backend, still refused (an error, never a wrong value): bit slices,
unary minus, `**`, non-rand fields, a nested if chain under else; it answers
UNSAT for `a - b < 0` on unsigned fields and nested products. Listed in
`PYTHON_GAPS` in the feature test.

dv-solve finding: a problem image (`SolveHandle`, `dvs_handle_new`) refuses
binary operators past `BIN_ASHR` (`BIN_SLT`, `BIN_SDIV`, `BIN_SMOD`, ...),
which `SolveCtx` accepts (`dvs_image.c`). be-py avoids them.

## Status

All items done. Uncommitted in zuspec-be-py and zuspec-dataclasses.
