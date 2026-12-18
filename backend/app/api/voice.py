"""Voice input: a short-lived OpenAI realtime transcription session for the mic button.

The browser asks for a client secret (POST /api/voice/session, signed in), then opens
wss://api.openai.com/v1/realtime?intent=transcription with it and streams 24 kHz PCM from the microphone. Words come
back live as `conversation.item.input_audio_transcription.delta` events; after the browser commits the audio, the final
text arrives as `...completed`. The API key stays here; the secret only opens a connection for a minute."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from openai import APIConnectionError, APIStatusError, AsyncOpenAI

from app import audit
from app.config import get_settings
from app.scope import Scope, resolve_scope

router = APIRouter(prefix="/api/voice")

SECRET_TTL_S = 60          # enough to open the connection; the session itself carries on after that
# Guides the spelling of the domain's words, and asks for digits so "batch 3872" reaches the router as a number.
PROMPT = ("Questions about vendor master data SOPs and change request batches. Write numbers as digits, e.g. "
          "batch 3872, ₹50 lakh, 15 days. Terms: SOP, MDM, HOD, GST, GSTIN, PAN, IFSC, MSME, SLA, Aadhaar, "
          "penny drop, send back, validator, uploader, Procurement Head, Finance Controller.")


@router.post("/session")
async def session(scope: Scope = Depends(resolve_scope)):
    s = get_settings()
    key = s.voice_key
    if not key:
        raise HTTPException(503, "Voice input is not configured (no OpenAI API key).")
    langs = [x.strip() for x in s.voice_languages.split(",") if x.strip()]
    transcription = {"model": s.voice_model, "prompt": PROMPT}
    if langs:
        transcription["languages"] = langs
    body = {
        "expires_after": {"anchor": "created_at", "seconds": SECRET_TTL_S},
        "session": {"type": "transcription", "audio": {"input": {
            "format": {"type": "audio/pcm", "rate": 24000},
            "transcription": transcription,
            "noise_reduction": None if s.voice_noise_reduction == "off" else {"type": s.voice_noise_reduction},
            "turn_detection": None,        # the user decides when they are done (mic button), not a silence detector
        }}},
    }
    # the OpenAI SDK's own HTTP client: it gets through the corporate TLS proxy where a plain httpx client fails
    client = AsyncOpenAI(api_key=key, max_retries=1, timeout=10)
    try:
        d = await client.post("/realtime/client_secrets", cast_to=object, body=body)
    except APIStatusError as e:
        audit.write("voice_session", user=scope.email, ok=False, status=e.status_code, error=str(e.message)[:200])
        raise HTTPException(502, "The speech service refused the session.") from e
    except APIConnectionError as e:
        audit.write("voice_session", user=scope.email, ok=False, error=type(e).__name__)
        raise HTTPException(502, "Couldn't reach the speech service.") from e
    finally:
        await client.close()
    audit.write("voice_session", user=scope.email, ok=True, model=s.voice_model)
    return JSONResponse({"client_secret": d["value"], "expires_at": d.get("expires_at"), "model": s.voice_model},
                        headers={"cache-control": "no-store"})
