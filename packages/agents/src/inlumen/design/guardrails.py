"""Validation and repair policy for pipeline-agent graph mutations."""

import re
from bisect import bisect_right
from collections import Counter, defaultdict, deque

from .context import (
    _build_agent_task,
    _graph_counts,
    _graph_signature,
)
from inlumen.contracts.pipeline_graph_validation import (
    validate_pipeline_graph,
    validation_issue_messages,
)


def _node_data(node: object) -> dict:
    if not isinstance(node, dict):
        return {}
    data = node.get("data")
    return data if isinstance(data, dict) else node


_ADDITION_KEYWORDS = ("adding", "add", "inserting", "insert", "followed by")
_ADDITION_START = re.compile(r"\b(?=add|insert|followed by)")
_ORDER_WORD = re.compile(r"(?= (?:after|before) [^,;.!?])")
_CLAUSE_BREAK = re.compile(r"[,;.!?]")


def _ordered_addition_clauses(text: str) -> list[tuple[str, str]]:
    r"""Return the (keyword, phrase) pairs of "add X after/before Y" clauses.

    ``text`` must have single spaces between words and no space at either
    end. The result is the same as that of
    ``re.findall(r"\b(add(?:ing)?|insert(?:ing)?|followed by)\s+([^,;.!?]+?)"
    r"\s+(?:after|before)\s+[^,;.!?]+", text)``, but the time is linear
    (up to a logarithm): that regular expression took quadratic time on text
    that repeats a keyword (CodeQL py/polynomial-redos).

    A match cannot cross , ; . ! ? and its last part runs to the end of the
    clause, so each clause holds at most one match: the one at the first
    keyword that is followed by a space, a phrase, and " after " or
    " before " with at least one more character in the clause. The phrase
    ends at the first such " after "/" before " (the shortest phrase).
    """
    clauses: list[tuple[str, str]] = []
    start = 0
    ends = [match.start() for match in _CLAUSE_BREAK.finditer(text)] + [len(text)]
    for end in ends:
        triggers = [match.start() for match in _ORDER_WORD.finditer(text, start, end)]
        if triggers:
            for match in _ADDITION_START.finditer(text, start, end):
                found = None
                for keyword in _ADDITION_KEYWORDS:
                    phrase_start = match.start() + len(keyword) + 1
                    if (
                        text.startswith(keyword, match.start(), end)
                        and phrase_start <= end
                        and text[phrase_start - 1] == " "
                    ):
                        index = bisect_right(triggers, phrase_start)
                        if index < len(triggers):
                            found = (keyword, text[phrase_start:triggers[index]])
                            break
                if found:
                    clauses.append(found)
                    break
        start = end + 1
    return clauses


def _incomplete_ordered_addition_errors(
    before_graph: dict | None, after_graph: dict | None, user_message: str,
) -> list[str]:
    """Catch partial compound insertions without prescribing domain-specific nodes.

    Only explicit additive commands with two or more named before/after clauses
    establish this lower bound. Paraphrased labels are allowed when the requested
    number of components was added; existing named components make repeats safe.
    """
    text = " ".join(str(user_message or "").lower().split())
    if not re.match(r"^(?:please\s+)?(?:extend|add|insert|update|modify|include|expand)\b", text):
        return []
    if re.search(r"\b(?:remove|delete|replace|rebuild|reset|clear)\b|\b(?:don't|do not|without)\b", text):
        return []
    clauses = _ordered_addition_clauses(text)
    if len(clauses) < 2 or clauses[0][0] == "followed by":
        return []
    phrases = [phrase.strip() for _, phrase in clauses]
    ignored = {"a", "an", "the", "data", "task", "step", "stage", "component"}

    def terms(value):
        return [word for word in re.findall(r"[a-z]+", value.lower()) if word not in ignored]

    if any(not terms(phrase) or len(terms(phrase)) > 6 for phrase in phrases):
        return []

    def labels(graph):
        nodes = (graph or {}).get("nodes")
        return [str(_node_data(node).get("label") or "") for node in (nodes if isinstance(nodes, list) else [])]

    def present(phrase, candidates):
        words = terms(phrase)
        acronym = "".join(word[0] for word in words)
        for label in candidates:
            actual = terms(label)
            # Exact operation words or their conventional acronym (e.g. a label
            # can abbreviate a three-word capability). Never inspect descriptions
            # which may mention a later step without actually implementing it.
            if (len(acronym) >= 3 and acronym in actual) or all(word in actual for word in words):
                return True
        return False

    before_labels, after_labels = labels(before_graph), labels(after_graph)
    required = sum(not present(phrase, before_labels) for phrase in phrases)
    added = len(after_labels) - len(before_labels)
    if added >= required:
        return []
    return [
        f"The compound insertion is incomplete: requested addition {phrase!r} is missing. "
        "Keep the existing valid components and insert every remaining requested step in order."
        for phrase in phrases if not present(phrase, after_labels)
    ]


def _requested_branch_contract(user_message: str) -> dict[str, bool]:
    """Extract only explicit, high-confidence branch requirements from prose."""
    text = " ".join(str(user_message or "").lower().split())
    change_action = bool(re.search(
        r"\b(?:create|build|add|split|route|connect|make|send|write|save|"
        r"use|want|need|keep)\b|\bfan[ -]?out\b",
        text,
    ))
    consultative = bool(re.match(
        r"^(?:do|does|did|should|is|are|was|were|what|which|why|how)\b",
        text,
    ))
    topology_change_requested = change_action and not consultative
    clean_and_outlier = (
        ("clean-data branch" in text or "clean data branch" in text)
        and "outlier branch" in text
    )
    explicit_condition_branches = (
        ("when_true" in text and "when_false" in text)
        or clean_and_outlier
    )
    two_branches = (
        topology_change_requested
        and (
            "two branches" in text
            or "two branch" in text
            or explicit_condition_branches
        )
    )
    explicit_condition_branches = (
        topology_change_requested and explicit_condition_branches
    )
    separate_outputs = (
        "separate csv" in text
        or "separate output" in text
        or (clean_and_outlier and ("save" in text or "write" in text))
    )
    return {
        "two_branches": two_branches,
        "two_condition_branches": explicit_condition_branches,
        "distinct_destinations": two_branches and separate_outputs,
    }


def _requested_topology_errors(graph: dict | None, user_message: str) -> list[str]:
    """Verify explicit branch requirements against the persisted graph."""
    contract = _requested_branch_contract(user_message)
    if not any(contract.values()) or not isinstance(graph, dict):
        return []

    raw_nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    raw_edges = graph.get("edges") if isinstance(graph.get("edges"), list) else []
    nodes: dict[str, dict] = {}
    for node in raw_nodes:
        data = _node_data(node)
        node_id = str(
            (node.get("id") if isinstance(node, dict) else "")
            or data.get("id")
            or ""
        ).strip()
        if node_id:
            nodes[node_id] = data

    outgoing: dict[str, list[dict]] = defaultdict(list)
    incoming: dict[str, list[dict]] = defaultdict(list)
    for edge in raw_edges:
        if not isinstance(edge, dict):
            continue
        source = str(edge.get("source") or "").strip()
        target = str(edge.get("target") or "").strip()
        if source not in nodes or target not in nodes:
            continue
        normalized = {
            "source": source,
            "target": target,
            "source_port": str(
                edge.get("sourceHandle") or edge.get("source_port") or ""
            ).strip(),
        }
        outgoing[source].append(normalized)
        incoming[target].append(normalized)

    conditions = [
        node_id
        for node_id, data in nodes.items()
        if str(data.get("type") or "").lower() == "flow"
        and str(data.get("template_label") or data.get("template") or "").lower()
        == "condition"
    ]
    candidates = []
    for condition_id in conditions:
        true_edges = [
            edge for edge in outgoing[condition_id]
            if edge["source_port"] == "when_true"
        ]
        false_edges = [
            edge for edge in outgoing[condition_id]
            if edge["source_port"] == "when_false"
        ]
        if true_edges and false_edges:
            candidates.append((condition_id, true_edges, false_edges))

    errors: list[str] = []
    if contract["two_condition_branches"] and not candidates:
        errors.append(
            "The request explicitly requires both Condition branches, but no "
            "Condition has connected when_true and when_false outputs."
        )
        return errors

    generic_branches = [
        (source_id, branch_edges)
        for source_id, branch_edges in outgoing.items()
        if len({edge["target"] for edge in branch_edges}) >= 2
    ]
    # Independent Sources are parallel branches too (e.g. two input files
    # cleaned separately and joined later); they need no fan-out node.
    root_branch_edges = [
        edge
        for node_id, data in nodes.items()
        if str(data.get("type") or "").lower() == "source"
        for edge in outgoing[node_id][:1]
    ]
    if len(root_branch_edges) >= 2:
        generic_branches.append(("", root_branch_edges))
    if (
        contract["two_branches"]
        and not contract["two_condition_branches"]
        and not generic_branches
    ):
        errors.append(
            "The request explicitly requires two downstream branches, but no "
            "component has two connected branch targets."
        )
        return errors

    def reachable_destinations(start: str) -> set[str]:
        found: set[str] = set()
        visited: set[str] = set()
        queue = deque([start])
        while queue:
            node_id = queue.popleft()
            if node_id in visited:
                continue
            visited.add(node_id)
            if str(nodes[node_id].get("type") or "").lower() == "destination":
                found.add(node_id)
            queue.extend(edge["target"] for edge in outgoing[node_id])
        return found

    condition_topology_satisfied = False
    bypass_labels: set[str] = set()
    for condition_id, true_edges, false_edges in candidates:
        true_destinations = set().union(*(
            reachable_destinations(edge["target"]) for edge in true_edges
        ))
        false_destinations = set().union(*(
            reachable_destinations(edge["target"]) for edge in false_edges
        ))
        if (
            not contract["distinct_destinations"]
            or (
                true_destinations
                and false_destinations
                and true_destinations.isdisjoint(false_destinations)
            )
        ):
            condition_topology_satisfied = True

        ancestors: set[str] = set()
        queue = deque(edge["source"] for edge in incoming[condition_id])
        while queue:
            node_id = queue.popleft()
            if node_id in ancestors:
                continue
            ancestors.add(node_id)
            queue.extend(edge["source"] for edge in incoming[node_id])
        for branch_edge in [*true_edges, *false_edges]:
            target_id = branch_edge["target"]
            if any(
                edge["source"] != condition_id and edge["source"] in ancestors
                for edge in incoming[target_id]
            ):
                bypass_labels.add(
                    str(nodes[target_id].get("label") or target_id).strip()
                )

    generic_topology_satisfied = False
    if not contract["two_condition_branches"]:
        for _source_id, branch_edges in generic_branches:
            destinations_by_branch = [
                reachable_destinations(edge["target"])
                for edge in branch_edges
            ]
            if any(
                left
                and right
                and left.isdisjoint(right)
                for index, left in enumerate(destinations_by_branch)
                for right in destinations_by_branch[index + 1:]
            ):
                generic_topology_satisfied = True
                break

    topology_satisfied = (
        condition_topology_satisfied
        if contract["two_condition_branches"]
        else generic_topology_satisfied
    )
    if contract["distinct_destinations"] and not topology_satisfied:
        errors.append(
            "The requested branches do not reach two distinct terminal Destinations."
        )
    for label in sorted(bypass_labels):
        errors.append(
            f"Branch target {label!r} also has an upstream bypass connection."
        )
    return errors


class EditWarnings:
    """The edits of a turn that, each taken alone, left the pipeline invalid.

    The editing tools fill it in; the turn reads it. An edit is flagged when it
    adds a validation error to the graph it started from, and the agent is told
    so in the tool result. When the turn ends invalid and every change in it
    was such an edit, the agent was told each time why the edit is not valid
    and still stopped. These edits are then undone without a repair round. A
    turn that also made a change that was not flagged keeps its repair round.

    ``before``, ``after`` and ``issues`` describe the latest flagged edit.
    """

    def __init__(self) -> None:
        self._edits: list[tuple[dict, dict, list[str]]] = []

    @property
    def before(self) -> dict | None:
        """The graph before the latest flagged edit, or None."""
        return self._edits[-1][0] if self._edits else None

    @property
    def after(self) -> dict | None:
        """The graph after the latest flagged edit, or None."""
        return self._edits[-1][1] if self._edits else None

    @property
    def issues(self) -> list[str]:
        """The validation messages of the latest flagged edit (a copy)."""
        return list(self._edits[-1][2]) if self._edits else []

    def note(self, before: dict, after: dict, issues: list[str]) -> None:
        """Record an edit that took the graph from ``before`` to ``after`` and added ``issues``."""
        self._edits.append((before, after, list(issues)))

    def flagged_edits_between(
        self, turn_start: dict | None, turn_end: dict | None,
    ) -> list[tuple[dict, dict, list[str]]]:
        """The flagged edits that alone lead from the turn's start to its end.

        They are the last edits noted, each one starting from the graph that
        the one before it left, the first one from ``turn_start`` and the last
        one ending at ``turn_end``. The list is empty when there is no such
        run: an unflagged change lies between two of them, before the first or
        after the last. Flagged edits made before the graph was last equal to
        ``turn_start`` are not part of the run; the agent took them back.

        Graphs are compared by signature, so a change that the signature does
        not record (a step position) is not seen.
        """
        if not self._edits or not isinstance(turn_start, dict) or not isinstance(turn_end, dict):
            return []
        start = _graph_signature(turn_start)
        index = len(self._edits) - 1
        if _graph_signature(self._edits[index][1]) != _graph_signature(turn_end):
            return []
        while True:
            reached = _graph_signature(self._edits[index][0])
            if reached == start:
                return self._edits[index:]
            if index == 0 or _graph_signature(self._edits[index - 1][1]) != reached:
                return []
            index -= 1

    def is_the_only_change(self, turn_start: dict | None, turn_end: dict | None) -> bool:
        """True when the turn went from its start to its end by one flagged edit."""
        return len(self.flagged_edits_between(turn_start, turn_end)) == 1


def _new_graph_validation_errors(
    before_graph: dict | None,
    after_graph: dict | None,
) -> dict:
    """Return only blocking validation issues introduced by this edit.

    Existing designs may contain runtime configuration issues that are outside
    the design agent's scope. They should not prevent an otherwise valid
    structural edit, while any new validation error must still block it.
    """
    before_report = (
        validate_pipeline_graph(before_graph)
        if isinstance(before_graph, dict) and _graph_counts(before_graph)[0] > 0
        else {"issues": []}
    )
    after_report = validate_pipeline_graph(after_graph)

    def issue_key(issue: dict) -> tuple[str, str, str, str, str]:
        return tuple(
            str(issue.get(key) or "")
            for key in ("category", "code", "node_id", "edge_id", "message")
        )

    existing = Counter(
        issue_key(issue)
        for issue in before_report.get("issues", [])
        if isinstance(issue, dict) and issue.get("severity") == "error"
    )
    introduced = []
    for issue in after_report.get("issues", []):
        if not isinstance(issue, dict) or issue.get("severity") != "error":
            continue
        key = issue_key(issue)
        if existing[key]:
            existing[key] -= 1
        else:
            introduced.append(issue)

    return {"valid": not introduced, "issues": introduced}


def _build_graph_sync_guardrail(
    before_graph: dict | None,
    after_graph: dict | None,
    user_message: str,
    fetch_error: str | None = None,
    repaired: bool = False,
) -> dict:
    """Judge the graph a turn left behind, compared with the graph it started from.

    Returns the ``sync`` dict of :class:`~inlumen.design.turn.DesignTurn`. Its
    ``status`` is one of:

    - ``"degraded"``: ``fetch_error`` is set (the graph could not be read
      back), so nothing was verified;
    - ``"invalid"``: the graph changed and has a validation error it did not
      have before, or the request names a branch layout or a list of
      additions that the graph does not have;
    - ``"synced"``: the graph changed and passed;
    - ``"unchanged"``: the graph did not change and passed.

    ``guardrail_passed`` and ``graph_safe_to_apply`` are True only for the last
    two. Errors that the starting graph already had do not count.
    """
    before_nodes, before_edges = _graph_counts(before_graph)
    after_nodes, after_edges = _graph_counts(after_graph)
    graph_changed = _graph_signature(before_graph) != _graph_signature(after_graph)
    updated_at = after_graph.get("updated_at") if isinstance(after_graph, dict) else None
    validation = (
        _new_graph_validation_errors(before_graph, after_graph)
        if graph_changed and after_nodes > 0 and not fetch_error
        else {"valid": True, "issues": []}
    )
    validation_errors = validation_issue_messages(validation)
    topology_errors = (
        _requested_topology_errors(after_graph, user_message)
        if not fetch_error
        else []
    )
    if not fetch_error and isinstance(before_graph, dict) and isinstance(after_graph, dict):
        topology_errors.extend(_incomplete_ordered_addition_errors(before_graph, after_graph, user_message))
    validation_errors.extend(topology_errors)

    if fetch_error:
        return {
            "status": "degraded",
            "guardrail_passed": False,
            "graph_safe_to_apply": False,
            "graph_changed": graph_changed,
            "node_count": after_nodes,
            "edge_count": after_edges,
            "updated_at": updated_at,
            "message": f"Agent replied, but graph sync verification failed: {fetch_error}",
            "repaired": repaired,
            "validation_errors": validation_errors,
        }

    if (graph_changed and not validation["valid"]) or topology_errors:
        return {
            "status": "invalid",
            "guardrail_passed": False,
            "graph_safe_to_apply": False,
            "graph_changed": graph_changed,
            "node_count": after_nodes,
            "edge_count": after_edges,
            "updated_at": updated_at,
            "message": (
                (
                    "The agent changed the graph, but the persisted result failed "
                    "pipeline validation: "
                    if graph_changed
                    else "The agent did not complete the requested pipeline topology: "
                )
                + "; ".join(validation_errors)
            ),
            "repaired": repaired,
            "validation_errors": validation_errors,
        }

    if graph_changed:
        return {
            "status": "synced",
            "guardrail_passed": True,
            "graph_safe_to_apply": True,
            "graph_changed": True,
            "node_count": after_nodes,
            "edge_count": after_edges,
            "updated_at": updated_at,
            "message": (
                f"Canvas graph synced: {before_nodes}->{after_nodes} nodes, "
                f"{before_edges}->{after_edges} edges."
            ),
            "repaired": repaired,
            "validation_errors": [],
        }

    return {
        "status": "unchanged",
        "guardrail_passed": True,
        "graph_safe_to_apply": True,
        "graph_changed": False,
        "node_count": after_nodes,
        "edge_count": after_edges,
        "updated_at": updated_at,
        "message": f"Canvas graph checked: {after_nodes} nodes and {after_edges} edges.",
        "repaired": repaired,
        "validation_errors": [],
    }


def _guardrail_repair_task(
    user_message: str,
    canvas_graph: dict | None,
    backend_graph: dict | None,
    validation_errors: list[str] | None = None,
) -> str:
    error_context = "\n".join(f"- {error}" for error in validation_errors or [])
    return (
        "Guardrail repair: the previous turn did not persist a complete valid pipeline "
        "for the user's request. Correct the persisted graph now. Use one mutating tool "
        "at a time. If the attempted new design is structurally wrong, delete its steps "
        "and rebuild them in actual dependency order. A destination must remain terminal, "
        "and rest-api tasks require a real endpoint. Verify the final graph with overview."
        " For an incomplete compound insertion, preserve the valid existing graph and "
        "insert only the missing requested components in their specified order."
        " If an existing configured Subpipeline reports a missing required input, keep its "
        "saved reference and repair the parent wiring: insert or connect an upstream Source "
        "to that public input, then connect its output to downstream processing and a terminal "
        "Destination. Do not recreate or repeatedly reconfigure the reusable pipeline."
        " Connection port ids never include a component type or label prefix. Use exact "
        "local ids such as data, input, output, value, when_true, when_false, items, or "
        "item. Call overview to inspect custom or Subpipeline port ids. Never use forms "
        "such as source.data, task.input, task.output, or destination.data."
        + (f"\n\nVALIDATION ERRORS:\n{error_context}" if error_context else "")
        + "\n\n"
        + _build_agent_task(user_message, canvas_graph, backend_graph)
    )
