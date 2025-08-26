# MCP Client + Server (FastAPI + fastmcp)

### Overview
This project exposes a FastAPI endpoint that plans and executes calls to an MCP server over stdio. It uses Google Gemini for reasoning/planning, MongoDB for data tools, and Google Sheets as a resource.

### Prerequisites
- **Python**: 3.10+
- **pip**: latest
- **MongoDB**: URI for a reachable instance
- **Google API key** for Gemini (`GOOGLE_API_KEY`)
- **Google Service Account JSON** with Sheets/Drive scopes
  - Either place `service_account.json` in the repo root, or set `GOOGLE_SERVICE_ACCOUNT_JSON` to its absolute path
- Network access to `open-meteo.com` and Google APIs

### Setup (virtual environment)
- Linux/macOS
```bash
python3 -m venv env
source env/bin/activate
pip install --upgrade pip
```

### Install dependencies
```bash
pip install -r requirements.txt
```

### Environment variables
Create a `.env` file in the repo root with the following (example):
```dotenv
# Google Gemini
GOOGLE_API_KEY=your_google_api_key_here

# MongoDB
MONGODB_URI=mongodb+srv://user:pass@cluster0.example.mongodb.net
MONGODB_DB=my_database

# Google Service Account
# Option A: keep default service_account.json at repo root
# GOOGLE_SERVICE_ACCOUNT_JSON=/absolute/path/to/service_account.json  # Option B
```
Notes:
- If `GOOGLE_SERVICE_ACCOUNT_JSON` is not set, the app looks for `service_account.json` in the repo root.
- Ensure the service account has access to the target Google Sheet if you use the provided resource.

### How the client and MCP server connect
- The FastAPI app in `client.py` handles HTTP requests at `/query`.
- On each `/query`, the app launches the MCP server over stdio using:
  - Command: `python`
  - Args: `tools_resources.py`
- The MCP server (powered by `fastmcp`) exposes:
  - Prompt: `final_answer`
  - Tools: `insert_data`, `update_data`, `delete_data`, `read_data`, `get_weather`, `get_prompt_text`
  - Resource: `api://sheets/job_descriptions`
- Flow:
  1) Client fetches `final_answer` prompt from MCP
  2) Client asks Gemini to decide whether to call a tool/resource (JSON-only decision) or answer directly
  3) If a tool/resource is needed, client invokes it via MCP
  4) Client asks Gemini to compose the final answer, returns JSON: `{ request_id, answer, data }`

### Run the API server
```bash
python client.py
# FastAPI will listen on 0.0.0.0:8001
```

You do NOT need to start the MCP server separately; it is launched automatically by the client via stdio.

### Call the /query endpoint
- Simple `curl` example:
```bash
curl -sS -X POST \
  http://localhost:8001/query \
  -H 'Content-Type: application/json' \
  -d '{"query": "What is the weather in Paris?"}'
```
Response shape:
```json
{
  "request_id": "<uuid>",
  "answer": "<final text answer>",
  "data": { /* optional tool/resource JSON if any */ }
}
```

