"""Safe, composable Screening DSL parser, AST evaluator, and deterministic ranker.

Supports:
- Boolean composition: AND, OR, NOT, parentheses `(...)`
- Comparisons: ==, !=, <, <=, >, >=
- Set membership: IN (...), NOT IN (...)
- Substring matching: CONTAINS
- Null checks: IS NULL, IS NOT NULL
- Empty DSL ("") matches all eligible instruments.

Zero `eval()` usage; every field name is checked against an explicit allowlist.
Null-safe comparison semantics: comparing a None field with <, <=, >, >=, ==, IN,
CONTAINS evaluates to False (never raises TypeError); != with None evaluates to False
(use IS NULL / IS NOT NULL explicitly for null filtering).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from uk_equity_scanner.domain.models import ScreenedInstrument

ALLOWED_FIELDS = frozenset(
    {
        "isin",
        "mic",
        "ticker",
        "name",
        "exchange_currency",
        "sector",
        "segment",
        "price_native",
        "price_gbp",
        "bid_gbp",
        "ask_gbp",
        "spread_bps",
        "latest_volume",
        "latest_value_traded_gbp",
        "adv_20d",
        "adv_value_gbp_20d",
        "rel_volume",
        "volatility_20d",
        "momentum_5d",
        "momentum_20d",
        "momentum_60d",
        "sma_20_gbp",
        "price_vs_sma20",
        "shares_outstanding",
        "market_cap_gbp",
        "pe_ratio",
        "pb_ratio",
        "ev_ebitda",
        "dividend_yield_pct",
        "debt_to_equity",
        "roe_pct",
        "is_quote_fresh",
        "quote_age_seconds",
        "fundamental_status",
        "excluded_future_filings_count",
    }
)


class DSLSyntaxError(ValueError):
    """Raised when a screening DSL query is syntactically invalid or references unknown fields."""


# --- Composable Filter AST Nodes ---


class FilterNode:
    """Base composable filter node."""

    def evaluate(self, fields: Dict[str, Any]) -> bool:
        raise NotImplementedError

    def __and__(self, other: "FilterNode") -> "AndFilter":
        return AndFilter((self, other))

    def __or__(self, other: "FilterNode") -> "OrFilter":
        return OrFilter((self, other))

    def __invert__(self) -> "NotFilter":
        return NotFilter(self)


@dataclass(frozen=True)
class MatchAllFilter(FilterNode):
    def evaluate(self, fields: Dict[str, Any]) -> bool:
        return True


@dataclass(frozen=True)
class AndFilter(FilterNode):
    children: Tuple[FilterNode, ...]

    def evaluate(self, fields: Dict[str, Any]) -> bool:
        return all(child.evaluate(fields) for child in self.children)


@dataclass(frozen=True)
class OrFilter(FilterNode):
    children: Tuple[FilterNode, ...]

    def evaluate(self, fields: Dict[str, Any]) -> bool:
        return any(child.evaluate(fields) for child in self.children)


@dataclass(frozen=True)
class NotFilter(FilterNode):
    child: FilterNode

    def evaluate(self, fields: Dict[str, Any]) -> bool:
        return not self.child.evaluate(fields)


@dataclass(frozen=True)
class FieldPredicate(FilterNode):
    field: str
    op: str
    value: Any = None

    def __post_init__(self) -> None:
        if self.field not in ALLOWED_FIELDS:
            raise DSLSyntaxError(
                f"Unknown screening field {self.field!r}. Allowed fields: {sorted(ALLOWED_FIELDS)}"
            )
        valid_ops = {
            "==",
            "!=",
            "<",
            "<=",
            ">",
            ">=",
            "IN",
            "NOT IN",
            "CONTAINS",
            "IS NULL",
            "IS NOT NULL",
        }
        if self.op not in valid_ops:
            raise DSLSyntaxError(f"Unsupported operator {self.op!r}")

    def evaluate(self, fields: Dict[str, Any]) -> bool:
        actual = fields.get(self.field)
        op = self.op
        if op == "IS NULL":
            return actual is None
        if op == "IS NOT NULL":
            return actual is not None
        if actual is None:
            return False

        target = self.value
        if op == "==":
            if isinstance(actual, str) and isinstance(target, str):
                return actual.lower() == target.lower()
            return bool(actual == target)
        if op == "!=":
            if isinstance(actual, str) and isinstance(target, str):
                return actual.lower() != target.lower()
            return bool(actual != target)
        if op in ("<", "<=", ">", ">="):
            if isinstance(actual, bool) or not isinstance(actual, (int, float)):
                return False
            if isinstance(target, bool) or not isinstance(target, (int, float)):
                return False
            if op == "<":
                return actual < target
            if op == "<=":
                return actual <= target
            if op == ">":
                return actual > target
            return actual >= target
        if op == "IN":
            if isinstance(actual, str):
                return actual.lower() in {str(v).lower() for v in target}
            return actual in target
        if op == "NOT IN":
            if isinstance(actual, str):
                return actual.lower() not in {str(v).lower() for v in target}
            return actual not in target
        if op == "CONTAINS":
            return str(target).lower() in str(actual).lower()
        return False


# --- Tokenizer & Recursive Descent Parser ---

_TOKEN_SPEC = [
    ("SKIP", r"[ \t\r\n]+"),
    ("LPAREN", r"\("),
    ("RPAREN", r"\)"),
    ("COMMA", r","),
    ("OP", r"==|!=|<=|>=|<|>"),
    ("STRING", r"'[^']*'|\"[^\"]*\""),
    ("NUMBER", r"-?\d+(?:\.\d+)?"),
    ("IDENT", r"[A-Za-z_][A-Za-z0-9_]*"),
    ("MISMATCH", r"."),
]
_TOKEN_RE = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in _TOKEN_SPEC))

_KEYWORDS = {"AND", "OR", "NOT", "IN", "IS", "NULL", "CONTAINS", "TRUE", "FALSE"}


@dataclass(frozen=True)
class _Token:
    kind: str
    text: str
    pos: int


def _tokenize(dsl: str) -> List[_Token]:
    tokens: List[_Token] = []
    for match in _TOKEN_RE.finditer(dsl):
        kind = match.lastgroup
        text = match.group()
        pos = match.start()
        if kind == "SKIP":
            continue
        if kind == "MISMATCH":
            raise DSLSyntaxError(f"Unexpected character {text!r} at position {pos}")
        if kind == "IDENT" and text.upper() in _KEYWORDS:
            tokens.append(_Token(text.upper(), text, pos))
        else:
            tokens.append(_Token(kind or "", text, pos))
    return tokens


class _Parser:
    def __init__(self, tokens: List[_Token]) -> None:
        self._tokens = tokens
        self._idx = 0

    def _peek(self, offset: int = 0) -> Optional[_Token]:
        pos = self._idx + offset
        return self._tokens[pos] if pos < len(self._tokens) else None

    def _consume(self, expected_kind: Optional[str] = None) -> _Token:
        tok = self._peek()
        if tok is None:
            raise DSLSyntaxError(
                f"Unexpected end of DSL expression (expected {expected_kind or 'token'})"
            )
        if expected_kind is not None and tok.kind != expected_kind:
            raise DSLSyntaxError(
                f"Expected {expected_kind} at position {tok.pos}, got {tok.kind} ({tok.text!r})"
            )
        self._idx += 1
        return tok

    def parse(self) -> FilterNode:
        if not self._tokens:
            return MatchAllFilter()
        node = self._parse_or()
        if self._peek() is not None:
            tok = self._peek()
            raise DSLSyntaxError(f"Unexpected trailing token {tok.text!r} at position {tok.pos}")
        return node

    def _parse_or(self) -> FilterNode:
        nodes = [self._parse_and()]
        while self._peek() is not None and self._peek().kind == "OR":
            self._consume("OR")
            nodes.append(self._parse_and())
        return nodes[0] if len(nodes) == 1 else OrFilter(tuple(nodes))

    def _parse_and(self) -> FilterNode:
        nodes = [self._parse_not()]
        while self._peek() is not None and self._peek().kind == "AND":
            self._consume("AND")
            nodes.append(self._parse_not())
        return nodes[0] if len(nodes) == 1 else AndFilter(tuple(nodes))

    def _parse_not(self) -> FilterNode:
        if self._peek() is not None and self._peek().kind == "NOT":
            self._consume("NOT")
            return NotFilter(self._parse_not())
        return self._parse_primary()

    def _parse_primary(self) -> FilterNode:
        tok = self._peek()
        if tok is None:
            raise DSLSyntaxError("Unexpected end of expression")
        if tok.kind == "LPAREN":
            self._consume("LPAREN")
            expr = self._parse_or()
            self._consume("RPAREN")
            return expr
        return self._parse_predicate()

    def _parse_predicate(self) -> FieldPredicate:
        field_tok = self._consume("IDENT")
        field_name = field_tok.text
        if field_name not in ALLOWED_FIELDS:
            raise DSLSyntaxError(
                f"Unknown field {field_name!r} at position {field_tok.pos}"
            )

        nxt = self._peek()
        if nxt is None:
            raise DSLSyntaxError(f"Missing operator after field {field_name!r}")

        if nxt.kind == "IS":
            self._consume("IS")
            if self._peek() is not None and self._peek().kind == "NOT":
                self._consume("NOT")
                self._consume("NULL")
                return FieldPredicate(field_name, "IS NOT NULL")
            self._consume("NULL")
            return FieldPredicate(field_name, "IS NULL")

        if nxt.kind == "NOT":
            self._consume("NOT")
            self._consume("IN")
            values = self._parse_value_list()
            return FieldPredicate(field_name, "NOT IN", values)

        if nxt.kind == "IN":
            self._consume("IN")
            values = self._parse_value_list()
            return FieldPredicate(field_name, "IN", values)

        if nxt.kind == "CONTAINS":
            self._consume("CONTAINS")
            val = self._parse_literal()
            if not isinstance(val, str):
                raise DSLSyntaxError("CONTAINS requires a string literal")
            return FieldPredicate(field_name, "CONTAINS", val)

        if nxt.kind == "OP":
            op_tok = self._consume("OP")
            val = self._parse_literal()
            return FieldPredicate(field_name, op_tok.text, val)

        raise DSLSyntaxError(
            f"Unexpected token {nxt.text!r} after field {field_name!r} at position {nxt.pos}"
        )

    def _parse_value_list(self) -> Tuple[Any, ...]:
        self._consume("LPAREN")
        values: List[Any] = [self._parse_literal()]
        while self._peek() is not None and self._peek().kind == "COMMA":
            self._consume("COMMA")
            values.append(self._parse_literal())
        self._consume("RPAREN")
        return tuple(values)

    def _parse_literal(self) -> Any:
        tok = self._peek()
        if tok is None:
            raise DSLSyntaxError("Expected literal value")
        if tok.kind == "NUMBER":
            self._consume("NUMBER")
            return float(tok.text) if "." in tok.text else int(tok.text)
        if tok.kind == "STRING":
            self._consume("STRING")
            return tok.text[1:-1]
        if tok.kind == "TRUE":
            self._consume("TRUE")
            return True
        if tok.kind == "FALSE":
            self._consume("FALSE")
            return False
        raise DSLSyntaxError(
            f"Expected literal value at position {tok.pos}, got {tok.kind} ({tok.text!r})"
        )


def parse_dsl(dsl: str) -> FilterNode:
    """Parse a screening DSL string into an executable FilterNode AST."""
    if dsl is None or not str(dsl).strip():
        return MatchAllFilter()
    tokens = _tokenize(str(dsl))
    return _Parser(tokens).parse()


def build_filter_from_spec(spec: Dict[str, Any]) -> FilterNode:
    """Build a composable FilterNode from a structured JSON filter specification."""
    if not spec:
        return MatchAllFilter()
    if "and" in spec:
        return AndFilter(tuple(build_filter_from_spec(s) for s in spec["and"]))
    if "or" in spec:
        return OrFilter(tuple(build_filter_from_spec(s) for s in spec["or"]))
    if "not" in spec:
        return NotFilter(build_filter_from_spec(spec["not"]))
    if "field" in spec and "op" in spec:
        val = spec.get("value")
        if isinstance(val, list):
            val = tuple(val)
        return FieldPredicate(str(spec["field"]), str(spec["op"]).upper(), val)
    raise DSLSyntaxError(f"Invalid structured filter spec: {spec!r}")


def filter_and_rank(
    instruments: Sequence[ScreenedInstrument],
    *,
    filter_node: Optional[FilterNode] = None,
    dsl: str = "",
    sort_by: str = "adv_value_gbp_20d",
    sort_dir: str = "desc",
    limit: Optional[int] = None,
    offset: int = 0,
) -> Tuple[List[ScreenedInstrument], int]:
    """Filter instruments and apply deterministic null-last ranking with tie-breaking.

    Returns:
        (paged_results, total_matched_count)
    """
    if sort_by not in ALLOWED_FIELDS:
        raise DSLSyntaxError(f"Unsupported sort_by field {sort_by!r}")
    direction = sort_dir.strip().lower()
    if direction not in ("asc", "desc"):
        raise DSLSyntaxError(f"sort_dir must be 'asc' or 'desc', got {sort_dir!r}")
    if offset < 0:
        raise ValueError("offset must be >= 0")
    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0")

    node = filter_node if filter_node is not None else parse_dsl(dsl)
    matched = [item for item in instruments if node.evaluate(item.field_map())]

    # Partition non-null vs null sort values so nulls always sort last deterministically
    non_null: List[ScreenedInstrument] = []
    nulls: List[ScreenedInstrument] = []
    for item in matched:
        val = item.field_map().get(sort_by)
        if val is None:
            nulls.append(item)
        else:
            non_null.append(item)

    if direction == "desc":
        # Sort by primary descending, then ticker ascending, then isin ascending
        non_null.sort(key=lambda item: (item.instrument.ticker, item.instrument.isin))
        non_null.sort(key=lambda item: item.field_map()[sort_by], reverse=True)
    else:
        non_null.sort(
            key=lambda item: (
                item.field_map()[sort_by],
                item.instrument.ticker,
                item.instrument.isin,
            )
        )

    nulls.sort(key=lambda item: (item.instrument.ticker, item.instrument.isin))
    ranked = non_null + nulls
    total_matched = len(ranked)

    if limit is None:
        return ranked[offset:], total_matched
    return ranked[offset : offset + limit], total_matched
