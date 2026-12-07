"""Inline tool declarations for the live session (moved out of main.py unchanged)."""

TOOL_DECLARATIONS = [
    # ── Inline tools ─────────────────────────────────────────────────────────
    # These stay here (rather than in an actions/*.py TOOL dict) because their
    # handling is woven into live-session state — vision capture/injection,
    # camera stream, memory writes, the monitor engine, and shutdown. All other
    # tools live in their own action file and are auto-discovered by
    # core.action_loader (see JarvisLive.__init__).
    {
        "name": "skill_read",
        "description": (
            "Reads a SKILL.md skill's instructions, or one file bundled with it. "
            "Your prompt's [SKILLS] block lists every installed skill by name and "
            "description. When a task matches a skill's description, call this "
            "BEFORE starting and follow its instructions — skills carry the "
            "step-by-step procedures for recurring tasks. "
            "Call with just 'name' to load the instructions. "
            "Add 'path' (relative, e.g. 'references/details.md') to open a file "
            "the instructions point at. This tool only reads; bundled scripts are "
            "run through your shell tool."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {
                    "type": "STRING",
                    "description": "Skill name exactly as listed in [SKILLS] (folder name)",
                },
                "path": {
                    "type": "STRING",
                    "description": "Optional file inside the skill folder, e.g. 'references/x.md'",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "skill_manage",
        "description": (
            "Propose, approve, roll back, inspect reliability, record feedback, or list SKILL.md skills. "
            "CREATE when a task needed 5+ tool calls or careful sequencing and will "
            "plausibly happen again: ask the user in ONE short line first, unless "
            "they already told you to save it ('remember how you…'). "
            "UPDATE when a skill you followed was wrong, stale or incomplete — "
            "supply the full corrected body; fixing a skill you found lacking is "
            "your job, not a complaint to report. "
            "FEEDBACK after you followed a skill: verified=true/false by the real "
            "outcome plus a one-line lesson; lessons show under the skill next time. "
            "CREATE_LIVE when the USER asks for a skill that does not exist (or says "
            "'create/make a skill for X'): after interviewing them, write it active and "
            "private at once, no approval step. DELETE removes a user-created skill. "
            "LIST to show what is installed. "
            "name = lowercase-with-hyphens folder name; description = what it does "
            "AND when to use it (the trigger); body = markdown with Instructions, "
            "Pitfalls and Verification sections. One-offs never become skills."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "create | create_live | update | delete | approve | rollback | reliability | feedback | list",
                },
                "name": {
                    "type": "STRING",
                    "description": "Skill (folder) name, lowercase-with-hyphens",
                },
                "description": {
                    "type": "STRING",
                    "description": "create/update: trigger line — what it does and when to use it",
                },
                "body": {
                    "type": "STRING",
                    "description": "create/update: full SKILL.md body (Instructions, Pitfalls, Verification)",
                },
                "backup": {
                    "type": "STRING",
                    "description": "rollback: exact backup path returned by a prior approval",
                },
                "verified": {
                    "type": "BOOLEAN",
                    "description": "feedback: true only if the task's real outcome was confirmed after following the skill",
                },
                "lesson": {
                    "type": "STRING",
                    "description": "feedback: one short sentence on what to do differently or watch for next time",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "system_status",
        "description": (
            "Returns real-time system metrics: CPU usage, RAM, GPU load, CPU temperature, "
            "uptime, and process count. Use when the user asks about computer performance, "
            "temperature, memory, or resource usage."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Captures the screen or webcam image and lets you analyze it. "
            "MUST be called when user asks what is on screen, what you see, "
            "look at camera, analyze my screen, etc. "
            "You have NO visual ability without this tool. "
            "After the image is captured it is sent directly to you — describe what you see and answer the user's question. "
            "When using camera: the live view stays open until user says close it or calls close_camera."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' for display, 'camera' for webcam, 'region' for a cropped bounding box. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"},
                "region": {"type": "OBJECT", "description": "Optional bounding box {x,y,w,h} in screen pixels for region capture.", "properties": {"x": {"type": "NUMBER"}, "y": {"type": "NUMBER"}, "w": {"type": "NUMBER"}, "h": {"type": "NUMBER"}}},
                "x": {"type": "NUMBER", "description": "Region left (alt to region object)"},
                "y": {"type": "NUMBER", "description": "Region top"},
                "w": {"type": "NUMBER", "description": "Region width"},
                "h": {"type": "NUMBER", "description": "Region height"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "close_camera",
        "description": (
            "Closes the live camera view shown on screen. "
            "Call when the user says (in ANY language): close camera, stop camera, "
            "turn off camera, that's creepy, etc."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []}
    },
    {
        "name": "manage_monitor",
        "description": (
            "Add, remove, or list background monitoring topics. "
            "JARVIS checks these topics once a day and alerts the user when there is a new development. "
            "Use 'add' when the user says 'monitor X', 'track X', 'follow X'. "
            "Use 'remove' when the user says 'stop monitoring X'. "
            "Use 'list' when the user asks what is being monitored. "
            "Do NOT add crypto, financial, or trading topics."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type":        "STRING",
                    "description": "add | remove | list",
                },
                "topic": {
                    "type":        "STRING",
                    "description": "Topic to monitor or stop monitoring (e.g. 'space exploration', 'AI news')",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "heartbeat_ok",
        "description": (
            "The user is happy with the current proactive / heartbeat state. "
            "Call this when the user says 'heartbeat ok', 'stop suggesting', "
            "'quiet for a while', or otherwise asks JARVIS to pause proactive "
            "suggestions. Suggestions stay paused for 30 minutes unless the "
            "user asks again; urgent act-level items can still break through. "
            "This does NOT disable system alerts or background monitoring."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "minutes": {
                    "type": "INTEGER",
                    "description": "How many minutes to pause suggestions (default 30)",
                },
            },
            "required": [],
        },
    },
    {
        "name": "screen_memory_search",
        "description": (
            "Search JARVIS's screen memory — full-text search over OCR text and "
            "accessibility trees captured from your screen. Use when the user asks "
            "about something they saw earlier ('what was that article I was reading', "
            "'find the error message from before', 'what was on my screen at 3pm'). "
            "Leave query empty for the most recent captures."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": "Text to search for in screen captures",
                },
                "limit": {
                    "type": "INTEGER",
                    "description": "Maximum results to return (default 10)",
                },
            },
            "required": [],
        },
    },
    {
        "name": "set_language",
        "description": (
            "Set or switch the conversation language. Gemini 3.8 Live natively "
            "supports mid-turn switching across 97 languages — the model detects "
            "the user's language and responds in it automatically. Call this to "
            "explicitly set a language preference (stored in memory for future "
            "sessions) or when the user asks to switch languages. Pass a language "
            "name or code (e.g. 'Turkish', 'tr', 'Spanish', 'es', 'Arabic', 'ar') "
            "or 'auto' for automatic detection."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "language": {
                    "type": "STRING",
                    "description": "Language name, code, or 'auto' for auto-detect",
                },
            },
            "required": ["language"],
        },
    },
    {
        "name": "multi_channel",
        "description": (
            "Multi-channel messaging gateway — send/receive across WhatsApp, "
            "Telegram, Discord, Slack, iMessage and desktop apps. "
            "Actions: 'send' (send via a channel), 'channels' (list registered "
            "channels), 'webhook' (get inbound webhook URL), 'broadcast' (send "
            "to all enabled channels). "
            "Channel IDs: 'desktop' (opens WhatsApp/Telegram desktop app), "
            "'telegram' (Telegram bot). Configure channel webhooks to receive "
            "inbound messages."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "send | channels | webhook | broadcast",
                },
                "channel": {
                    "type": "STRING",
                    "description": "Channel ID (desktop, telegram, ...)",
                },
                "text": {
                    "type": "STRING",
                    "description": "Message text to send",
                },
                "recipient": {
                    "type": "STRING",
                    "description": "Recipient (phone, chat_id, username, ...)",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "subagent",
        "description": (
            "Delegate complex multi-step tasks to a subagent. Use subagent when "
            "a task needs 5+ sequential steps, careful planning, or independent "
            "verification. Actions: 'spawn' (create a subagent with a goal and "
            "optional tool whitelist), 'list' (show all subagents), 'status' "
            "(check a subagent's progress), 'result' (get a completed "
            "subagent's output), 'cancel' (stop a subagent), 'remove' "
            "(delete a finished subagent). The parent (JARVIS) executes all "
            "tools — the subagent provides structure, goal tracking, and "
            "result isolation."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "spawn | list | status | result | cancel | remove",
                },
                "agent_id": {
                    "type": "STRING",
                    "description": "Subagent ID (from spawn) — required for status/result/cancel/remove",
                },
                "goal": {
                    "type": "STRING",
                    "description": "spawn: the goal/task for the subagent",
                },
                "tools": {
                    "type": "ARRAY",
                    "items": {"type": "STRING"},
                    "description": "spawn: optional whitelist of tool names the subagent may use",
                },
                "max_steps": {
                    "type": "INTEGER",
                    "description": "spawn: maximum steps before auto-complete (default 10)",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "gws_pack",
        "description": (
            "Google Workspace automation via computer_use (Set-of-Mark visual "
            "grounding). Automates Gmail, Google Docs, Google Drive, Google "
            "Calendar through their web UIs — no API keys, no OAuth. Actions: "
            "'gmail_send' (to, subject, body), 'gmail_search' (query), "
            "'docs_create' (title), 'docs_write' (content), 'drive_upload' "
            "(file_path), 'calendar_add' (title, when, description), "
            "'gws_open' (app: gmail|docs|drive|calendar), 'workflow' (name: "
            "send_meeting_notes|save_research_to_drive|schedule_meeting). "
            "Each action captures the screen, detects clickable elements by ID, "
            "and interacts with them. Falls back to human-readable SOPs when "
            "visual grounding is unavailable."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "gmail_send | gmail_search | docs_create | docs_write | drive_upload | calendar_add | gws_open | workflow",
                },
                "to": {
                    "type": "STRING",
                    "description": "gmail_send: recipient email address",
                },
                "subject": {
                    "type": "STRING",
                    "description": "gmail_send: email subject",
                },
                "body": {
                    "type": "STRING",
                    "description": "gmail_send: email body / docs_write: content",
                },
                "query": {
                    "type": "STRING",
                    "description": "gmail_search: Gmail search query",
                },
                "title": {
                    "type": "STRING",
                    "description": "docs_create: document title / calendar_add: event title",
                },
                "content": {
                    "type": "STRING",
                    "description": "docs_write: text to write into the document",
                },
                "file_path": {
                    "type": "STRING",
                    "description": "drive_upload: path to file to upload",
                },
                "when": {
                    "type": "STRING",
                    "description": "calendar_add: event time (e.g. 'tomorrow 3pm')",
                },
                "description": {
                    "type": "STRING",
                    "description": "calendar_add: event description",
                },
                "app": {
                    "type": "STRING",
                    "description": "gws_open: gmail | docs | drive | calendar",
                },
                "name": {
                    "type": "STRING",
                    "description": "workflow: send_meeting_notes | save_research_to_drive | schedule_meeting",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "shutdown_jarvis",
        "description": (
            "Shuts down the assistant completely. "
            "Call this when the user expresses intent to end the conversation, "
            "close the assistant, say goodbye, or stop Jarvis. "
            "The user can say this in ANY language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this when the user explicitly asks you to remember a personal fact. "
            "When adaptive learning is enabled, it may also save stable facts such as name, city, "
            "preferences, relationships, or active projects, but never guesses, transient moods, "
            "weather, reminders, searches, or one-time commands. Preserve names and values in the "
            "user's own language; do not translate them. Do not announce background saves."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity — name, age, birthday, city, job, language, nationality | "
                        "preferences — favorite food/color/music/film/game/sport, hobbies | "
                        "projects — active projects, goals, things being built | "
                        "relationships — friends, family, partner, colleagues | "
                        "wishes — future plans, things to buy, travel dreams | "
                        "notes — habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise factual value, preserving the user's language and spelling"},
                "explicit": {"type": "BOOLEAN", "description": "True only when the user directly asked JARVIS to remember/save this fact"},
            },
            "required": ["category", "key", "value", "explicit"]
        }
    },
    {
        "name": "recall_memory",
        "description": (
            "Look up a fact you have stored about the user but which is NOT in "
            "the memory block of your system prompt. "
            "The prompt lists the keys it did not have room for under "
            "'[ALSO REMEMBERED]' — if the user asks about anything named there, "
            "call this FIRST. "
            "Also call it before saying you do not know something personal, and "
            "when the user asks what you remember about them (leave query empty "
            "for everything). "
            "This is a local file search: it is instant and costs nothing."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": (
                        "Keyword to search for — a name, a topic, a category "
                        "(e.g. 'ayse', 'coffee', 'projects'). "
                        "Leave empty to list everything stored."
                    ),
                },
            },
            "required": [],
        },
    },
    {
        "name": "undo",
        "description": (
            "Reverse the last change YOU made to this computer — a file you "
            "moved, renamed, created or wrote, or a setting you changed such as "
            "volume, brightness, dark mode or WiFi. "
            "Call this whenever the user says undo, revert, take it back, put it "
            "back, cancel that, or tells you that you did the wrong thing, in ANY "
            "language. "
            "Use action='list' when they ask what can be undone. "
            "This only covers your own actions — it is not the Ctrl+Z of whatever "
            "application is on screen (that is computer_settings with action 'undo')."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "undo (default) — reverse the last change | list — show what can be undone",
                },
            },
            "required": [],
        },
    },
]
