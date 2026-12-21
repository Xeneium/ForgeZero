"""Lazy, fail-closed Groq model factory using Pydantic AI."""

import groq
import httpx
from pydantic_ai.models import Model
from pydantic_ai.models.groq import GroqModel
from pydantic_ai.providers.groq import GroqProvider

from forgezero.inference.config import GroqInferenceConfig, validate_inference_config


class GroqModelFactory:
    """Lazily constructs and reuses a GroqModel backed by AsyncGroq and httpx.AsyncClient."""

    def __init__(
        self,
        config: GroqInferenceConfig,
        *,
        model_override: Model | None = None,
    ) -> None:
        validate_inference_config(config)
        self.config = config
        self._model_override = model_override
        self._http_client: httpx.AsyncClient | None = None
        self._groq_client: groq.AsyncGroq | None = None
        self._model: Model | None = None

    def get_model(self) -> Model:
        """Return the lazily initialized GroqModel (or injected test model)."""
        if self._model_override is not None:
            return self._model_override

        if self._model is None:
            validate_inference_config(self.config)
            self._http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.request_timeout_seconds),
                verify=True,
                follow_redirects=False,
            )
            # Disable SDK internal retries so InferenceGateway controls retry/budget policy.
            self._groq_client = groq.AsyncGroq(
                api_key=self.config.api_key.get_secret_value(),
                base_url=self.config.api_base_url,
                http_client=self._http_client,
                max_retries=0,
            )
            provider = GroqProvider(groq_client=self._groq_client)
            self._model = GroqModel(self.config.model, provider=provider)
        return self._model

    async def aclose(self) -> None:
        """Gracefully close underlying Groq and HTTPX async clients."""
        if self._groq_client is not None:
            await self._groq_client.close()
            self._groq_client = None
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None
        self._model = None
