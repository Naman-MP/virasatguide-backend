"""Keys for saved monument stories."""

import hashlib
import json
from virasatguide_ai_agent.providers import generation_config


def story_key_for(monument: dict) -> str:
    """Match the story to its monument details and provider/model configuration."""
    config = generation_config()
    context = json.dumps(monument, sort_keys=True, ensure_ascii=False)
    identity = f"v3|vultr|{json.dumps(config, sort_keys=True)}|{context}"
    return hashlib.sha256(identity.encode()).hexdigest()
