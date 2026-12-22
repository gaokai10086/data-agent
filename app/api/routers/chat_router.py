import json

from fastapi import APIRouter, Depends, HTTPException
from starlette.responses import StreamingResponse
from app.api.deps import get_chat_service
from app.schemas.chat import QuerySchema
from app.core.llm import LLMConfigError, LLMFactory
from app.core.logging import logger
from app.service.sql_error_handling import safe_error_detail
from app.service.mysql_conversation_repository import conversation_repository

"""
不负责问大模型，也不负责查 MySQL，只负责把前端提的问题交给后面的师傅（chat_service）再把师傅一口一口吐出来的结果像流水一样还给前端
"""
# APIRouter(prefix="/api")：定门牌号。只要用户访问网址后面带 /api/... 的，都归这个文件管
chat_router = APIRouter(prefix="/api")


def _progress_message(stage: str) -> str:
    """把内部节点名称归并为少量用户可理解的业务阶段。"""
    if any(keyword in stage for keyword in ("SQL", "执行")):
        return "正在执行数据查询..."
    if any(keyword in stage for keyword in ("结果", "图表", "洞察", "建议", "汇总", "报告")):
        return "正在生成分析结果..."
    if any(keyword in stage for keyword in ("关键词", "召回", "关联", "候选表", "上下文")):
        return "正在准备查询数据..."
    return "正在理解问题..."


def _next_assistant_status(current: str, chunk: object) -> str:
    """根据异动 Agent 的终态事件决定消息状态，失败后不能被普通事件覆盖。"""
    if not isinstance(chunk, dict) or current == "failed":
        return current
    if (
        chunk.get("type") == "anomaly_preparation_result"
        and chunk.get("status") == "failed"
    ):
        return "failed"
    # P0-1 当前把技术失败编码为 anomaly 的 error_response；兼容该协议。
    if chunk.get("type") == "error_response" and chunk.get("agent") == "anomaly":
        return "failed"
    if chunk.get("type") == "anomaly_result" and chunk.get("status") == "failed":
        return "failed"
    return current


#  @chat_router.post("/query")：全路径就是 /api/query。当前端（比如网页上的发送按钮）用 POST 方式发请求时，就会触发这个函数。
# query: QuerySchema：前端发过来的数据必须符合 QuerySchema 定的规矩。如果前端乱发一通，代码在这里直接报错拒绝，根本不会往下走。
# chat_service=Depends(get_chat_service)：可以理解为“帮我把真正会干活的师傅叫过来，名字叫 chat_service
@chat_router.post("/query")
async def date_query(query: QuerySchema, chat_service=Depends(get_chat_service)):
    try:
        provider, model_tier = LLMFactory.resolve_selection(query.provider, query.model_tier)
    except LLMConfigError as exc:
        logger.warning("[Chat API] invalid model selection: {}", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    query.provider = provider
    query.model_tier = model_tier
    logger.info(
        "[Chat API] received provider={} model={} session_id={} query={}",
        query.provider,
        query.model_tier,
        query.session_id,
        query.query[:80],
    )
    async def event_stream():
        last_progress = None
        assistant_events = []
        agent_type = ""
        user_message = None
        assistant_status = "completed"
        terminal_error_sent = False
        try:
            conversation_repository.create_conversation(query.session_id, query.query[:80])
            user_message = conversation_repository.add_message(
                query.session_id, request_id=query.request_id, role="user",
                status="pending", content=query.query,
            )
            #  chat_service.stream_chat(query.query)：拿着用户的提问去问大模型、去查数据库
            async for chunk in chat_service.stream_chat(
                query.query,
                session_id=query.session_id,
                provider=query.provider,
                model_tier=query.model_tier,
            ):
                # 细粒度节点只保留在服务端，前端仅接收聚合后的业务进度。
                if isinstance(chunk, dict) and (
                    ("stage" in chunk or chunk.get("type") == "thought")
                    and chunk.get("type") not in {
                        "anomaly_progress", "anomaly_kpi", "anomaly_chart",
                        "anomaly_sql_result", "anomaly_diagnosis", "anomaly_result",
                    }
                ):
                    stage = str(chunk.get("stage") or chunk.get("content") or "")
                    progress = _progress_message(stage)
                    if progress != last_progress:
                        last_progress = progress
                        yield f"data: {json.dumps({'type': 'progress', 'content': progress}, ensure_ascii=False)}\n\n"
                    continue
                #  读取大模型每吐出一个词或者一句话（叫 chunk）
                if isinstance(chunk, dict):
                    assistant_events.append(chunk)
                    assistant_status = _next_assistant_status(assistant_status, chunk)
                    if chunk.get("type") == "error_response":
                        terminal_error_sent = True
                    if chunk.get("type") == "bi_report":
                        agent_type = "data_agent"
                    elif chunk.get("type") in {"anomaly_result", "change_analysis_report"}:
                        agent_type = "anomaly_agent"
                yield f"data: {json.dumps(chunk, ensure_ascii=False, default=str)}\n\n"
            structured = next(
                (item for item in reversed(assistant_events)
                 if item.get("type") in {"bi_report", "anomaly_result", "change_analysis_report"}),
                None,
            )
            conversation_repository.add_message(
                query.session_id, request_id=query.request_id, role="assistant",
                agent_type=agent_type, status=assistant_status,
                content=structured.get("content", "") if structured else "",
                structured_result=structured,
            )
            conversation_repository.update_message(
                user_message["id"],
                status=assistant_status,
                content=query.query,
            )
        except Exception as e:
            logger.error("Chat stream failed: {}", safe_error_detail(e))
            friendly_error = "暂时无法完成这次数据查询，请稍后重试或联系管理员。"
            try:
                if user_message:
                    conversation_repository.update_message(user_message["id"], status="failed", content=query.query)
                conversation_repository.add_message(
                    query.session_id, request_id=query.request_id, role="assistant",
                    agent_type=agent_type, status="failed", content=friendly_error,
                )
            except Exception:
                logger.exception("会话消息持久化失败")
            #  已通过流式事件发送失败提示时，不再重复发送最终错误。
            if not terminal_error_sent:
                yield f"data: {json.dumps({'type': 'error_response', 'content': friendly_error, 'error': friendly_error}, ensure_ascii=False, default=str)}\n\n"

    # 大模型流式输出，产生数据立刻发送到前端
    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
    )
