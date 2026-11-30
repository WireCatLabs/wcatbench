"""memory-r2: a realistic Russian work archive for the memory benchmark's second round.

Claude plans the world (people, projects, chats, dated decisions, the key bank with evidence and traps), a script
expands the plan into thread specs, Codex writes every record from those specs, evidence and noise from one prompt,
and a script exports the corpus the harness reads. Scripts fill dates, times, amounts, phone numbers, addresses and
ids only. Design: wcat-bench2/DESIGN.md, section 4.
"""

SEED = 20261201

# Records per kind at each size (design 4.2; owner's ruling 2026-11-30: 1x = 1,500).
COUNTS = {
    "1x": {
        "message": 708,
        "mail": 477,
        "calendar": 40,
        "call": 30,
        "document": 40,
        "note": 40,
        "transcript": 40,
        "video": 25,
        "task": 40,
        "payment": 60,
    },
}

# Messenger and mail mixes (owner's distribution, Shareable section; mail split 40/60 until NEED-162 is measured).
MESSENGER = {"tg_group": 537, "tg_channel": 95, "tg_dialog": 48, "whatsapp": 18, "max": 10}
MAIL_HUMAN_SHARE = 0.4
