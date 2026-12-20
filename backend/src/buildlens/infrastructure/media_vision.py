"""Send a single, previously authorized image request through the native outbound gate."""

import base64
from uuid import UUID, uuid4

from buildlens.application.outbound_gate import CanonicalOutbound, OutboundGate
from buildlens.application.tools import ToolError


def generate(request: UUID, model: str, api_key: str, prompt: str, image: bytes | None) -> str:
    try:
        from openai import OpenAI

        parts = [dict(type="input_text", text=prompt)]
        if image:
            parts.append(
                dict(
                    type="input_image",
                    image_url="data:image/png;base64," + base64.b64encode(image).decode(),
                )
            )
        canonical = CanonicalOutbound(
            "openai",
            model,
            dict(input=[dict(role="user", content=parts)]),
            dict(max_output_tokens=1024, store=False),
        )
        ticket = OutboundGate(request, uuid4()).mint(request, canonical.digest)
        with OpenAI(
            api_key=api_key,
            base_url="https://api.openai.com/v1",
            max_retries=0,
            timeout=30,
        ) as client:
            ticket.redeem(canonical)
            response = client.responses.create(model=model, **canonical.body, **canonical.settings)
            return str(response.output_text)
    except Exception:
        raise ToolError("MEDIA_PROVIDER_UNAVAILABLE", "failed") from None
