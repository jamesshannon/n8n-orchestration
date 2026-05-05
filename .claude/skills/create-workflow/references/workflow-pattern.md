# Standard Workflow Pattern — n8n JSON Reference

This document shows how the standard workflow pattern (SPECS.md Section 4.1) maps to n8n workflow JSON.

## Node Types Used

| Purpose | n8n Node Type | typeVersion |
|---|---|---|
| Cron trigger | `n8n-nodes-base.scheduleTrigger` | 1.2 |
| Webhook trigger | `n8n-nodes-base.webhook` | 2 |
| Manual trigger | `n8n-nodes-base.manualTrigger` | 1 |
| HTTP Request (state commit/heal) | `n8n-nodes-base.httpRequest` | 4.2 |
| Switch (branch on status) | `n8n-nodes-base.switch` | 3 |
| Basic LLM Chain (evaluation) | `@n8n/n8n-nodes-langchain.chainLlm` | 1.9 |
| Anthropic Chat Model (sub-node) | `@n8n/n8n-nodes-langchain.lmChatAnthropic` | 1.3 |
| Structured Output Parser (sub-node) | `@n8n/n8n-nodes-langchain.outputParserStructured` | 1.3 |
| Sub-workflow call | `n8n-nodes-base.executeWorkflow` | 1 |
| Data Table (CRUD) | `n8n-nodes-base.dataTable` | 1 |
| Telegram (send/edit) | `n8n-nodes-base.telegram` | 1.2 |
| No Operation | `n8n-nodes-base.noOp` | 1 |
| Set (assign variables) | `n8n-nodes-base.set` | 3.4 |

## Example: Schedule Trigger Node

```json
{
  "id": "trigger-uuid",
  "name": "Every 15 minutes",
  "type": "n8n-nodes-base.scheduleTrigger",
  "position": [0, 0],
  "parameters": {
    "rule": {
      "interval": [{ "field": "minutes", "minutesInterval": 15 }]
    }
  },
  "typeVersion": 1.2
}
```

## Example: Execute Script (HTTP Request)

```json
{
  "id": "execute-uuid",
  "name": "Execute Script",
  "type": "n8n-nodes-base.httpRequest",
  "position": [220, 0],
  "parameters": {
    "url": "http://n8n-scripts:8000/packages/PACKAGE_NAME/execute",
    "method": "POST",
    "sendBody": true,
    "specifyBody": "json",
    "jsonBody": "={{ JSON.stringify({ action: 'default_action' }) }}",
    "options": {
      "timeout": 300000
    }
  },
  "typeVersion": 4.2
}
```

## Example: Branch on Status (Switch)

```json
{
  "id": "switch-uuid",
  "name": "Branch on Status",
  "type": "n8n-nodes-base.switch",
  "position": [440, 0],
  "parameters": {
    "rules": {
      "values": [
        {
          "conditions": {
            "options": { "version": 2, "combinator": "and" },
            "conditions": [{
              "leftValue": "={{ $json.script_response.status }}",
              "rightValue": "success",
              "operator": { "type": "string", "operation": "equals" }
            }]
          },
          "renameOutput": true,
          "outputKey": "success"
        },
        {
          "conditions": {
            "options": { "version": 2, "combinator": "and" },
            "conditions": [{
              "leftValue": "={{ $json.script_response.status }}",
              "rightValue": "healable_error",
              "operator": { "type": "string", "operation": "equals" }
            }]
          },
          "renameOutput": true,
          "outputKey": "healable_error"
        },
        {
          "conditions": {
            "options": { "version": 2, "combinator": "and" },
            "conditions": [{
              "leftValue": "={{ $json.script_response.status }}",
              "rightValue": "fatal_error",
              "operator": { "type": "string", "operation": "equals" }
            }]
          },
          "renameOutput": true,
          "outputKey": "fatal_error"
        }
      ]
    },
    "options": {
      "fallbackOutput": "extra"
    }
  },
  "typeVersion": 3
}
```

## Example: Commit State (HTTP Request)

The script already staged the new state to `pending.json` keyed by `$execution.id`. The commit node just promotes pending → state — no body needed.

```json
{
  "id": "commit-state-uuid",
  "name": "Commit State",
  "type": "n8n-nodes-base.httpRequest",
  "position": [1100, 0],
  "parameters": {
    "url": "=http://n8n-scripts:8000/packages/PACKAGE_NAME/state/commit/{{ $execution.id }}",
    "method": "POST"
  },
  "typeVersion": 4.2
}
```

## Example: Trigger Healing (HTTP Request)

```json
{
  "id": "heal-uuid",
  "name": "Trigger Healing",
  "type": "n8n-nodes-base.httpRequest",
  "position": [660, 200],
  "parameters": {
    "url": "http://n8n-scripts:8000/packages/PACKAGE_NAME/heal",
    "method": "POST",
    "sendBody": true,
    "specifyBody": "json",
    "jsonBody": "={{ JSON.stringify($json.script_response.error) }}"
  },
  "typeVersion": 4.2
}
```

## Connection Format

Connections map from source node name to an array of output arrays. Each output index corresponds to a switch branch or node output.

```json
{
  "connections": {
    "Every 15 minutes": {
      "main": [[{ "node": "Execute Script", "type": "main", "index": 0 }]]
    },
    "Execute Script": {
      "main": [[{ "node": "Branch on Status", "type": "main", "index": 0 }]]
    },
    "Branch on Status": {
      "main": [
        [{ "node": "LLM Evaluate", "type": "main", "index": 0 }],
        [{ "node": "Healing Decision", "type": "main", "index": 0 }],
        [{ "node": "Notify Fatal", "type": "main", "index": 0 }],
        [{ "node": "Log Intermittent", "type": "main", "index": 0 }]
      ]
    }
  }
}
```

Output index mapping for the Switch node:
- Index 0 → first rule match (success)
- Index 1 → second rule match (healable_error)
- Index 2 → third rule match (fatal_error)
- Index 3 → fallback/extra (intermittent / unknown)

## Top-Level Workflow Structure

```json
{
  "name": "Package Display Name",
  "nodes": [ ... ],
  "connections": { ... },
  "settings": {
    "executionOrder": "v1"
  },
  "active": false
}
```

Set `active: false` — workflows are activated manually or via the n8n API after syncing and verification.

## AI Evaluation Pattern

Use the **Basic LLM Chain** (not AI Agent) for structured evaluation tasks. AI Agent requires tools and is unreliable with output parsers. The Basic LLM Chain is simpler and produces consistent structured output.

### Architecture

```
[Previous Node] → [Code: Format Prompt] → [Basic LLM Chain] → [Next Node]
                                                 ↓ (sub-nodes)
                                           Chat Model (Sonnet) ← evaluation (smart model)
                                           Structured Output Parser
                                                 ↓
                                           Chat Model (Haiku) ← auto-fix (cheap model)
```

- **Sonnet** powers the main evaluation (complex reasoning)
- **Haiku** powers the output parser auto-fix (simple JSON formatting corrections)

### Prompt Input

The Basic LLM Chain reads its user prompt from the `chatInput` field of the incoming item. Use a Code node to format data into a prompt:

```json
{
  "parameters": {
    "jsCode": "const data = $json.script_response.data;\nconst prompt = `Evaluate this data:\\n\\n${JSON.stringify(data, null, 2)}`;\nreturn { chatInput: prompt };"
  },
  "type": "n8n-nodes-base.code",
  "typeVersion": 2
}
```

### Example: Basic LLM Chain Node

System messages go in `messages.messageValues`. The `type` field is omitted when it is the default `"System"`. Other valid types: `"User"`, `"AI"` (note: **capitalized**, not lowercase — `"system"` will cause an "invalid message type" error).

```json
{
  "id": "llm-chain-uuid",
  "name": "Evaluate Thread",
  "type": "@n8n/n8n-nodes-langchain.chainLlm",
  "typeVersion": 1.9,
  "position": [660, 0],
  "parameters": {
    "hasOutputParser": true,
    "messages": {
      "messageValues": [
        {
          "message": "You are an assistant evaluating data. Classify urgency and provide structured output.\n\n## Rules\n- rule 1\n- rule 2"
        }
      ]
    },
    "batching": {}
  }
}
```

### Example: Anthropic Chat Model (Sub-Node)

```json
{
  "id": "chat-model-uuid",
  "name": "Anthropic Chat Model",
  "type": "@n8n/n8n-nodes-langchain.lmChatAnthropic",
  "typeVersion": 1.3,
  "position": [560, 220],
  "parameters": {
    "model": {
      "__rl": true,
      "mode": "list",
      "value": "claude-sonnet-4-5-20250929",
      "cachedResultName": "Claude Sonnet 4.5"
    },
    "options": {}
  },
  "credentials": {
    "anthropicApi": {
      "id": "CREDENTIAL_ID",
      "name": "Anthropic account"
    }
  }
}
```

### Example: Structured Output Parser (Sub-Node)

Use `schemaType: "manual"` with a JSON Schema in `inputSchema`. Set `autoFix: true` and connect a cheap chat model (Haiku) to auto-correct malformed LLM output.

```json
{
  "id": "output-parser-uuid",
  "name": "Structured Output Parser",
  "type": "@n8n/n8n-nodes-langchain.outputParserStructured",
  "typeVersion": 1.3,
  "position": [720, 220],
  "parameters": {
    "schemaType": "manual",
    "inputSchema": "{\n  \"type\": \"object\",\n  \"properties\": {\n    \"urgency\": {\n      \"type\": \"string\",\n      \"enum\": [\"urgent\", \"normal\", \"skip\"],\n      \"description\": \"Urgency classification\"\n    },\n    \"summary\": {\n      \"type\": \"string\",\n      \"description\": \"One-sentence summary\"\n    }\n  },\n  \"required\": [\"urgency\", \"summary\"]\n}",
    "autoFix": true
  }
}
```

### AI Evaluation Connections

Sub-nodes use special connection types (`ai_languageModel`, `ai_outputParser`) instead of `main`:

```json
{
  "connections": {
    "Format Prompt": {
      "main": [[{ "node": "Evaluate Thread", "type": "main", "index": 0 }]]
    },
    "Evaluate Thread": {
      "main": [[{ "node": "Route by Urgency", "type": "main", "index": 0 }]]
    },
    "Anthropic Chat Model": {
      "ai_languageModel": [[{ "node": "Evaluate Thread", "type": "ai_languageModel", "index": 0 }]]
    },
    "Structured Output Parser": {
      "ai_outputParser": [[{ "node": "Evaluate Thread", "type": "ai_outputParser", "index": 0 }]]
    },
    "Anthropic Chat Model (Auto-Fix)": {
      "ai_languageModel": [[{ "node": "Structured Output Parser", "type": "ai_languageModel", "index": 0 }]]
    }
  }
}
```

### Design Notes

- **No memory needed**: Each evaluation is independent — don't connect a Simple Memory node.
- **Schema descriptions matter**: The LLM sees the JSON Schema field descriptions as part of the output format instructions. Write clear descriptions with allowed values.
- **Prompt + schema must be consistent**: The system message classification rules must match the schema's `enum` values exactly.
- **Auto-fix adds resilience**: The Structured Output Parser's `autoFix: true` with a connected Haiku model catches and corrects JSON formatting errors without re-running the expensive Sonnet evaluation.

---

## Data Table Node

Use `n8n-nodes-base.dataTable` for internal n8n data storage. No credentials needed. Reference tables with `%%DATATABLE:table_name%%` placeholder — resolved by `n8n_sync.py` at sync time.

### Insert Row (auto-map)

Maps all incoming JSON fields to matching table columns by name. Unmatched fields are ignored.

```json
{
  "id": "save-row-001",
  "name": "Save Row",
  "type": "n8n-nodes-base.dataTable",
  "position": [660, 0],
  "parameters": {
    "operation": "insert",
    "dataTableId": {
      "__rl": true,
      "mode": "id",
      "value": "%%DATATABLE:my_table%%"
    },
    "columns": {
      "mappingMode": "autoMapInputData"
    },
    "options": {}
  },
  "typeVersion": 1
}
```

The insert returns the row with its auto-generated `id` field, which downstream nodes can reference.

### Get Rows (with filter)

```json
{
  "id": "lookup-001",
  "name": "Lookup Row",
  "type": "n8n-nodes-base.dataTable",
  "position": [660, 0],
  "parameters": {
    "operation": "get",
    "dataTableId": {
      "__rl": true,
      "mode": "id",
      "value": "%%DATATABLE:my_table%%"
    },
    "matchType": "allConditions",
    "conditions": {
      "options": {
        "typeValidation": "strict"
      },
      "conditions": [
        {
          "leftValue": "={{ $json.row_id }}",
          "rightValue": "",
          "operator": {
            "type": "string",
            "operation": "equals"
          },
          "id": "condition-uuid-here"
        }
      ],
      "combinator": "and"
    },
    "returnAll": false,
    "limit": 1,
    "options": {}
  },
  "typeVersion": 1
}
```

### Update Rows (with filter + mapping)

```json
{
  "id": "update-001",
  "name": "Update Status",
  "type": "n8n-nodes-base.dataTable",
  "position": [660, 0],
  "parameters": {
    "operation": "update",
    "dataTableId": {
      "__rl": true,
      "mode": "id",
      "value": "%%DATATABLE:my_table%%"
    },
    "matchType": "allConditions",
    "conditions": {
      "options": {
        "typeValidation": "strict"
      },
      "conditions": [
        {
          "leftValue": "={{ $json.row_id }}",
          "rightValue": "",
          "operator": {
            "type": "string",
            "operation": "equals"
          },
          "id": "condition-uuid-here"
        }
      ],
      "combinator": "and"
    },
    "columns": {
      "mappingMode": "autoMapInputData"
    },
    "options": {}
  },
  "typeVersion": 1
}
```

### Table Schema Files

Packages can define a `datatable.json` in their package directory:

```json
{
  "name": "my_table",
  "columns": [
    {"name": "field_name", "type": "string"},
    {"name": "count", "type": "number"}
  ]
}
```

Column types: `string`, `number`, `boolean`, `date`, `json`.

Tables are auto-created during `n8n_sync.py sync` or manually via `n8n_sync.py sync-tables`.

---

## Telegram Node — Inline Keyboard

The `n8n-nodes-base.telegram` node supports inline keyboards via `replyMarkup: "inlineKeyboard"`. Use `callback_data` on buttons for bot callback queries.

### Send Message with Inline Buttons

```json
{
  "id": "notify-buttons-001",
  "name": "Send Telegram (Buttons)",
  "type": "n8n-nodes-base.telegram",
  "position": [880, 0],
  "parameters": {
    "chatId": "={{ $env.TELEGRAM_CHAT_ID }}",
    "text": "={{ $json.message_text }}",
    "replyMarkup": "inlineKeyboard",
    "inlineKeyboard": {
      "rows": [
        {
          "row": {
            "buttons": [
              {
                "text": "\u2705 Approve",
                "additionalFields": {
                  "callback_data": "={{ 'prefix:' + $json.row_id + ':a' }}"
                }
              },
              {
                "text": "\u274c Reject",
                "additionalFields": {
                  "callback_data": "={{ 'prefix:' + $json.row_id + ':r' }}"
                }
              }
            ]
          }
        }
      ]
    },
    "additionalFields": {
      "appendAttribution": false
    }
  },
  "typeVersion": 1.2,
  "credentials": {}
}
```

### Send Message (Plain, no buttons)

```json
{
  "id": "notify-plain-001",
  "name": "Send Telegram (Plain)",
  "type": "n8n-nodes-base.telegram",
  "position": [880, 0],
  "parameters": {
    "chatId": "={{ $env.TELEGRAM_CHAT_ID }}",
    "text": "={{ $json.message_text }}",
    "additionalFields": {
      "appendAttribution": false
    }
  },
  "typeVersion": 1.2,
  "credentials": {}
}
```

### Design Notes

- `callback_data` has a 64-byte Telegram limit. Use short prefixes: `ab:123:a` not `airbnb_messages:123:approve`.
- Telegram credentials are resolved by `n8n_sync.py` from `credentials: {}`.
- Split into separate Buttons/Plain nodes when only some paths need buttons — cleaner than conditional `replyMarkup`.
