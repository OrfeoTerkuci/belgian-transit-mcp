"""The De Lijn Open Data API. So far only what it takes to test a key."""

import httpx
from pydantic import BaseModel, Field, SecretStr, ValidationError

from trains_mcp.config import DELIJN_KEY_HEADER, DELIJN_SEARCH_URL
from trains_mcp.errors import ConfigError, UpstreamError
from trains_mcp.upstream.client import UpstreamClient


class DeLijn:
    def __init__(self, client: UpstreamClient) -> None:
        self._client = client

    async def aclose(self) -> None:
        await self._client.aclose()

    async def count_stops(self, name: str) -> int:
        """How many stops match a name. One small request, so it also serves to test the key."""
        response = await self._client.get(f"/zoek/haltes/{name}", {"maxAantalHits": 1})
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise ConfigError("De Lijn rejected the API key.")
        if not response.is_success:
            raise UpstreamError(
                f"De Lijn returned HTTP {response.status_code}.", response.status_code
            )
        try:
            return _StopHits.model_validate_json(response.content).total
        except ValidationError as exc:
            raise UpstreamError(
                "De Lijn sent a response in an unexpected shape. Its API may have changed."
            ) from exc


class _StopHits(BaseModel):
    total: int = Field(alias="aantalHits")


def build_delijn(key: SecretStr) -> DeLijn:
    value = key.get_secret_value()
    # httpx refuses other characters in a header, with an exception that can quote the key.
    if not (value.isascii() and value.isprintable()) or " " in value:
        raise ConfigError("The De Lijn API key contains characters that a key can't have.")
    client = UpstreamClient(
        "De Lijn",
        base_url=DELIJN_SEARCH_URL,
        headers={DELIJN_KEY_HEADER: value},
        # httpx would send the key along to whatever host a redirect points to.
        follow_redirects=False,
    )
    return DeLijn(client)
