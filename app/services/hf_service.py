# app/services/hf_service.py
"""Appel du modèle Hugging Face via l'API en ligne (aucun téléchargement local)."""
import logging
from typing import Optional

import httpx
from fastapi import HTTPException

from app.core.config import HF_MODEL, HF_TOKEN, AI_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

HF_API_URL = "https://router.huggingface.co/v1/chat/completions"

def infer_hf(
    prompt: str,
    language: Optional[str] = "fr",
    metrics_summary: str = "",
    history: Optional[list] = None,
) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        raise HTTPException(status_code=400, detail="Le prompt ne peut pas être vide.")

    if not HF_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="HF_TOKEN manquant : ajoutez votre token Hugging Face dans .env",
        )

    system_prompt = (
        "Tu es Nexa, l'assistant intelligent officiel de NexaERP Cloud. "
        "Tu réponds de façon professionnelle et concise, dans la langue demandée : "
        f"{language}. Utilise uniquement les données ERP fournies pour les chiffres ; "
        "n'invente jamais de donnée."
    )

    messages = [{"role": "system", "content": system_prompt}]
    for message in (history or [])[-12:]:
        role = message.get("role")
        content = message.get("content", "")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            messages.append({"role": role, "content": content[:4000]})

    user_content = prompt
    if metrics_summary:
        user_content += f"\n\nDONNÉES ERP DISPONIBLES :\n{metrics_summary}"
    messages.append({"role": "user", "content": user_content})

    try:
        response = httpx.post(
            HF_API_URL,
            headers={
                "Authorization": f"Bearer {HF_TOKEN}",
                "Content-Type": "application/json",
            },
            json={
                "model": HF_MODEL,
                "messages": messages,
                "temperature": 0.3,
                "max_tokens": 500,
            },
            timeout=AI_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
        content = (
            payload.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
        )
        if isinstance(content, str) and content.strip():
            return content.strip()
        raise HTTPException(status_code=502, detail="Le modèle HF n'a retourné aucun texte.")
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Le modèle HF met trop de temps à répondre.")
    except httpx.HTTPStatusError as exc:
        logger.error("Erreur HF API | HTTP=%s | %s", exc.response.status_code, exc.response.text[:500])
        raise HTTPException(status_code=502, detail="Erreur du fournisseur IA Hugging Face.")
    except httpx.RequestError as exc:
        logger.error("Connexion HF impossible : %s", exc)
        raise HTTPException(status_code=502, detail="Impossible de contacter Hugging Face.")