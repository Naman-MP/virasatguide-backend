"""Turn a saved monument story into MP3 audio with Vultr."""

from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pymongo.errors import PyMongoError

from virasatguide_ai_agent import StoryResult
from virasatguide_ai_agent.providers import VULTR_API_BASE, VULTR_KEY_NAME, vultr_api_key
from virasatguide_backend.data.database import get_database
from virasatguide_backend.data.monuments import get_monument
from virasatguide_backend.data.stories import story_key_for
from virasatguide_backend.routes.auth import get_current_user

router = APIRouter(prefix="/api/v1/monuments", tags=["Audio"])
VULTR_TTS_MODEL = "qwen3-tts-12hz-1.7b"
VULTR_TTS_VOICE = "aiden"
MAX_TTS_CHARACTERS = 6000


@router.post(
    "/{monument_id}/audio",
    response_class=Response,
    responses={
        200: {
            "description": "MP3 narration",
            "content": {"audio/mpeg": {"schema": {"type": "string", "format": "binary"}}},
        },
        401: {"description": "Sign in required."},
        404: {"description": "Monument or saved story not found. Generate the story first."},
        502: {"description": "Vultr rejected the request or returned invalid audio."},
        503: {"description": "Database or Vultr configuration is unavailable."},
        504: {"description": "Vultr timed out."},
    },
)
async def create_monument_audio(
    monument_id: Annotated[int, Path(ge=1)],
    database=Depends(get_database),
    _user=Depends(get_current_user),
) -> Response:
    """Synthesize a cached monument story with Vultr and return validated MP3 bytes."""
    try:
        monument = await get_monument(database, monument_id)
        if monument is None:
            raise HTTPException(404, "Monument not found")
        saved = await database.tour_stories.find_one({"story_key": story_key_for(monument)})
    except PyMongoError as exc:
        raise HTTPException(503, "Story storage is unavailable") from exc
    if saved is None:
        raise HTTPException(404, "Generate the monument story first")

    story = StoryResult.model_validate(saved["result"]).story
    api_key = vultr_api_key()
    if not api_key:
        raise HTTPException(503, f"Set {VULTR_KEY_NAME} to enable audio")
    if len(story) > MAX_TTS_CHARACTERS:
        raise HTTPException(502, "The saved story exceeds Vultr's speech input limit")

    body = {"model": VULTR_TTS_MODEL, "voice": VULTR_TTS_VOICE, "input": story, "response_format": "mp3"}
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            result = await client.post(
                f"{VULTR_API_BASE}/audio/speech",
                headers={"Authorization": f"Bearer {api_key}"},
                json=body,
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Vultr timed out") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Vultr is unavailable") from exc
    mp3_header = result.content.startswith(b"ID3") or (
        len(result.content) >= 2 and result.content[0] == 0xFF
        and result.content[1] & 0xE0 == 0xE0
    )
    if result.status_code != 200 or not mp3_header:
        raise HTTPException(502, "Vultr could not generate MP3 audio")

    return Response(
        content=result.content,
        media_type="audio/mpeg",
        headers={"Content-Disposition": f'inline; filename="monument-{monument_id}.mp3"',
                 "Cache-Control": "private, no-store"},
    )
