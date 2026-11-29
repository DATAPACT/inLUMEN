"""Flask routes for the chat history of the pipeline editor.

Reads and clears the caller's active conversation and records the user's
decision on a preview proposal. Data comes from chat.conversations; clearing
also deletes the agent state in chat.chat_state. Responses are sent with
``Cache-Control: private, no-store``.
"""
import logging

from flask import Blueprint, jsonify, request
from sqlalchemy.exc import SQLAlchemyError

from auth.auth_middleware import require_auth
from chat.chat_state import clear_state_from_disk
from flask_setup import mask_credentials
from chat.conversations import ConversationError, chat_scope, conversation_store
from graph.graph_client import record_applied_preview_tool_calls

LOGGER = logging.getLogger(__name__)


def create_chat_blueprint():
    """Create the ``chat_history`` blueprint with its error handlers."""
    blueprint = Blueprint("chat_history", __name__)

    @blueprint.errorhandler(ConversationError)
    def conflict(error):
        """Return a ConversationError as JSON with its own status and code."""
        return jsonify({"error": str(error), "code": error.code}), error.status

    @blueprint.errorhandler(SQLAlchemyError)
    def unavailable(_error):
        """Return 503 when the conversation database fails."""
        return jsonify({"error": "Conversation history is temporarily unavailable."}), 503

    @blueprint.after_request
    def private(response):
        """Forbid shared caches from keeping chat responses."""
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @blueprint.route("/api/chat/conversation", methods=["GET", "DELETE", "OPTIONS"])
    @require_auth
    def active_conversation():
        """Read a page of the caller's active conversation, or clear it (DELETE).

        Requires auth; scoped to the caller's workspace and user. GET takes
        ``after`` (revision), ``before`` (sequence) and ``limit`` (1 to 100)
        and returns 400 for invalid values. DELETE also deletes the agent
        state of the cleared conversation.
        """
        if request.method == "OPTIONS":
            return "", 200
        store, scope = conversation_store(), chat_scope()
        if request.method == "DELETE":
            payload = request.get_json(silent=True) or {}
            cid = store.reset(scope, payload.get("conversation_id"))
            if cid:
                clear_state_from_disk(cid)
            return jsonify({"ok": True, "conversation_id": cid}), 200
        try:
            after = int(request.args.get("after", 0))
            before = int(request.args["before"]) if "before" in request.args else None
            limit = int(request.args.get("limit", 100))
            if not 0 <= after <= 2**53 or before is not None and not 1 <= before <= 2**53 or not 1 <= limit <= 100:
                raise ValueError
        except (ValueError, TypeError):
            return jsonify({"error": "Invalid history cursor or page size."}), 400
        return jsonify(store.read(scope, after=after, before=before, limit=limit,
                                  conversation_id=request.args.get("conversation_id"))), 200

    @blueprint.route("/api/chat/messages/<message_id>", methods=["PATCH", "OPTIONS"])
    @require_auth
    def update_message(message_id):
        """Mark a message's preview proposal ``applied`` or ``discarded``.

        Requires auth. The first time a proposal is applied, its tool calls
        are written to the pipeline history through the graph API; a failure
        there is only logged.
        """
        if request.method == "OPTIONS":
            return "", 200
        payload = request.get_json(silent=True) or {}
        applied_calls = conversation_store().update_proposal(
            chat_scope(), message_id, payload.get("proposal_status"))
        if applied_calls:
            try:
                record_applied_preview_tool_calls(applied_calls, request.headers.get("Authorization"))
            except Exception as exc:
                # The proposal is applied either way; only its history entries are missing.
                LOGGER.warning("[chat_routes] Could not record the applied preview's tool calls: %s", mask_credentials(str(exc)))
        return jsonify({"ok": True}), 200

    return blueprint
