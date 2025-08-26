import os
import sys
import json
import uuid
import time
import logging
from typing import Any, Dict, List, Union
from dotenv import load_dotenv
from pymongo import MongoClient
from fastmcp import FastMCP
import gspread
from google.oauth2.service_account import Credentials
import requests

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s - %(message)s")
logger = logging.getLogger("mcp")


MONGODB_URI = os.getenv("MONGODB_URI")
MONGODB_DB = os.getenv("MONGODB_DB")

if not all([MONGODB_URI, MONGODB_DB]):
    print("Missing MongoDB environment variables MONGODB_URI or MONGODB_DB", file=sys.stderr)

mongo_client = MongoClient(MONGODB_URI) if MONGODB_URI else None
mongo_db = mongo_client[MONGODB_DB] if (mongo_client and MONGODB_DB) else None

SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "service_account.json")
SHEETS_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

sheets_client = None
try:
    if os.path.exists(SERVICE_ACCOUNT_FILE):
        sheets_creds = Credentials.from_service_account_file(
            SERVICE_ACCOUNT_FILE, scopes=SHEETS_SCOPES
        )
        sheets_client = gspread.authorize(sheets_creds)
except Exception as e:
    print(f"Google Sheets auth initialization failed: {e}", file=sys.stderr)


mcp = FastMCP()


FINAL_ANSWER_PROMPT = """You are an agent with access to tools and resources via MCP.

Available tools (JSON-only protocol):
- insert_data(collection, data)
- update_data(collection, filter, update)
- delete_data(collection, filter)
- read_data(collection, filter)
- get_weather(location)

Available resources (read-only):
- api://sheets/job_descriptions

Behavior:
1) When asked, decide if a tool or resource is required.
   - For tools: return ONLY JSON -> {"tool": "tool_name", "name": "tool_name", "args": {...}}
   - For resources: return ONLY JSON -> {"resource": "api://sheets/job_descriptions"}
   Do not add any commentary. Strict JSON only.
2) After results are provided back to you, compose a concise final answer for the user using the results.
If no tool/resource is required, answer directly."""

@mcp.prompt(name="final_answer", description="Agent planning and answer composition prompt")
def final_answer_prompt() -> str:
    """Returns the final answer prompt for agent planning and composition."""
    logger.info("[prompt] final_answer requested")
    return FINAL_ANSWER_PROMPT


def normalize_filter(filter: dict) -> dict:
    """
    Normalize filter to make string comparisons case-insensitive.
    Converts string values into case-insensitive regex.
    """
    normalized = {}
    for k, v in filter.items():
        if isinstance(v, str):
            normalized[k] = {"$regex": v, "$options": "i"}
        else:
            normalized[k] = v
    return normalized


@mcp.tool
def insert_data(collection: str, data) -> dict:
    call_id = str(uuid.uuid4())
    t0 = time.time()
    logger.info(f"[tool:{call_id}] insert_data collection={collection} data={(json.dumps(data) if not isinstance(data, str) else data)}")
    try:
        if mongo_db is None:
            return {"success": False, "error": "MongoDB not configured"}
        if isinstance(data, list):
            result = mongo_db[collection].insert_many(data)
            out = {
                "success": True,
                "inserted_ids": [str(_id) for _id in result.inserted_ids],
                "message": f"Inserted {len(result.inserted_ids)} documents into {collection}",
            }
        else:
            result = mongo_db[collection].insert_one(data)
            out = {
                "success": True,
                "inserted_id": str(result.inserted_id),
                "message": f"Document inserted successfully into {collection}",
            }
        logger.info(f"[tool:{call_id}] insert_data done in {int((time.time()-t0)*1000)} ms")
        return out
    except Exception as e:
        logger.exception(f"[tool:{call_id}] insert_data error: {e}")
        return {"success": False, "error": str(e)}


@mcp.tool
def update_data(collection: str, filter, update) -> dict:
    call_id = str(uuid.uuid4())
    t0 = time.time()
    logger.info(f"[tool:{call_id}] update_data collection={collection} filter={(json.dumps(filter))} update={(json.dumps(update))}")
    try:
        if mongo_db is None:
            return {"success": False, "error": "MongoDB not configured"}
        def ensure_update_ops(u: dict) -> dict:
            if not isinstance(u, dict):
                return u
            has_dollar = any(str(k).startswith("$") for k in u.keys())
            return u if has_dollar else {"$set": u}

        if isinstance(filter, list) and isinstance(update, list) and len(filter) == len(update):
            results: List[Dict[str, int]] = []
            total_modified = 0
            for f, u in zip(filter, update):
                normalized_filter = normalize_filter(f)
                u = ensure_update_ops(u)
                res = mongo_db[collection].update_many(normalized_filter, u)
                results.append({"matched": res.matched_count, "modified": res.modified_count})
                total_modified += res.modified_count
            out = {
                "success": True,
                "details": results,
                "total_modified": total_modified,
                "message": f"Updated {total_modified} documents in {collection}",
            }
        else:
            normalized_filter = normalize_filter(filter)
            update = ensure_update_ops(update)
            res = mongo_db[collection].update_many(normalized_filter, update)
            out = {
                "success": True,
                "matched": res.matched_count,
                "modified": res.modified_count,
                "message": f"Updated {res.modified_count} documents in {collection}",
            }
        logger.info(f"[tool:{call_id}] update_data done in {int((time.time()-t0)*1000)} ms")
        return out
    except Exception as e:
        logger.exception(f"[tool:{call_id}] update_data error: {e}")
        return {"success": False, "error": str(e)}


@mcp.tool
def delete_data(collection: str, filter) -> dict:
    call_id = str(uuid.uuid4())
    t0 = time.time()
    logger.info(f"[tool:{call_id}] delete_data collection={collection} filter={(json.dumps(filter))}")
    try:
        if mongo_db is None:
            return {"success": False, "error": "MongoDB not configured"}
        if isinstance(filter, list):
            total_deleted = 0
            details: List[Dict[str, Union[int, Dict[str, Any]]]] = []
            for f in filter:
                normalized_filter = normalize_filter(f)
                res = mongo_db[collection].delete_many(normalized_filter)
                total_deleted += res.deleted_count
                details.append({"deleted": res.deleted_count, "filter": f})
            out = {
                "success": True,
                "details": details,
                "total_deleted": total_deleted,
                "message": f"Deleted {total_deleted} documents from {collection}",
            }
        else:
            normalized_filter = normalize_filter(filter)
            res = mongo_db[collection].delete_many(normalized_filter)
            out = {
                "success": True,
                "deleted": res.deleted_count,
                "message": f"Deleted {res.deleted_count} documents from {collection}",
            }
        logger.info(f"[tool:{call_id}] delete_data done in {int((time.time()-t0)*1000)} ms")
        return out
    except Exception as e:
        logger.exception(f"[tool:{call_id}] delete_data error: {e}")
        return {"success": False, "error": str(e)}


@mcp.tool
def read_data(collection: str, filter) -> dict:
    call_id = str(uuid.uuid4())
    t0 = time.time()
    logger.info(f"[tool:{call_id}] read_data collection={collection} filter={(json.dumps(filter))}")
    try:
        if mongo_db is None:
            return {"success": False, "error": "MongoDB not configured"}
        if isinstance(filter, list):
            results: List[Dict[str, Any]] = []
            total_found = 0
            for f in filter:
                normalized_filter = normalize_filter(f)
                docs = list(mongo_db[collection].find(normalized_filter))
                for doc in docs:
                    doc["_id"] = str(doc["_id"])
                results.append({"filter": f, "documents": docs, "count": len(docs)})
                total_found += len(docs)
            out = {
                "success": True,
                "results": results,
                "total_found": total_found,
                "message": f"Found {total_found} documents in {collection}",
            }
        else:
            normalized_filter = normalize_filter(filter)
            docs = list(mongo_db[collection].find(normalized_filter))
            for doc in docs:
                doc["_id"] = str(doc["_id"])
            out = {
                "success": True,
                "documents": docs,
                "count": len(docs),
                "message": f"Found {len(docs)} documents in {collection}",
            }
        logger.info(f"[tool:{call_id}] read_data done in {int((time.time()-t0)*1000)} ms (count={out.get('count') or out.get('total_found')})")
        return out
    except Exception as e:
        logger.exception(f"[tool:{call_id}] read_data error: {e}")
        return {"success": False, "error": str(e)}


@mcp.resource("api://sheets/job_descriptions")
def sheets_job_descriptions_resource() -> str:
    call_id = str(uuid.uuid4())
    t0 = time.time()
    logger.info(f"[resource:{call_id}] sheets_job_descriptions start")
    if sheets_client is None:
        raise ValueError("Google Sheets client not configured. Ensure service_account.json present.")
    spreadsheet = sheets_client.open_by_url(
        "https://docs.google.com/spreadsheets/d/11_tbCKp9h9GS6FDzhpDHxmjKa8iUhB2PKA6OyTwvy6Q/edit?gid=0#gid=0"
    )
    worksheet = spreadsheet.sheet1
    values = worksheet.get_all_values()
    out = json.dumps({"jobs": values})
    logger.info(f"[resource:{call_id}] sheets_job_descriptions done in {int((time.time()-t0)*1000)} ms (rows={len(values)})")
    return out


@mcp.tool
def get_weather(location: str) -> dict:
    call_id = str(uuid.uuid4())
    t0 = time.time()
    logger.info(f"[tool:{call_id}] get_weather location={location}")
    try:
        geo_resp = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": location, "count": 1, "language": "en", "format": "json"},
            timeout=15,
        )
        geo_resp.raise_for_status()
        geo_data = geo_resp.json()
        if not geo_data.get("results"):
            return {"success": False, "error": f"Location not found: {location}"}
        first = geo_data["results"][0]
        lat, lon = first["latitude"], first["longitude"]
        resolved_name = first.get("name")
        country = first.get("country")

        weather_resp = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": [
                    "temperature_2m",
                    "relative_humidity_2m",
                    "apparent_temperature",
                    "wind_speed_10m",
                ],
            },
            timeout=15,
        )
        weather_resp.raise_for_status()
        weather = weather_resp.json().get("current", {})
        out = {
            "success": True,
            "location": {
                "name": resolved_name,
                "country": country,
                "latitude": lat,
                "longitude": lon,
            },
            "weather": weather,
        }
        logger.info(f"[tool:{call_id}] get_weather done in {int((time.time()-t0)*1000)} ms")
        return out
    except Exception as e:
        logger.exception(f"[tool:{call_id}] get_weather error: {e}")
        return {"success": False, "error": str(e)}


@mcp.tool
def get_prompt_text(name: str) -> dict:
    call_id = str(uuid.uuid4())
    logger.info(f"[tool:{call_id}] get_prompt_text name={name}")
    mapping = {
        "final_answer": FINAL_ANSWER_PROMPT,
    }
    if name not in mapping:
        return {"success": False, "error": f"Unknown prompt name: {name}"}
    return {"success": True, "name": name, "text": mapping[name]}


if __name__ == "__main__":
    try:
        logger.info("[startup] Unified-MCP starting")
        mcp.run()
    except Exception as e:
        logger.exception(f"Error running MCP server: {e}")
        sys.exit(1)