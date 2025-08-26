import os
import json
import time
import uuid
import logging
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from langchain_google_genai import ChatGoogleGenerativeAI
import uvicorn

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s - %(message)s")
logger = logging.getLogger("api")

app = FastAPI()
llm = ChatGoogleGenerativeAI(
    model="gemini-2.0-flash",
    google_api_key=os.getenv("GOOGLE_API_KEY"),
    temperature=0.4
)

class QueryRequest(BaseModel):
    query: str

@app.post("/query")
async def handle_query(req: QueryRequest):
    req_id = str(uuid.uuid4())
    t0 = time.time()
    logger.info(f"[{req_id}] Received /query: {req.query}")

    server_params = StdioServerParameters(
        command="python",
        args=["tools_resources.py"],
        env=None
    )

    try:
        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                list_resp = await session.list_prompts()
                prompts_arr = []
                if isinstance(list_resp, dict):
                    prompts_arr = list_resp.get("prompts") or []
                elif hasattr(list_resp, 'prompts'):
                    prompts_arr = list_resp.prompts
                elif isinstance(list_resp, (list, tuple)):
                    prompts_arr = list(list_resp)

                names = []
                for p in prompts_arr:
                    if isinstance(p, str):
                        names.append(p)
                    elif isinstance(p, dict):
                        names.append(p.get("name") or p.get("id") or p.get("title") or "")
                    else:
                        nm = getattr(p, "name", None)
                        if nm:
                            names.append(nm)
                names = [n for n in names if n]
                logger.info(f"[{req_id}] Available MCP prompts: {names}")

                if "final_answer" not in names:
                    raise HTTPException(status_code=500, detail="Prompt 'final_answer' not exposed by MCP")

                prompt_result = await session.get_prompt("final_answer", {})
                logger.info(f"[{req_id}] Raw prompt result type: {type(prompt_result)}")
                logger.info(f"[{req_id}] Raw prompt result: {str(prompt_result)[:500]}...")

                final_prompt_text = None
                
                if hasattr(prompt_result, 'messages') and prompt_result.messages:
                    for message in prompt_result.messages:
                        if hasattr(message, 'content') and message.content:
                            if hasattr(message.content, 'text'):
                                final_prompt_text = message.content.text
                                break
                            elif isinstance(message.content, list):
                                for content_item in message.content:
                                    if hasattr(content_item, 'text'):
                                        final_prompt_text = content_item.text
                                        break
                elif isinstance(prompt_result, dict):
                    messages = prompt_result.get("messages") or []
                    parts = []
                    for msg in messages:
                        if not isinstance(msg, dict):
                            continue
                        content = msg.get("content") or []
                        for c in content:
                            text = c.get("text") if isinstance(c, dict) else None
                            if isinstance(text, str):
                                parts.append(text)
                    final_prompt_text = "\n".join(parts) if parts else None
                elif isinstance(prompt_result, str):
                    final_prompt_text = prompt_result.strip()

                if not final_prompt_text:
                    logger.error(f"[{req_id}] Failed to parse prompt. Raw result: {prompt_result}")
                    raise HTTPException(status_code=500, detail="Failed to parse 'final_answer' prompt from MCP")

                logger.info(f"[{req_id}] Extracted prompt text length: {len(final_prompt_text)}")

                planner_prompt = f"""
{final_prompt_text}

User: {req.query}

Return ONLY the JSON decision or a direct answer if no tool is needed.
"""
                logger.info(f"[{req_id}] Planning prompt prepared (len={len(planner_prompt)})")

                decision_resp = llm.invoke(planner_prompt)
                decision = decision_resp.content.strip()
                logger.info(f"[{req_id}] Raw planner decision: {decision}")
                resource_uri = None
                tool_name = None
                tool_args = {}
                fetched = None

                try:
                    if decision.startswith("```"):
                        lines = decision.split('\n')
                        if lines[0].strip().startswith("```"):
                            lines = lines[1:]
                        if lines and (lines[-1].strip().startswith("```") or lines[-1].strip() == "```"):
                            lines = lines[:-1]
                        decision = '\n'.join(lines).strip()
                    call = json.loads(decision)
                    resource_uri = call.get("resource")
                    tool_name = call.get("name")
                    tool_args = call.get("args", {})
                    logger.info(f"[{req_id}] Parsed plan -> resource: {resource_uri} tool: {tool_name} args: {json.dumps(tool_args)[:512]}")
                except Exception:
                    logger.info(f"[{req_id}] No JSON decision detected; treating decision as direct answer")
                    return {"request_id": req_id, "answer": decision, "data": None}

                if resource_uri:
                    logger.info(f"[{req_id}] Reading MCP resource '{resource_uri}'")
                    res = await session.read_resource(resource_uri)
                    fetched = res.contents[0].text if res.contents else None
                elif tool_name:
                    logger.info(f"[{req_id}] Invoking MCP tool '{tool_name}' with args: {json.dumps(tool_args)[:1024]}")
                    result = await session.call_tool(tool_name, tool_args)
                    fetched = result.content[0].text if result.content else None

                if isinstance(fetched, str):
                    try:
                        fetched = json.loads(fetched)
                    except Exception:
                        pass

                context_block = json.dumps(fetched) if fetched is not None else "{}"
                answer_prompt = f"""
{final_prompt_text}

User: {req.query}

Fetched tool data (JSON): {context_block}

Compose the final answer.
"""
                logger.info(f"[{req_id}] Final answer prompt prepared (len={len(answer_prompt)})")
                final = llm.invoke(answer_prompt)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"[{req_id}] MCP error: {e}")
        raise HTTPException(status_code=500, detail=f"MCP error: {str(e)}")

    logger.info(f"[{req_id}] Final answer len={len(final.content)}")
    elapsed_ms = int((time.time() - t0) * 1000)
    logger.info(f"[{req_id}] Completed /query in {elapsed_ms} ms")

    return {"request_id": req_id, "answer": final.content, "data": fetched}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8001)