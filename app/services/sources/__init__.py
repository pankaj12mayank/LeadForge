from __future__ import annotations

from app.services.provider_vault import (
    ProviderSnapshot, PUBLIC_DIRECTORY_KEYS, resolve_provider, resolve_provider_map,
)
from app.services.sources import registry
from app.services.sources.apollo import ApolloSource
from app.services.sources.base import Source
from app.services.sources.custom import CustomRESTSource
from app.services.sources.open_directories import GLEIFDirectorySource, OverpassDirectorySource
from app.services.sources.places import PlacesSource
from app.services.sources.public_directory import PublicDirectorySource, WikidataDirectorySource
from app.services.sources.websearch import WebSearchSource

# Feature key -> (provider policy key, source factory)
_PUBLIC_SOURCE_FACTORIES = {
    "openstreetmap": ("openstreetmap", PublicDirectorySource),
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


def get_sources(
    features: dict,
    providers: dict[str, ProviderSnapshot] | None = None,
    *,
    region: str | None = None,
    client=None,
) -> list[Source]:
    """Build policy-checked sources from plan features and vault credentials.

    `.env` fallback is applied by `resolve_provider_map`, so disabled vault rows
    stay off. Built-in and custom sources are filtered by commercial-use and
    region policy before they can enter a sourcing job.
    """
    providers = providers if providers is not None else resolve_provider_map(None)
    allowed = set(features.get("sources", ["apollo", "websearch"]))
    candidates: list[tuple[str, Source]] = []

    def usable(key: str) -> ProviderSnapshot | None:
        snapshot = providers.get(key)
        return snapshot if snapshot and snapshot.enabled and snapshot.configured else None

    def add(policy_key: str, source: Source, snapshot: ProviderSnapshot | None = None) -> None:
        policy = registry.policy_for(policy_key, snapshot)
        if not policy.commercial_use_ok or not registry.allows_region(policy, region):
            return
        source.policy = policy.as_dict()  # type: ignore[attr-defined]
        candidates.append((policy_key, source))

    apollo = usable("apollo")
    if "apollo" in allowed and apollo:
        add("apollo", ApolloSource(
            apollo.api_key,
            apollo.base_url or "https://api.apollo.io",
        ), apollo)

    if "websearch" in allowed:
        tavily = usable("tavily")
        serper = usable("serper")
        add("websearch", WebSearchSource(
            tavily.api_key if tavily else None,
            serper.api_key if serper else None,
        ))

    if "places" in allowed:
        places = usable("google_places")
        if places:
            add("google_places", PlacesSource(places.api_key), places)

    for key in PUBLIC_DIRECTORY_KEYS:
        snapshot = providers.get(key) or resolve_provider(None, key)
        if not (snapshot.enabled and snapshot.is_public):
            continue
        policy_key, factory = _PUBLIC_SOURCE_FACTORIES[key]
        add(policy_key, factory(snapshot.base_url or _PUBLIC_DEFAULT_URLS[key]), snapshot)

    builtin_keys = {"apollo", "tavily", "serper", "google_places", "hunter", "skrapp", *PUBLIC_DIRECTORY_KEYS}
    for key, snapshot in providers.items():
        if key in builtin_keys:
            continue
        if snapshot.kind not in {"source", "custom", "directory", "lead"}:
            continue
        if snapshot.enabled and snapshot.configured and snapshot.base_url:
            add(key, CustomRESTSource(snapshot), snapshot)

    candidates.sort(key=lambda item: registry.source_rank(item[0], region))
    return [source for _, source in candidates]
