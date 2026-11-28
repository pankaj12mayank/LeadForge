from __future__ import annotations

from app.services.provider_vault import (
    ProviderSnapshot, PUBLIC_DIRECTORY_KEYS, resolve_provider, resolve_provider_map,
)
from app.services.sources.apollo import ApolloSource
from app.services.sources.base import Source
from app.services.sources.custom import CustomRESTSource
from app.services.sources.open_directories import GLEIFDirectorySource, OverpassDirectorySource
from app.services.sources.places import PlacesSource
from app.services.sources.public_directory import PublicDirectorySource, WikidataDirectorySource
from app.services.sources.websearch import WebSearchSource

_PUBLIC_SOURCE_FACTORIES = {
    "openstreetmap": ("public_directory", PublicDirectorySource),
    "overpass": ("overpass", OverpassDirectorySource),
    "wikidata": ("wikidata", WikidataDirectorySource),
    "gleif": ("gleif", GLEIFDirectorySource),
}
_PUBLIC_DEFAULT_URLS = {
    "openstreetmap": "https://nominatim.openstreetmap.org",
    "overpass": "https://overpass-api.de/api",
    "wikidata": "https://query.wikidata.org",
    "gleif": "https://api.gleif.org/api/v1",
}


def get_sources(features: dict, providers: dict[str, ProviderSnapshot] | None = None) -> list[Source]:
    """Build sources from plan features and resolved vault credentials.

    `resolve_provider_map` applies the `.env` fallback, so sources never read
    environment keys directly and disabled vault rows stay off. Free public
    directories are always included unless an admin disables them in the vault.
    """
    providers = providers if providers is not None else resolve_provider_map(None)
    allowed = set(features.get("sources", ["apollo", "websearch"]))

    def usable(key: str) -> ProviderSnapshot | None:
        snapshot = providers.get(key)
        return snapshot if snapshot and snapshot.enabled and snapshot.configured else None

    sources: list[Source] = []
    apollo = usable("apollo")
    if "apollo" in allowed and apollo:
        sources.append(ApolloSource(
            apollo.api_key,
            apollo.base_url or "https://api.apollo.io",
        ))

    if "websearch" in allowed:
        tavily = usable("tavily")
        serper = usable("serper")
        sources.append(WebSearchSource(
            tavily.api_key if tavily else None,
            serper.api_key if serper else None,
        ))

    if "places" in allowed:
        places = usable("google_places")
        if places:
            sources.append(PlacesSource(places.api_key))

    for key in PUBLIC_DIRECTORY_KEYS:
        snapshot = providers.get(key) or resolve_provider(None, key)
        if not (snapshot.enabled and snapshot.is_public):
            continue
        _, factory = _PUBLIC_SOURCE_FACTORIES[key]
        sources.append(factory(snapshot.base_url or _PUBLIC_DEFAULT_URLS[key]))

    builtin_keys = {"apollo", "tavily", "serper", "google_places", "hunter", "skrapp", *PUBLIC_DIRECTORY_KEYS}
    for key, snapshot in providers.items():
        if key in builtin_keys:
            continue
        if snapshot.kind not in {"source", "custom", "directory", "lead"}:
            continue
        if snapshot.enabled and snapshot.configured and snapshot.base_url:
            sources.append(CustomRESTSource(snapshot))

    return sources
