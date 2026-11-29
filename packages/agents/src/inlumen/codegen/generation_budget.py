"""Request-scoped limits shared by generation and all nested repair calls.

:func:`budgeted` wraps ``generate_node_script_bundle`` and
``generate_pipeline_script_bundles`` in :mod:`inlumen.codegen.generator`, so
a pipeline run and the node generations inside it share one budget;
:func:`inlumen.codegen.llm.generate_json`
reserves one request per model call and adds the reported cost.
"""
import asyncio
import functools
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class GenerationBudget:
    """How many model requests and how much reported cost one run may still use.

    ``reported_cost_usd`` sums only the cost the provider reports, so with a
    provider that reports none the cost limit never applies.
    """

    max_requests: int
    max_reported_cost_usd: float
    requests: int = 0
    reported_cost_usd: float = 0

    def reserve(self):
        """Count one more request; raise ``ValueError`` when the budget is spent.

        The budget is spent when ``max_requests`` requests were made or the
        reported cost reached ``max_reported_cost_usd``. A request that
        starts under the cost limit may still take the total above it.
        """
        if self.requests >= self.max_requests or self.reported_cost_usd >= self.max_reported_cost_usd:
            raise ValueError('Generation budget exhausted. Review the partial result before retrying.')
        self.requests += 1


# The budget of the run in progress; None outside a budgeted call.
CURRENT_BUDGET: ContextVar[GenerationBudget | None] = ContextVar('generation_budget', default=None)


def generation_budget_spent() -> bool:
    """Whether the current run has no model request left to make."""
    budget = CURRENT_BUDGET.get()
    return budget is not None and (
        budget.requests >= budget.max_requests
        or budget.reported_cost_usd >= budget.max_reported_cost_usd
    )


def budgeted(function):
    """Run an async ``function(request, ...)`` under the budget of ``request.options``.

    The outermost call sets a new :class:`GenerationBudget` from
    ``max_llm_requests`` and ``max_reported_cost_usd`` and a time limit of
    ``max_generation_seconds`` (``TimeoutError`` when it passes). A nested
    call, made while a budget is already set, shares that budget and adds no
    time limit of its own.
    """
    @functools.wraps(function)
    async def wrapper(request, *args, **kwargs):
        if CURRENT_BUDGET.get() is not None:
            return await function(request, *args, **kwargs)
        options = request.options
        token = CURRENT_BUDGET.set(GenerationBudget(options.max_llm_requests, options.max_reported_cost_usd))
        try:
            async with asyncio.timeout(options.max_generation_seconds):
                return await function(request, *args, **kwargs)
        finally:
            CURRENT_BUDGET.reset(token)
    return wrapper
