from __future__ import annotations

from typing import Any


def api_key_security() -> list[dict[str, list[Any]]]:
    return [
        {"bearerAuth": []},
        {"bearerAuth": [], "cfAccessClientId": [], "cfAccessClientSecret": []},
    ]


def json_request(schema_ref: str) -> dict[str, Any]:
    return {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"$ref": schema_ref},
            }
        },
    }


def json_response(schema_ref: str, description: str = "JSON response") -> dict[str, Any]:
    return {
        "description": description,
        "content": {
            "application/json": {
                "schema": {"$ref": schema_ref},
            }
        },
    }


OPENAPI_SPEC: dict[str, Any] = {
    "openapi": "3.0.3",
    "info": {
        "title": "AIT Dashboard API",
        "version": "0.1",
        "description": "Dashboard controls plus backend-facing local AI inference endpoints.",
    },
    "servers": [{"url": "/"}],
    "tags": [
        {"name": "Dashboard", "description": "Worker status and admin controls."},
        {"name": "AI Adapter", "description": "Backend-facing local AI inference API."},
    ],
    "components": {
        "securitySchemes": {
            "bearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "AISTAR_AI_API_KEY",
                "description": "Use the value configured as AISTAR_AI_API_KEY.",
            },
            "cfAccessClientId": {
                "type": "apiKey",
                "in": "header",
                "name": "CF-Access-Client-Id",
                "description": "Cloudflare Access service-token client id.",
            },
            "cfAccessClientSecret": {
                "type": "apiKey",
                "in": "header",
                "name": "CF-Access-Client-Secret",
                "description": "Cloudflare Access service-token client secret.",
            },
        },
        "schemas": {
            "DashboardStatus": {
                "type": "object",
                "properties": {
                    "active": {"type": "boolean"},
                    "updatedAt": {"type": "string", "nullable": True},
                    "updatedBy": {"type": "string", "nullable": True},
                    "userEmail": {"type": "string"},
                    "admin": {"type": "boolean"},
                    "adminConfigured": {"type": "boolean"},
                    "identityEmails": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Email candidates detected from Cloudflare Access headers or cookies.",
                    },
                    "accessEmailHeaderPresent": {"type": "boolean"},
                    "accessJwtHeaderPresent": {"type": "boolean"},
                    "accessCookiePresent": {"type": "boolean"},
                    "running": {"type": "boolean"},
                    "ready": {
                        "type": "boolean",
                        "description": "True when the worker health endpoint is responding.",
                    },
                    "pid": {"type": "integer", "nullable": True},
                    "workerUrl": {"type": "string"},
                    "health": {"type": "object", "nullable": True},
                    "logFile": {"type": "string"},
                },
            },
            "DashboardActionResult": {
                "type": "object",
                "properties": {
                    "started": {"type": "boolean"},
                    "stopped": {"type": "boolean"},
                    "active": {"type": "boolean"},
                    "message": {"type": "string"},
                    "status": {"$ref": "#/components/schemas/DashboardStatus"},
                },
            },
            "ChatMessage": {
                "type": "object",
                "properties": {
                    "role": {"type": "string", "enum": ["system", "user", "assistant"]},
                    "content": {
                        "oneOf": [
                            {"type": "string"},
                            {"type": "array", "items": {"type": "object"}},
                        ]
                    },
                },
                "required": ["role", "content"],
            },
            "CompletionRequest": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "Plain text prompt."},
                    "content": {"type": "string", "description": "Alias for prompt."},
                    "messages": {
                        "type": "array",
                        "items": {"$ref": "#/components/schemas/ChatMessage"},
                        "description": "OpenAI-style chat messages. Use either prompt/content or messages.",
                    },
                    "model": {"type": "string"},
                    "maxNewTokens": {"type": "integer", "minimum": 1, "maximum": 4096, "default": 512},
                    "temperature": {"type": "number", "format": "float", "default": 0.8},
                },
                "example": {
                    "prompt": "Summarize why the local AIT worker is useful during development.",
                    "maxNewTokens": 256,
                    "temperature": 0.7,
                },
            },
            "CompletionResponse": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "model": {"type": "string"},
                    "text": {"type": "string"},
                    "usage": {
                        "type": "object",
                        "properties": {
                            "output_tokens": {"type": "integer"},
                        },
                    },
                },
            },
            "ErrorResponse": {
                "type": "object",
                "properties": {
                    "error": {"type": "string"},
                },
            },
        },
    },
    "paths": {
        "/api/status": {
            "get": {
                "tags": ["Dashboard"],
                "summary": "Get dashboard and worker status",
                "responses": {
                    "200": json_response("#/components/schemas/DashboardStatus", "Dashboard status"),
                },
            }
        },
        "/api/start": {
            "post": {
                "tags": ["Dashboard"],
                "summary": "Start the local AI worker",
                "description": "Starts the worker process when the dashboard is active. Any authenticated dashboard user may call this.",
                "responses": {
                    "200": json_response("#/components/schemas/DashboardActionResult", "Worker start result"),
                },
            }
        },
        "/api/stop": {
            "post": {
                "tags": ["Dashboard"],
                "summary": "Stop the local AI worker",
                "description": "Stops the worker process. Any authenticated dashboard user may call this.",
                "responses": {
                    "200": json_response("#/components/schemas/DashboardActionResult", "Worker stop result"),
                },
            }
        },
        "/api/activate": {
            "post": {
                "tags": ["Dashboard"],
                "summary": "Activate AI requests",
                "description": "Admin-only. When active, requests may be proxied to the worker.",
                "responses": {
                    "200": json_response("#/components/schemas/DashboardActionResult", "Activation result"),
                    "403": json_response("#/components/schemas/ErrorResponse", "Admin access required"),
                },
            }
        },
        "/api/deactivate": {
            "post": {
                "tags": ["Dashboard"],
                "summary": "Deactivate AI requests and stop the worker",
                "description": "Admin-only. Deactivation also stops the local worker process.",
                "responses": {
                    "200": json_response("#/components/schemas/DashboardActionResult", "Deactivation result"),
                    "403": json_response("#/components/schemas/ErrorResponse", "Admin access required"),
                },
            }
        },
        "/api/v1/ai/completions": {
            "post": {
                "tags": ["AI Adapter"],
                "summary": "Run AI completion",
                "description": "Proxy a backend AI request to the local AIT worker and return the full completion.",
                "security": api_key_security(),
                "requestBody": json_request("#/components/schemas/CompletionRequest"),
                "responses": {
                    "200": json_response("#/components/schemas/CompletionResponse", "Completion result"),
                    "400": json_response("#/components/schemas/ErrorResponse", "Invalid request"),
                    "401": json_response("#/components/schemas/ErrorResponse", "Missing or invalid AISTAR_AI_API_KEY"),
                    "502": json_response("#/components/schemas/ErrorResponse", "Worker request failed"),
                    "503": json_response("#/components/schemas/ErrorResponse", "AIT worker is inactive"),
                },
            }
        },
        "/api/v1/ai/completions/stream": {
            "post": {
                "tags": ["AI Adapter"],
                "summary": "Run streaming AI completion",
                "description": "Proxy a backend AI request to the local AIT worker and stream text chunks as SSE.",
                "security": api_key_security(),
                "requestBody": json_request("#/components/schemas/CompletionRequest"),
                "responses": {
                    "200": {
                        "description": "Server-Sent Events. Emits chunk events with data {\"text\":\"...\"}, then done.",
                        "content": {"text/event-stream": {"schema": {"type": "string"}}},
                    },
                    "400": json_response("#/components/schemas/ErrorResponse", "Invalid request"),
                    "401": json_response("#/components/schemas/ErrorResponse", "Missing or invalid AISTAR_AI_API_KEY"),
                    "502": json_response("#/components/schemas/ErrorResponse", "Worker stream failed"),
                    "503": json_response("#/components/schemas/ErrorResponse", "AIT worker is inactive"),
                },
            }
        },
    },
}
