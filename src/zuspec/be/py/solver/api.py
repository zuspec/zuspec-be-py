"""
High-level API for constraint solving and randomization.

This module provides the main user-facing API for randomizing
zuspec-dataclasses objects with constraints.
"""

from typing import Any, Dict, Optional, List, Tuple
import ast
import copy
import inspect
import sys
import textwrap
from zuspec.ir.core.data_type import DataTypeStruct, DataTypeClass
from .core.constraint_system import ConstraintSystem
from .core.variable import Variable
from .frontend.constraint_system_builder import ConstraintSystemBuilder, BuildError

# Shared implementation helpers and public exception/result types
from ._core_solve import (
    RandomizationError,
    RandomizationResult,
    _extract_struct_type,
    _solve_constraint_system,
    _apply_solution,
)

# Back-end registry — used by randomize()
from .backend.registry import get_backend as _get_backend_raw

# Cache the backend lookup: avoid repeated os.environ + backend list scan
# on every randomize() call.  This is safe because the backend does not
# change at runtime in normal use.
_BACKEND_CACHE = None

def get_backend(name=None):
    global _BACKEND_CACHE
    if name is None and _BACKEND_CACHE is not None:
        return _BACKEND_CACHE
    result = _get_backend_raw(name)
    if name is None:
        _BACKEND_CACHE = result
    return result

_cached_backend = None


def randomize(obj: Any, 
              seed: Optional[int] = None,
              timeout_ms: Optional[int] = 1000) -> None:
    """
    Randomize all rand/randc fields in obj according to its constraints.
    
    This is the main entry point for constraint-based randomization.
    
    Args:
        obj: Object with @dataclass decorator and rand/randc fields.
             The object's class should have @constraint methods defining
             the constraints on random fields.
        seed: Optional random seed for reproducibility. If None, uses
              a random seed. Same seed produces same results.
        timeout_ms: Maximum time in milliseconds to spend solving.
                    Default is 1000ms (1 second). None means no timeout.
    
    Side Effects:
        Updates all rand/randc fields in obj with randomized values.
    
    Example:
        >>> from zuspec.dataclasses import dataclass, rand, constraint, randomize
        >>> 
        >>> @dataclass
        >>> class Packet:
        >>>     addr: rand(domain=(0, 255)) = 0
        >>>     data: rand(domain=(0, 255)) = 0
        >>>     
        >>>     @constraint
        >>>     def word_aligned(self):
        >>>         assert self.addr % 4 == 0
        >>> 
        >>> pkt = Packet()
        >>> randomize(pkt, seed=42)
        >>> print(f"Randomized: addr={pkt.addr}, data={pkt.data}")
    
    Raises:
        RandomizationError: If object structure is invalid (no rand fields,
                           malformed constraints, etc.), if no solution exists
                           (UNSAT), or if timeout occurred.
    """
    global _cached_backend
    if _cached_backend is None:
        _cached_backend = get_backend()
    _cached_backend.randomize(obj, seed=seed, timeout_ms=timeout_ms)


def _refuse_inline(stmt: ast.stmt, where: str):
    """An inline constraint that can't be translated is an error, never skipped."""
    raise RandomizationError(
        f"Unsupported statement inside an inline '{where}' constraint: {type(stmt).__name__}")


class _HandleAccessRewriter(ast.NodeTransformer):
    """Rewrite ``self.handle.field`` → ``self.field`` in constraint AST.

    When inline constraints are written inside ``async with self.rd():``, the
    expression ``self.rd.addr > 0`` references the sub-action's field via the
    handle name.  The solver only knows about the sub-action's own fields, so
    we strip the handle level: ``self.rd.addr`` → ``self.addr``.

    For expressions already written as ``rd.addr`` (label form), the
    AstToIrConverter already handles them correctly (ignores the object name
    when the field name is found in the struct), so no rewriting is needed.
    """

    def __init__(self, handle: str) -> None:
        self.handle = handle

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        if (
            isinstance(node.value, ast.Attribute)
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "self"
            and node.value.attr == self.handle
        ):
            # self.handle.field → self.field
            return ast.Attribute(
                value=ast.Name(id="self", ctx=ast.Load()),
                attr=node.attr,
                ctx=node.ctx,
            )
        return node


def randomize_with_ast_constraints(
    obj: Any,
    stmts: List[ast.stmt],
    handle: Optional[str] = None,
    seed: Optional[int] = None,
    timeout_ms: int = 1000,
) -> None:
    """Randomize *obj* with pre-parsed AST constraint statements.

    Used by the activity runtime to apply ``async with self.handle():`` and
    ``with do(Type) as label:`` inline constraints collected by the activity
    parser (which now stores raw ``ast.stmt`` nodes).

    Args:
        obj: Action instance to randomize.
        stmts: Raw AST statements from the constraint body (assert / bare expr).
        handle: Handle or label name to strip from ``self.handle.field``
                references.  If *None* no rewriting is performed.
        seed: Random seed passed to the solver.
        timeout_ms: Solver timeout in milliseconds.
    """
    import copy

    if handle:
        rewriter = _HandleAccessRewriter(handle)
        rewritten: List[ast.stmt] = []
        for s in stmts:
            s2 = rewriter.visit(copy.deepcopy(s))
            ast.fix_missing_locations(s2)
            rewritten.append(s2)
        stmts = rewritten

    ctx = RandomizeWithContext(obj, seed, timeout_ms)
    ctx.inline_constraints = stmts
    try:
        ctx._randomize_with_constraints()
    except RandomizationError:
        raise
    except Exception as exc:
        raise RandomizationError(f"Randomization with constraints failed: {exc}") from exc


def randomize_with(obj: Any,
                   seed: Optional[int] = None,
                   timeout_ms: Optional[int] = 1000):
    """
    Context manager for randomization with inline constraints.
    
    This function returns a context manager that allows you to specify
    additional constraints at the call site using assert statements or
    control flow (if/for).
    
    Similar to SystemVerilog: obj.randomize() with { constraint_expr; }
    
    Args:
        obj: Object to randomize (must have rand/randc fields)
        seed: Optional random seed for reproducibility
        timeout_ms: Timeout in milliseconds
        
    Returns:
        RandomizeWithContext: Context manager for constraint specification
        
    Example:
        >>> from zuspec.dataclasses import dataclass, rand, randomize_with
        >>> 
        >>> @dataclass
        >>> class Packet:
        >>>     addr: rand(domain=(0, 65535)) = 0
        >>>     data: rand(domain=(0, 255)) = 0
        >>> 
        >>> pkt = Packet()
        >>> with randomize_with(pkt, seed=42):
        >>>     assert pkt.addr > 0x1000
        >>>     assert pkt.data < 128
        >>> 
        >>> print(f"addr=0x{pkt.addr:04x}, data={pkt.data}")
        
    Control Flow:
        >>> with randomize_with(pkt):
        >>>     if pkt.mode == 1:
        >>>         assert pkt.addr > 0x8000
        >>>     else:
        >>>         assert pkt.addr < 0x1000
        >>>     
        >>>     for i in range(4):
        >>>         assert pkt.buffer[i] < 64
    
    Raises:
        RandomizationError: If constraints are unsatisfiable or parsing fails
    """
    return RandomizeWithContext(obj, seed, timeout_ms)


class RandomizeWithContext:
    """Context manager for inline constraint specification.
    
    This class implements the context manager protocol to allow users
    to specify additional constraints at the call site using assert
    statements and control flow.
    
    The implementation parses the with block from source code before
    it executes, extracting constraints from:
    - assert statements: `assert pkt.addr > 0x1000`
    - bare expressions: `pkt.data < 128`  (legacy support)
    - if/elif/else: converted to implies() constraints
    - for loops: converted to forall constraints
    """
    
    # Cache parsed AST by (filename, lineno) for performance
    _ast_cache: Dict[Tuple[str, int], List[ast.stmt]] = {}
    
    def __init__(self, obj: Any, seed: Optional[int] = None, 
                 timeout_ms: Optional[int] = 1000):
        """Initialize context manager.
        
        Args:
            obj: Object to randomize
            seed: Optional random seed
            timeout_ms: Solver timeout in milliseconds
        """
        self.obj = obj
        self.seed = seed
        self.timeout_ms = timeout_ms
        self.inline_constraints = []
        self.frame = None
        
    def __enter__(self):
        """Parse constraints from with block before execution.
        
        This method is called before the with block body executes.
        We parse the with block from source to extract constraints.
        """
        # Get the calling frame
        self.frame = sys._getframe(1)
        
        # Parse the with block from source
        try:
            self.inline_constraints = self._parse_with_block()
        except Exception as e:
            raise RandomizationError(
                f"Failed to parse inline constraints: {e}"
            )
        
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        """Execute randomization with inline constraints.
        
        This method is called after the with block body executes.
        We suppress any exceptions that occurred during parsing
        (like AssertionError from assert statements that fail because
        fields aren't assigned yet, or TypeError from accessing arrays).
        """
        # Suppress expected exceptions from accessing uninitialized fields
        # - AssertionError: from assert statements
        # - TypeError: from array subscripting (obj.arr[i] where arr is still 0)
        # - AttributeError: from accessing nested objects
        # - IndexError: from accessing out of bounds
        if exc_type in (AssertionError, TypeError, AttributeError, IndexError):
            pass  # Expected - fields not yet assigned
        elif exc_type is not None:
            return False  # Propagate other exceptions
        
        # Now solve with inline constraints
        try:
            self._randomize_with_constraints()
        except RandomizationError:
            raise
        except Exception as e:
            raise RandomizationError(f"Randomization failed: {e}")
        
        # Suppress expected exceptions
        return exc_type in (AssertionError, TypeError, AttributeError, IndexError)
    
    def _parse_with_block(self) -> List[ast.stmt]:
        """Parse with block from source code.
        
        Returns:
            List of AST statements from the with block body
        """
        filename = self.frame.f_code.co_filename
        lineno = self.frame.f_lineno
        
        # Check cache
        cache_key = (filename, lineno)
        if cache_key in self._ast_cache:
            statements, self._with_call = self._ast_cache[cache_key]
            return statements
        
        # Read source file
        try:
            with open(filename, 'r') as f:
                source = f.read()
        except Exception as e:
            raise RandomizationError(
                f"Cannot read source file {filename}: {e}. "
                f"Inline constraints require access to source code."
            )
        
        # Parse to AST
        try:
            tree = ast.parse(source, filename=filename)
        except SyntaxError as e:
            raise RandomizationError(f"Failed to parse {filename}: {e}")
        
        # Find the with statement at lineno
        with_stmt = self._find_with_statement(tree, lineno)
        if with_stmt is None:
            raise RandomizationError(
                f"Cannot find 'with' statement at {filename}:{lineno}"
            )
        
        # Extract body statements
        self._with_call = with_stmt.items[0].context_expr if with_stmt.items else None
        statements = with_stmt.body
        
        # Cache for future calls
        self._ast_cache[cache_key] = (statements, self._with_call)
        
        return statements
    
    def _find_with_statement(self, tree: ast.AST, lineno: int) -> Optional[ast.With]:
        """Find the With statement at the given line number.
        
        Args:
            tree: AST tree to search
            lineno: Line number to find
            
        Returns:
            ast.With statement or None
        """
        for node in ast.walk(tree):
            if isinstance(node, ast.With) and node.lineno == lineno:
                return node
        return None
    
    def _randomize_with_constraints(self):
        """Execute randomization with inline constraints."""
        # Get the IR struct type
        struct_type = _extract_struct_type(self.obj)
        
        # Build constraint system from class constraints (non-rand fields
        # as their values now)
        builder = self._builder = ConstraintSystemBuilder()
        constraint_system = builder.build_from_struct(struct_type, obj=self.obj)

        # Add inline constraints to the system
        self._add_inline_constraints(constraint_system, struct_type)

        # The selected backend solves it when it can take a built system
        # (the native one); otherwise the Python solver.
        backend = get_backend()
        if hasattr(backend, "solve_system"):
            backend.solve_system(self.obj, constraint_system, self.seed)
            return
        result = _solve_constraint_system(constraint_system, self.seed, self.timeout_ms)
        
        if result.success:
            # Apply solution
            _apply_solution(self.obj, result.assignment, constraint_system)
        else:
            raise RandomizationError(
                f"No solution found with inline constraints: {result.error}"
            )
    
    def _add_inline_constraints(self, constraint_system: ConstraintSystem,
                                struct_type: DataTypeStruct):
        """Add the with block's statements to *constraint_system*.

        They go through the same converter and parser as the class's own
        constraint methods (zuspec.dataclasses' AST conversion, then the
        builder's IR parser), so an inline constraint means exactly what it
        would in a ``@constraint`` method: if/elif/else, for, ``in``, slices,
        dist, unique and the rest. References to the object (``pkt.addr``)
        become ``self.addr``; names bound in the caller's frame become their
        values. What cannot be translated is an error, never skipped.
        """
        from zuspec.dataclasses.data_model_factory import DataModelFactory, ConversionScope
        from zuspec.ir.core.context import Context

        builder = self._builder
        field_names = [f.name for f in struct_type.fields]
        stmts = [_InlineRewriter(self.obj, self._obj_name(), self.frame, set(field_names))
                 .visit(copy.deepcopy(s)) for s in self.inline_constraints]
        for s in stmts:
            ast.fix_missing_locations(s)
        factory = DataModelFactory()
        factory._context = Context()
        scope = ConversionScope(component=type(self.obj),
                                field_indices={n: i for i, n in enumerate(field_names)})
        try:
            body = factory._convert_ast_body(stmts, scope)
        except Exception as e:
            raise RandomizationError(f"unsupported inline constraint: {e}") from e
        parser = builder.expr_parser
        for stmt in body:
            try:
                constraint_system.constraints.extend(parser.parse_statement(stmt))
            except Exception as e:
                raise RandomizationError(f"unsupported inline constraint: {e}") from e

    def _obj_name(self) -> Optional[str]:
        """The name the with statement passes the object as
        (``randomize_with(pkt)``), if it is a plain name."""
        call = getattr(self, "_with_call", None)
        if call is not None and call.args and isinstance(call.args[0], ast.Name):
            return call.args[0].id
        return None


_KEEP_NAMES = {"self", "zdc", "range", "len", "sum", "implies", "unique", "ascending",
               "descending", "dist", "True", "False"}


def _to_ast_value(v):
    """An ast node for a caller's value, or None when it is not a constant
    a constraint can use."""
    if isinstance(v, bool) or isinstance(v, int):
        return ast.Constant(value=int(v))
    if isinstance(v, range):
        return ast.Call(func=ast.Name(id="range", ctx=ast.Load()),
                        args=[ast.Constant(value=v.start), ast.Constant(value=v.stop),
                              ast.Constant(value=v.step)], keywords=[])
    if isinstance(v, (list, tuple, set, frozenset)) and all(
            isinstance(x, int) and not isinstance(x, bool) for x in v):
        return ast.List(elts=[ast.Constant(value=x) for x in sorted(v) if True], ctx=ast.Load()) \
            if isinstance(v, (set, frozenset)) else \
            ast.List(elts=[ast.Constant(value=x) for x in v], ctx=ast.Load())
    try:
        import enum
        if isinstance(v, enum.Enum) and isinstance(v.value, int):
            return ast.Constant(value=int(v.value))
    except Exception:
        pass
    return None


class _InlineRewriter(ast.NodeTransformer):
    """Prepares a with block's statements for the class-constraint converter:
    the object's name becomes ``self``, a ``name.field`` whose name is not a
    caller variable (an activity label) becomes ``self.field``, and caller
    variables holding integers become constants."""

    def __init__(self, obj, obj_name, frame, fields):
        self.obj, self.obj_name, self.fields = obj, obj_name, fields
        self.frame = frame
        self.loops: set = set()

    def _lookup(self, name):
        if self.frame is None:
            return False, None
        for d in (self.frame.f_locals, self.frame.f_globals):
            if name in d:
                return True, d[name]
        return False, None

    def visit_For(self, node):
        if isinstance(node.target, ast.Name):
            self.loops.add(node.target.id)
        return self.generic_visit(node)

    def visit_Attribute(self, node):
        if isinstance(node.value, ast.Name) and node.value.id not in ("self", "zdc"):
            n = node.value.id
            if n == self.obj_name:
                return ast.copy_location(
                    ast.Attribute(value=ast.Name(id="self", ctx=ast.Load()), attr=node.attr,
                                  ctx=node.ctx), node)
            found, v = self._lookup(n)
            if found and v is self.obj:
                return ast.copy_location(
                    ast.Attribute(value=ast.Name(id="self", ctx=ast.Load()), attr=node.attr,
                                  ctx=node.ctx), node)
            if found and n not in self.loops:
                c = _to_ast_value(getattr(v, node.attr, None))
                if c is None:
                    raise RandomizationError(
                        f"inline constraint: '{n}.{node.attr}' is not an integer value")
                return ast.copy_location(c, node)
            if node.attr in self.fields:
                return ast.copy_location(
                    ast.Attribute(value=ast.Name(id="self", ctx=ast.Load()), attr=node.attr,
                                  ctx=node.ctx), node)
        return self.generic_visit(node)

    def visit_Name(self, node):
        if node.id in _KEEP_NAMES or node.id in self.loops or node.id == self.obj_name:
            return node
        found, v = self._lookup(node.id)
        if not found:
            return node
        c = _to_ast_value(v)
        if c is None:
            return node
        return ast.copy_location(c, node)


__all__ = [
    'randomize',
    'randomize_with',
    'RandomizationError',
    'RandomizationResult',
]
