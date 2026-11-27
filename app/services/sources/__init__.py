from __future__ import annotations

from app.services.provider_vault import ProviderSnapshot, resolve_provider_map
from app.services.sources.apollo import ApolloSource
from app.services.sources.base import Source
from app.services.sources.places import PlacesSource
from app.services.sources.public_directory import PublicDirectorySource, WikidataDirectorySource
from app.services.sources.websearch import WebSearchSource


def get_sources(features: dict, providers: dict[str, ProviderSnapshot] | None = None) -> list[Source]:
    """Build sources from plan features and resolved vault credentials.

    `resolve_provider_map` already applies the `.env` fallback, so sources
    never read environment keys directly and disabled vault rows stay off.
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

    # Free, no-key directories are always available unless an admin disables
    # them in the provider vault.
    osm = providers.get("openstreetmap")
    if osm and osm.enabled and osm.is_public:
        sources.append(PublicDirectorySource(osm.base_url or "https://nominatim.openstreetmap.org"))

    wikidata = providers.get("wikidata")
    if wikidata and wikidata.enabled and wikidata.is_public:
        sources.append(WikidataDirectorySource(wikidata.base_url or "https://query.wikidata.org"))

    return sources
