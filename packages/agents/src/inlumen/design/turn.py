"""One design turn: run the agent, check the result, repair once.

The caller owns everything around the turn: building the team, reconciling the
visible canvas, saving the result, chat history and cancellation. This module
only runs the agent against a graph and judges what it produced.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol

from .context import _assistant_message_from_result, _build_agent_task, is_read_only_pipeline_request
from .guardrails import EditWarnings, _build_graph_sync_guardrail, _guardrail_repair_task

# The public names of this module, see the Stability section of the README.
__all__ = [
    "DesignTurn",
    "run_design_turn",
]


class GraphAccess(Protocol):
    """What a turn needs from the graph: read it, and put a snapshot back.

    Every :class:`~inlumen.design.store.GraphStore` provides both.
    """

    async def get_graph(self) -> dict:
        """The current graph, as a canvas graph."""
        ...

    async def restore_graph(self, graph: dict) -> None:
        """Replace the current graph with ``graph``."""
        ...


@dataclass
class DesignTurn:
    """The outcome of one turn, before the caller saves or rolls it back.

    ``graph`` is the graph after the turn, or None when it could not be read.
    ``sync`` is the guardrail verdict: ``guardrail_passed``, ``status``
    (``"invalid"`` when the graph failed validation), ``graph_changed``,
    ``validation_errors`` and a ``message``. Two keys are set only in some
    turns. ``sync["declined_edit"]`` lists why the edits of the turn were
    undone: each is not valid alone and the turn made no other change; the
    graph is then unchanged. ``sync["fast_edit"]`` names the action when the
    request was a plain delete, clear or connect carried out without the full
    agent. ``repaired`` is True when a repair round ran.
    """

    assistant_message: str
    graph: dict | None
    sync: dict[str, Any]
    repaired: bool = False


def _fast_edit_of(team: Any) -> Any:
    """The team's FastEdit, or None (a team built elsewhere, or no design extra)."""
    try:
        from .fast_edit import FastEdit
    except ImportError:
        return None
    fast = getattr(team, "fast_edit", None)
    return fast if isinstance(fast, FastEdit) else None


async def _read_graph(graph: GraphAccess) -> tuple[dict | None, str | None]:
    """The graph and None, or None and the error text when it cannot be read."""
    try:
        return await graph.get_graph(), None
    except Exception as exc:
        return None, str(exc)


async def run_design_turn(
    *,
    user_message: str,
    team: Any,
    graph: GraphAccess,
    canvas_graph: dict | None,
    agent_graph: dict | None,
    visible_before_graph: dict | None,
    restore_read_only_changes: bool = True,
) -> DesignTurn:
    """Run the agent on ``user_message`` and validate, and if needed repair, the result.

    ``canvas_graph`` is what the user sees, ``agent_graph`` the stored graph the
    agent edits, and ``visible_before_graph`` the snapshot that changes are
    judged against. An informational request must not change the graph: if it
    did, the snapshot is put back (through ``graph.restore_graph`` when
    ``restore_read_only_changes``; otherwise the change is only discarded from
    the result, e.g. in a throwaway preview workspace).
    """
    # A plain delete, clear or connect is carried out with one small model call
    # (see fast_edit). It is judged by the same guardrail as the agent's result;
    # when it does not pass, it is undone and the full agent takes the request.
    fast = _fast_edit_of(team)
    outcome = await fast.try_edit(user_message, visible_before_graph) if fast else None
    if outcome is not None:
        fast_graph, fast_error = await _read_graph(graph)
        sync = _build_graph_sync_guardrail(visible_before_graph, fast_graph, user_message, fast_error)
        if sync["guardrail_passed"] and sync.get("graph_changed"):
            sync["fast_edit"] = outcome.action
            await fast.remember(user_message, outcome)
            return DesignTurn(outcome.message, fast_graph, sync)
        if not await fast.undo():
            raise RuntimeError("A quick edit failed validation and could not be undone.")

    result = await team.run(task=_build_agent_task(user_message, canvas_graph, agent_graph))
    assistant_message = _assistant_message_from_result(result)
    after_graph, after_error = await _read_graph(graph)
    sync = _build_graph_sync_guardrail(visible_before_graph, after_graph, user_message, after_error)

    async def put_back() -> tuple[dict | None, str | None]:
        """Undo the turn's changes: in the store, or only in the result."""
        if not restore_read_only_changes:
            return deepcopy(visible_before_graph), None
        if not isinstance(visible_before_graph, dict):
            raise RuntimeError("No pre-turn graph snapshot is available to undo the change.")
        try:
            await graph.restore_graph(visible_before_graph)
            return deepcopy(visible_before_graph), None
        except Exception as exc:
            return after_graph, str(exc)

    # Informational requests must never turn model paraphrasing or an accidental
    # tool write into a real edit or a Review AI proposal.
    if is_read_only_pipeline_request(user_message) and sync.get("graph_changed"):
        after_graph, after_error = await put_back()
        sync = _build_graph_sync_guardrail(visible_before_graph, after_graph, user_message, after_error)

    # The turn ended invalid and every change in it was an edit that the agent
    # was told is not valid alone (see EditWarnings). A repair round could only
    # put the removed parts back, so the edits are undone here and the agent's
    # explanation is the answer. One unflagged change keeps the repair round.
    warnings = getattr(team, "edit_warnings", None)
    flagged = (
        warnings.flagged_edits_between(visible_before_graph, after_graph)
        if not sync["guardrail_passed"]
        and sync.get("status") == "invalid"
        and not after_error
        and isinstance(warnings, EditWarnings)
        else []
    )
    if flagged:
        issues = list(dict.fromkeys(issue for _, _, edit_issues in flagged for issue in edit_issues))
        after_graph, after_error = await put_back()
        sync = _build_graph_sync_guardrail(visible_before_graph, after_graph, user_message, after_error)
        if not after_error:
            sync["declined_edit"] = issues
            reason = (
                "On its own, this edit is not valid: "
                if len(flagged) == 1
                else f"None of the {len(flagged)} edits is valid on its own: "
            )
            note = "The pipeline was left unchanged. " + reason + "; ".join(issues)
            assistant_message = f"{assistant_message}\n\n{note}" if assistant_message else note
        return DesignTurn(assistant_message, after_graph, sync)

    repaired = False
    if not sync["guardrail_passed"] and sync.get("status") == "invalid" and not after_error:
        repair_result = await team.run(
            task=_guardrail_repair_task(
                user_message,
                canvas_graph,
                after_graph,
                sync.get("validation_errors"),
            )
        )
        repaired = True
        repair_message = _assistant_message_from_result(repair_result)
        if repair_message:
            assistant_message = repair_message
        after_graph, repaired_error = await _read_graph(graph)
        sync = _build_graph_sync_guardrail(
            visible_before_graph,
            after_graph,
            user_message,
            repaired_error,
            repaired=True,
        )

    return DesignTurn(assistant_message, after_graph, sync, repaired)
