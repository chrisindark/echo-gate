import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.completion_headers import (
    apply_prompt_optimization_header,
    completion_headers,
    parse_timeout_budget,
)
from app.core.constants import EchoGateHeaders
from app.core.database import get_db
from app.core.dependencies import get_llm_router_service
from app.core.error_classification import classify_provider_error
from app.core.guards import (
    api_key_auth_optional_guard,
    enforce_anonymous_provider_access,
    llm_quota_guard,
    require_org_scope,
    resolve_caller_user,
)
from app.core.responses import BaseAPIResponse
from app.core.rls import ANONYMOUS_TENANT
from app.core.routing_diagnostics import get_routing_diagnostics
from app.modules.chat.chat_schema import (
    SSE_DONE_EVENT,
    ChatCompletionRequest,
    ChatMessage,
    apply_request_directives,
    format_sse_event,
)
from app.modules.conversation.conversation_schema import (
    ChatCompletionRequestWithConversation,
    ConversationCreate,
    ConversationDeleteResponse,
    ConversationResponse,
    ConversationUpdate,
    ConversationWithMessagesResponse,
    MessageResponse,
    MessageUpdate,
)
from app.modules.conversation.conversation_service import ConversationService
from app.modules.llm.llm_router_service import LlmRouterService
from app.modules.pii_scrubber.pii_scrubber_service import PiiScrubberService
from app.modules.tenant_policy.tenant_policy_service import TenantPolicyService

logger = logging.getLogger(__name__)

api_v1_router = APIRouter(prefix="/api/v1/conversations", tags=["Conversations"])


def _persist_conversation_turn(
    conversation_id: str,
    user_id: str,
    tenant_id: str,
    user_content: str,
    assistant_content: str,
    fallback_db: Session | None = None,
    replace_from_message_id: str | None = None,
) -> None:
    """Atomically record the user turn and assistant reply after a stream completes."""
    record_kwargs: dict[str, object] = {
        "user_content": user_content,
        "assistant_content": assistant_content,
        "tenant_id": tenant_id,
        "user_id": user_id,
    }
    if replace_from_message_id is not None:
        record_kwargs["replace_from_message_id"] = replace_from_message_id

    # Try using task_db_session first (production background session)
    try:
        from app.core.database import task_db_session

        with task_db_session() as tdb:
            svc = ConversationService(tdb)
            conv = svc.get_conversation(
                conversation_id, user_id=user_id, tenant_id=tenant_id
            )
            if conv:
                svc.record_turn(conversation=conv, **record_kwargs)
                return
    except Exception:
        pass

    # Fallback to current request's db session (e.g. SQLite test harness)
    if fallback_db is not None:
        try:
            svc = ConversationService(fallback_db)
            conv = svc.get_conversation(
                conversation_id, user_id=user_id, tenant_id=tenant_id
            )
            if conv:
                svc.record_turn(conversation=conv, **record_kwargs)
        except Exception as err:
            logger.error("Failed to persist streaming conversation turn: %s", err)


@api_v1_router.post(
    "",
    response_model=BaseAPIResponse[ConversationResponse],
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:write")),
    ],
)
def create_conversation(
    http_request: Request, request: ConversationCreate, db: Session = Depends(get_db)
):
    user_id = resolve_caller_user(http_request)
    tenant_id = getattr(http_request.state, "tenant_id", None) or ANONYMOUS_TENANT
    svc = ConversationService(db)
    result = svc.create_conversation(user_id=user_id, data=request, tenant_id=tenant_id)
    return BaseAPIResponse.success_response(result)


@api_v1_router.get(
    "",
    response_model=BaseAPIResponse[list[ConversationResponse]],
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:read")),
    ],
)
def get_conversations(
    http_request: Request,
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
):
    user_id = resolve_caller_user(http_request)
    tenant_id = getattr(http_request.state, "tenant_id", None) or ANONYMOUS_TENANT
    svc = ConversationService(db)
    result = svc.get_user_conversations(
        user_id=user_id, tenant_id=tenant_id, skip=skip, limit=limit
    )
    return BaseAPIResponse.success_response(result)


@api_v1_router.get(
    "/{conversation_id}",
    response_model=BaseAPIResponse[ConversationWithMessagesResponse],
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:read")),
    ],
)
def get_conversation(
    http_request: Request, conversation_id: str, db: Session = Depends(get_db)
):
    user_id = resolve_caller_user(http_request)
    tenant_id = getattr(http_request.state, "tenant_id", None) or ANONYMOUS_TENANT
    svc = ConversationService(db)
    conv = svc.get_conversation(conversation_id, user_id=user_id, tenant_id=tenant_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return BaseAPIResponse.success_response(conv)


@api_v1_router.patch(
    "/{conversation_id}",
    response_model=BaseAPIResponse[ConversationResponse],
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:write")),
    ],
)
def update_conversation(
    http_request: Request,
    conversation_id: str,
    request: ConversationUpdate,
    db: Session = Depends(get_db),
):
    user_id = resolve_caller_user(http_request)
    tenant_id = getattr(http_request.state, "tenant_id", None) or ANONYMOUS_TENANT
    svc = ConversationService(db)
    conv = svc.update_conversation(
        conversation_id=conversation_id,
        user_id=user_id,
        title=request.title,
        tenant_id=tenant_id,
    )
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return BaseAPIResponse.success_response(conv)


@api_v1_router.delete(
    "/{conversation_id}",
    response_model=BaseAPIResponse[ConversationDeleteResponse],
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:write")),
    ],
)
def delete_conversation(
    http_request: Request, conversation_id: str, db: Session = Depends(get_db)
):
    user_id = resolve_caller_user(http_request)
    tenant_id = getattr(http_request.state, "tenant_id", None) or ANONYMOUS_TENANT
    svc = ConversationService(db)
    deleted = svc.delete_conversation(
        conversation_id=conversation_id, user_id=user_id, tenant_id=tenant_id
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return BaseAPIResponse.success_response(
        ConversationDeleteResponse(id=conversation_id, deleted=True)
    )


@api_v1_router.patch(
    "/{conversation_id}/messages/{message_id}",
    response_model=BaseAPIResponse[MessageResponse],
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:write")),
    ],
)
def update_assistant_message(
    http_request: Request,
    conversation_id: str,
    message_id: str,
    request: MessageUpdate,
    db: Session = Depends(get_db),
):
    user_id = resolve_caller_user(http_request)
    tenant_id = getattr(http_request.state, "tenant_id", None) or ANONYMOUS_TENANT
    svc = ConversationService(db)
    try:
        msg = svc.update_assistant_message(
            conversation_id=conversation_id,
            message_id=message_id,
            user_id=user_id,
            content=request.content,
            tenant_id=tenant_id,
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
    return BaseAPIResponse.success_response(msg)


def _load_conversation_context(
    db: Session,
    conversation_id: str,
    user_id: str,
    tenant_id: str,
    *,
    replace_from_message_id: str | None = None,
    release_transaction: bool = False,
):
    """Fetch conversation ownership and prior messages in one worker-thread call.

    ``rollback()`` ends the read-only transaction immediately so the pooled
    connection is not pinned ``IDLE IN TRANSACTION`` across the upstream LLM
    call, streaming or not. ``record_turn`` starts a fresh transaction later.
    """
    svc = ConversationService(db)
    conv = svc.get_conversation(conversation_id, user_id=user_id, tenant_id=tenant_id)
    if not conv:
        if release_transaction and hasattr(db, "rollback"):
            db.rollback()
        return None, [], 404, "Conversation not found"

    if replace_from_message_id:
        target = svc.get_message(conversation_id, replace_from_message_id)
        if not target:
            if release_transaction and hasattr(db, "rollback"):
                db.rollback()
            return conv, [], 404, "Message not found"
        if target.role != "user":
            if release_transaction and hasattr(db, "rollback"):
                db.rollback()
            return conv, [], 400, "Only user messages can be edited and replayed"
        db_messages = svc.get_messages_before(conversation_id, target)
    else:
        db_messages = svc.get_conversation_messages(conversation_id)

    history_messages = [
        ChatMessage(role=m.role, content=m.content) for m in db_messages
    ]
    if release_transaction and hasattr(db, "rollback"):
        db.rollback()
    return conv, history_messages, None, None


@api_v1_router.post(
    "/{conversation_id}/chat",
    dependencies=[
        Depends(api_key_auth_optional_guard),
        Depends(require_org_scope("gateway:write")),
        Depends(llm_quota_guard),
    ],
)
async def chat_in_conversation(
    http_request: Request,
    http_response: Response,
    conversation_id: str,
    request: ChatCompletionRequestWithConversation,
    db: Session = Depends(get_db),
    llmService: LlmRouterService = Depends(get_llm_router_service),
):
    user_id = resolve_caller_user(http_request)
    tenant_id = getattr(http_request.state, "tenant_id", None) or ANONYMOUS_TENANT

    conv, history_messages, err_status, err_detail = await asyncio.to_thread(
        _load_conversation_context,
        db,
        conversation_id,
        user_id,
        tenant_id,
        replace_from_message_id=request.replace_from_message_id,
        release_transaction=True,
    )
    if err_status is not None or not conv:
        raise HTTPException(
            status_code=err_status or 404,
            detail=err_detail or "Conversation not found",
        )

    # Append the new user turn for completion
    history_messages.append(ChatMessage(role="user", content=request.message))

    # Build ChatCompletionRequest with identity and thread scope
    chat_req = ChatCompletionRequest(
        service_name=request.service_name,
        model=request.model,
        messages=history_messages,
        temperature=request.temperature,
        max_tokens=request.max_tokens,
        stream=request.stream,
        thinking=request.thinking,
        thinking_budget=request.thinking_budget,
        response_format=request.response_format,
        prompt_optimization=request.prompt_optimization,
        disable_log=request.disable_log,
        redact_pii=request.redact_pii,
        guardrails=request.guardrails,
        user=user_id,
        conversation_id=conversation_id,
    )
    chat_req.tenant_id = tenant_id
    chat_req.user_id = getattr(http_request.state, "user_id", None)
    chat_req.session_id = http_request.headers.get(EchoGateHeaders.SESSION_ID)
    apply_request_directives(chat_req, http_request.headers)
    policy_svc = getattr(llmService, "tenant_policy_service", None)
    if isinstance(policy_svc, TenantPolicyService):
        await asyncio.to_thread(policy_svc.resolve_and_apply_once, chat_req)
    enforce_anonymous_provider_access(http_request, chat_req)

    apply_prompt_optimization_header(chat_req, http_request)

    api_key = getattr(http_request.state, "api_key", None)
    persisted_user_message = request.message
    if PiiScrubberService.should_scrub(chat_req):
        scrubber = getattr(llmService, "pii_scrubber", None) or PiiScrubberService()
        persisted_user_message, _ = await asyncio.to_thread(
            scrubber.scrub_text, request.message
        )

    timeout_budget_ms = parse_timeout_budget(http_request)

    if request.stream:
        if timeout_budget_ms is not None:
            stream_iter = llmService.generate_stream(
                chat_req, api_key=api_key, timeout_budget_ms=timeout_budget_ms
            ).__aiter__()
        else:
            stream_iter = llmService.generate_stream(
                chat_req, api_key=api_key
            ).__aiter__()

        first_chunk = None
        try:
            first_chunk = await stream_iter.__anext__()
        except StopAsyncIteration:
            pass

        async def sse_event_generator():
            accumulated_content: list[str] = []
            try:
                if first_chunk is not None:
                    if first_chunk.choices:
                        delta = getattr(first_chunk.choices[0], "delta", None)
                        if delta and delta.content:
                            accumulated_content.append(delta.content)
                    yield format_sse_event(first_chunk)

                async for chunk in stream_iter:
                    if chunk.choices:
                        delta = getattr(chunk.choices[0], "delta", None)
                        if delta and delta.content:
                            accumulated_content.append(delta.content)
                    yield format_sse_event(chunk)

                full_reply = "".join(accumulated_content)
                if getattr(chat_req, "disable_log", False):
                    logger.info(
                        "Zero-retention mode active for conversation %s; skipping turn persistence.",
                        conversation_id,
                    )
                elif full_reply:
                    # Persist before DONE: a client that sees the terminal event
                    # must not have to keep the connection open for a DB write.
                    persist_kwargs: dict[str, object] = {
                        "conversation_id": conversation_id,
                        "user_id": user_id,
                        "tenant_id": tenant_id,
                        "user_content": persisted_user_message,
                        "assistant_content": full_reply,
                        "fallback_db": db,
                    }
                    if request.replace_from_message_id is not None:
                        persist_kwargs["replace_from_message_id"] = (
                            request.replace_from_message_id
                        )
                    await asyncio.to_thread(
                        _persist_conversation_turn, **persist_kwargs
                    )
                else:
                    logger.warning(
                        "Streaming completion for conversation %s had no content; turn not persisted.",
                        conversation_id,
                    )

                yield SSE_DONE_EVENT
            except Exception as e:
                logger.error("Error during streaming conversation completion: %s", e)
                provider = chat_req.service_name or "upstream"
                classified = classify_provider_error(e, provider)
                route_attempts = get_routing_diagnostics(e)
                error_payload = {
                    "error": {
                        "message": classified["message"],
                        "type": "server_error"
                        if classified["status_code"] >= 500
                        else "invalid_request_error",
                        "code": classified["status_code"],
                        "error_code": classified["error_code"],
                        "provider": classified["provider"],
                        **(
                            {"route_attempts": route_attempts} if route_attempts else {}
                        ),
                    }
                }
                yield format_sse_event(error_payload)
                yield SSE_DONE_EVENT

        stream_headers = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            EchoGateHeaders.ACCEL_BUFFERING: "no",
        }
        stream_headers.update(
            completion_headers(
                request=chat_req,
                response=first_chunk,
                quota_status=getattr(http_request.state, "quota_status", None),
            )
        )

        return StreamingResponse(
            sse_event_generator(),
            media_type="text/event-stream",
            headers=stream_headers,
        )

    # Non-streaming provider call
    if timeout_budget_ms is not None:
        llm_response = await llmService.generate_completion(
            chat_req, api_key=api_key, timeout_budget_ms=timeout_budget_ms
        )
    else:
        llm_response = await llmService.generate_completion(chat_req, api_key=api_key)

    for name, value in completion_headers(
        request=chat_req,
        response=llm_response,
        quota_status=getattr(http_request.state, "quota_status", None),
    ).items():
        http_response.headers[name] = value

    # Guard content=None: extract assistant content and persist atomic turn
    assistant_content = None
    if llm_response.choices and len(llm_response.choices) > 0:
        assistant_content = llm_response.choices[0].message.content

    if getattr(chat_req, "disable_log", False):
        logger.info(
            "Zero-retention mode active for conversation %s; skipping turn persistence.",
            conversation_id,
        )
    elif assistant_content is not None:
        svc = ConversationService(db)
        record_kwargs: dict[str, object] = {
            "conversation": conv,
            "user_content": persisted_user_message,
            "assistant_content": assistant_content,
            "tenant_id": tenant_id,
            "user_id": user_id,
        }
        if request.replace_from_message_id is not None:
            record_kwargs["replace_from_message_id"] = request.replace_from_message_id
        try:
            await asyncio.to_thread(svc.record_turn, **record_kwargs)
        except ValueError as err:
            raise HTTPException(status_code=409, detail=str(err)) from err
    else:
        logger.warning(
            "LLM completion returned no content for conversation %s; turn not persisted.",
            conversation_id,
        )

    return BaseAPIResponse.success_response(llm_response)
