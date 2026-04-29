"""
Lightweight user-agent device classifier.
In production, use a library like device_detector or ua-parser.
"""

import re

BOT_PATTERNS = re.compile(
    r"(bot|crawl|spider|slurp|mediapartners|Google-InspectionTool)",
    re.IGNORECASE
)
MOBILE_PATTERNS = re.compile(
    r"(Android|iPhone|iPad|iPod|Windows Phone|BlackBerry|Mobile)",
    re.IGNORECASE
)
TABLET_PATTERNS = re.compile(r"(iPad|Tablet|tablet)", re.IGNORECASE)


def parse_device_type(user_agent: str) -> str:
    if not user_agent:
        return "unknown"
    if BOT_PATTERNS.search(user_agent):
        return "bot"
    if TABLET_PATTERNS.search(user_agent):
        return "tablet"
    if MOBILE_PATTERNS.search(user_agent):
        return "mobile"
    return "desktop"
