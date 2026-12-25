# License: GNU General Public License v3. See license.txt

"""Frappe's list-filter syntax, transcribed so the harness can refuse what it refuses.

The offline harness used to evaluate filter groups of its own invention, so a
filter Frappe throws on could pass green here. This module reproduces the
**structure** Frappe validates before a filter becomes SQL, and the messages it
throws otherwise, from ``frappe/database/query.py``:

* ``apply_filters`` — decides whether a list is a nested structure (a condition
  first, then ``"and"``/``"or"`` and conditions), a single simple clause, a list
  of implicitly ANDed clauses, or a list of names;
* ``apply_list_filters`` — reads a clause by its arity: ``[field, value]``,
  ``[field, operator, value]``, ``[doctype, field, operator, value]``;
* ``_parse_nested_filters`` — refuses a group that does not start with a
  condition (``Invalid start for filter condition``), an unknown operator, or a
  missing condition after an operator;
* ``_condition_to_criterion`` — a single condition, nested or simple, with the
  operator set of ``frappe/database/operator_map.py``.

Two consequences the DPAE queries depend on, and that a permissive double hid:

* a group starts with a **condition**, never with the operator. ``["or", [...]]``
  is not a group: no branch detects it as nested, so it reaches
  ``apply_list_filters`` as the two-element clause ``[field, value]`` and Frappe
  then refuses the fieldname ``"or"``, which no DocType declares;
* the value is compared the way SQL compares it, so ``NULL >= x`` is never true
  and a period filter needs its own ``is not set`` branch to keep those rows.

The transcription answers a small boolean tree instead of a pypika ``Criterion``
— :func:`parse` builds it, :func:`evaluate` applies SQL semantics to one stored
row — and it keeps Frappe's wording for every refusal, so a failing test reads
like the error a bench would raise.
"""

from __future__ import annotations

import datetime
import re

#: Default columns every DocType carries, which a filter may always name.
DEFAULT_FIELDS = frozenset(
	{
		"name",
		"owner",
		"creation",
		"modified",
		"modified_by",
		"docstatus",
		"idx",
		"parent",
		"parentfield",
		"parenttype",
		"_user_tags",
		"_comments",
		"_assign",
		"_liked_by",
	}
)

#: The operators ``OPERATOR_MAP`` accepts. ``"and"`` and ``"or"`` are absent on
#: purpose: they are group operators, and a clause naming one as its operator is
#: not a clause Frappe knows.
OPERATORS = frozenset(
	{
		"=",
		"==",
		"!=",
		"<>",
		"<",
		">",
		"<=",
		"=<",
		">=",
		"=>",
		"in",
		"not in",
		"like",
		"ilike",
		"not like",
		"between",
		"is",
		"is not",
	}
)

#: The two group operators ``_parse_nested_filters`` accepts, lowercased.
GROUP_OPERATORS = frozenset({"and", "or"})


class FrappeFilterError(ValueError):
	"""A filter Frappe would refuse, raised with the message Frappe would throw."""


# --- Trees -------------------------------------------------------------------


def group(operator, children):
	"""An ``and``/``or`` node over the conditions ``children``."""

	return (operator, tuple(children))


def condition(field, operator, value):
	"""One simple condition: a field, an operator and its value."""

	return ("cond", str(field), str(operator).strip().lower(), value)


def is_group(node) -> bool:
	return bool(node) and node[0] in GROUP_OPERATORS


def conditions(node) -> list:
	"""Every simple condition of a tree, in order: what a test inspects."""

	if node is None:
		return []
	if not is_group(node):
		return [node]
	found = []
	for child in node[1]:
		found.extend(conditions(child))
	return found


def render(node) -> str:
	"""A readable form of a tree, for assertion messages."""

	if node is None:
		return "(all rows)"
	if is_group(node):
		return "(" + f" {node[0].upper()} ".join(render(child) for child in node[1]) + ")"
	_, field, operator, value = node
	return f"{field} {operator} {value!r}"


# --- Parsing (transcribed from frappe/database/query.py) ---------------------


def parse(filters, fields=None, doctype_fields=None):
	"""Parse a Frappe filter into a tree, refusing what Frappe refuses.

	``fields`` holds the fieldnames of the queried DocType — the transcription of
	what Frappe derives from the metadata and the field permissions. A clause
	naming a field outside it is refused with the message Frappe throws when the
	field is not filterable. ``doctype_fields`` maps a qualified doctype to its
	own fields, for the ``[doctype, field, operator, value]`` clauses.
	"""

	allowed = frozenset(DEFAULT_FIELDS if fields is None else fields) | DEFAULT_FIELDS
	qualified = dict(doctype_fields or {})

	if filters is None:
		return None
	if isinstance(filters, dict):
		return _mapping(filters, allowed)
	if isinstance(filters, str):
		_check_field("name", allowed)
		return condition("name", "=", filters)
	if not isinstance(filters, (list, tuple)):
		raise FrappeFilterError(f"Unsupported filters type: {type(filters).__name__}")
	if not filters:
		return None

	# 1. A single simple clause, [field, op, value] or [field, op, value] — the
	#    operator has to be one OPERATOR_MAP knows, at index 1.
	if len(filters) in (3, 4) and isinstance(filters[1], str) and filters[1].strip().lower() in OPERATORS:
		return _simple(filters, allowed, qualified)

	# 2. A list of names, folded into a single ``name IN (...)``.
	if all(isinstance(item, (str, int, float)) for item in filters):
		return condition("name", "in", tuple(filters))

	# 3. Nested logic, [cond, op, cond, ...] or [[cond, op, cond]].
	is_nested, target, single_group = False, filters, False
	if len(filters) == 1 and isinstance(filters[0], (list, tuple)):
		inner = filters[0]
		if len(inner) >= 3 and isinstance(inner[1], str) and inner[1].strip().lower() in GROUP_OPERATORS:
			is_nested, target, single_group = True, inner, True
	elif (
		len(filters) >= 2
		and isinstance(filters[0], (list, tuple))
		and any(isinstance(item, str) for item in filters[1::2])
	) or isinstance(filters[0], str):
		is_nested = True

	if is_nested:
		if single_group:
			return _condition_to_criterion(target, allowed, qualified)
		return _parse_nested_filters(target, allowed, qualified)

	# Not a nested structure: a list of implicitly ANDed clauses.
	return group("and", [_parse_clause(item, allowed, qualified) for item in filters])


def parse_group(nested_list, fields=None, doctype_fields=None):
	"""Parse one nested group, as ``_parse_nested_filters`` does on its own.

	A group starts with a **condition**: ``[cond, "and", cond]``. A leading
	``"or"`` is refused here with Frappe's own message, which is what makes the
	shape ``["or", [...]]`` unusable at the top level too.
	"""

	allowed = frozenset(DEFAULT_FIELDS if fields is None else fields) | DEFAULT_FIELDS
	return _parse_nested_filters(nested_list, allowed, dict(doctype_fields or {}))


def _mapping(filters, allowed):
	return group("and", [_mapping_condition(field, value, allowed) for field, value in filters.items()])


def _mapping_condition(field, value, allowed):
	"""One ``{field: value}`` entry, and its ``[operator, value]`` short form."""

	if (
		isinstance(value, (tuple, list))
		and len(value) == 2
		and isinstance(value[0], str)
		and value[0].strip().lower() in OPERATORS
	):
		_check_field(field, allowed)
		return condition(field, value[0], value[1])
	_check_field(field, allowed)
	return condition(field, "=", value)


def _parse_clause(clause, allowed, qualified):
	"""``apply_list_filters``: a clause read by its arity."""

	if isinstance(clause, dict):
		return _mapping(clause, allowed)
	if not isinstance(clause, (list, tuple)):
		raise FrappeFilterError(f"Unknown filter format: {clause!r}")

	if len(clause) in (2, 3, 4):
		return _simple(clause, allowed, qualified)
	if len(clause) == 5:
		return _simple(clause[:4], allowed, qualified)
	raise FrappeFilterError(f"Unknown filter format: {clause!r}")


def _simple(clause, allowed, qualified):
	"""``_condition_to_criterion`` for a simple ``[field, op, value]`` clause."""

	if len(clause) == 4:
		doctype, field, operator, value = clause
		_check_field(field, qualified.get(doctype, allowed), doctype)
		return condition(field, operator, value)
	if len(clause) == 3:
		field, operator, value = clause
		if not isinstance(operator, str) or operator.strip().lower() not in OPERATORS:
			raise FrappeFilterError(f"Invalid simple filter format: {list(clause)!r}")
		_check_field(field, allowed)
		return condition(field, operator, value)
	if len(clause) == 2:
		field, value = clause
		_check_field(field, allowed)
		return condition(field, "=", value)
	raise FrappeFilterError(f"Invalid simple filter format: {list(clause)!r}")


def _parse_nested_filters(nested_list, allowed, qualified):
	"""``_parse_nested_filters``: a condition first, then operator/condition pairs."""

	if not isinstance(nested_list, (list, tuple)):
		raise FrappeFilterError("Nested filters must be provided as a list or tuple.")
	if not nested_list:
		return None
	if not isinstance(nested_list[0], (list, tuple)):
		raise FrappeFilterError(
			f"Invalid start for filter condition: {nested_list[0]!r}. Expected a list or tuple."
		)

	current = _condition_to_criterion(nested_list[0], allowed, qualified)
	index = 1
	while index < len(nested_list):
		operator = nested_list[index]
		if not isinstance(operator, str) or operator.strip().lower() not in GROUP_OPERATORS:
			raise FrappeFilterError(f"Expected 'and' or 'or' operator, found: {operator!r}")
		index += 1
		if index >= len(nested_list):
			raise FrappeFilterError(f"Filter condition missing after operator: {operator!r}")
		next_condition = nested_list[index]
		if not isinstance(next_condition, (list, tuple)):
			raise FrappeFilterError(
				f"Invalid filter condition: {next_condition!r}. Expected a list or tuple."
			)
		next_criterion = _condition_to_criterion(next_condition, allowed, qualified)
		current = group(operator.strip().lower(), [current, next_criterion])
		index += 1
	return current


def _condition_to_criterion(one_condition, allowed, qualified):
	"""``_condition_to_criterion``: a nested sub-expression or a simple clause."""

	if not isinstance(one_condition, (list, tuple)):
		raise FrappeFilterError(f"Invalid condition type in nested filters: {type(one_condition)}")
	if (
		len(one_condition) >= 2
		and isinstance(one_condition[1], str)
		and isinstance(one_condition[0], (list, tuple))
	):
		return _parse_nested_filters(one_condition, allowed, qualified)
	return _simple(one_condition, allowed, qualified)


def _check_field(field, allowed, doctype=None) -> None:
	"""Refuse a fieldname the DocType does not declare.

	Frappe's own refusal for a field that is not filterable — the shape a clause
	naming ``"or"`` as its field reaches, since no metadata declares it.
	"""

	name = str(field)
	if name in allowed:
		return
	if re.fullmatch(r"[A-Za-z0-9_]+", name):
		raise FrappeFilterError(f"You do not have permission to access field: {name}")
	raise FrappeFilterError(
		f"Invalid characters in fieldname: {name}. Only letters, numbers, and underscores are allowed."
	)


# --- Evaluation (SQL semantics) ----------------------------------------------


def evaluate(node, row) -> bool:
	"""Whether ``row`` satisfies ``node``, with SQL's three-valued comparisons."""

	if node is None:
		return True
	if is_group(node):
		if node[0] == "and":
			return all(evaluate(child, row) for child in node[1])
		return any(evaluate(child, row) for child in node[1])
	_, field, operator, value = node
	return _compare(row.get(field), operator, value)


def _compare(actual, operator, value) -> bool:
	if operator in ("is", "is not"):
		wanted = str(value).strip().lower()
		if wanted == "set":
			answer = actual not in (None, "")
		elif wanted == "not set":
			answer = actual in (None, "")
		else:
			raise ValueError("`is` operator only supports `set` and `not set` as value")
		return answer if operator == "is" else not answer

	if operator == "in":
		return actual in (value or [])
	if operator == "not in":
		return actual not in (value or [])
	if operator in ("like", "ilike", "not like"):
		answer = _like(actual, value)
		return answer if operator != "not like" else not answer
	if operator == "between":
		low, high = value
		return actual is not None and _order(actual, low) >= 0 and _order(actual, high) <= 0

	if operator in ("<", "<=", "=<", ">", ">=", "=>"):
		if actual in (None, ""):
			# SQL NULL: a comparison against a missing value is never true.
			return False
		order = _order(actual, value)
		if operator in ("<",):
			return order < 0
		if operator in ("<=", "=<"):
			return order <= 0
		if operator in (">",):
			return order > 0
		return order >= 0

	if operator in ("=", "=="):
		return actual == value
	if operator in ("!=", "<>"):
		return actual != value
	raise ValueError(f"unsupported filter operator: {operator!r}")


def _read_date(value):
	"""Read an ISO date text as a date, so bounds order like a date column."""

	if isinstance(value, (datetime.date, datetime.datetime)):
		return value
	if isinstance(value, str):
		text = value.strip()
		if len(text) >= 10 and text[4] == "-" and text[7] == "-":
			try:
				return datetime.date.fromisoformat(text[:10])
			except ValueError:
				return text
	return value


def _order(left, right) -> int:
	a, b = _read_date(left), _read_date(right)
	if isinstance(a, datetime.date) != isinstance(b, datetime.date):
		# One side is a date, the other is not: compare their ISO text.
		a, b = str(a), str(b)
	if a == b:
		return 0
	return 1 if a > b else -1


def _like(actual, pattern) -> bool:
	"""``LIKE`` with ``%`` and ``_`` wildcards, case-insensitive as in MySQL."""

	if actual in (None, ""):
		return False
	regex = []
	for char in str(pattern):
		if char == "%":
			regex.append(".*")
		elif char == "_":
			regex.append(".")
		else:
			regex.append(re.escape(char))
	return re.fullmatch("".join(regex), str(actual), re.IGNORECASE | re.DOTALL) is not None
