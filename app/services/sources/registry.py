"""Source policy registry for commercial use, PII, region and retention."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from app.services.provider_vault import ProviderSnapshot


@dataclass(frozen=True)
class SourcePolicy:
    key: str
    commercial_use_ok: bool = True
    pii_classes: tuple[str, ...] = ("business_contact",)
    supported_regions: tuple[str, ...] = ("global",)
    retention_days: int = 180
    requires_key: bool = False
    cost_class: str = "free"

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["pii_classes"] = list(self.pii_classes)
        data["supported_regions"] = list(self.supported_regions)
        return data


BUILTIN_POLICIES: dict[str, SourcePolicy] = {
    "apollo": SourcePolicy(
        "apollo", True, ("email", "phone", "linkedin", "name"), ("global",), 180, True, "paid"
    ),
    "tavily": SourcePolicy("tavily", True, ("name", "url"), ("global",), 90, True, "paid"),
    "serper": SourcePolicy("serper", True, ("name", "url"), ("global",), 90, True, "paid"),
    "google_places": SourcePolicy(
        "google_places", True, ("name", "phone", "location"), ("global",), 90, True, "paid"
    ),
    "openstreetmap": SourcePolicy(
        "openstreetmap", True, ("name", "location"), ("global",), 90, False, "free"
    ),
    "overpass": SourcePolicy("overpass", True, ("name", "phone", "location"), ("global",), 90, False, "free"),
    "wikidata": SourcePolicy("wikidata", True, ("name", "url"), ("global",), 365, False, "free"),
    "gleif": SourcePolicy(
        "gleif", True, ("company", "location"), ("eu", "uk", "global"), 365, False, "free"
    ),
    "public_directory": SourcePolicy(
        "public_directory", True, ("name", "location"), ("global",), 90, False, "free"
    ),
    "websearch": SourcePolicy("websearch", True, ("name", "url"), ("global",), 90, True, "paid"),
    "hunter": SourcePolicy("hunter", True, ("email",), ("global",), 180, True, "paid"),
    "skrapp": SourcePolicy("skrapp", True, ("email",), ("global",), 180, True, "paid"),
}

_REGION_PRIORITY: dict[str, tuple[str, ...]] = {
    "india": ("public_directory", "overpass", "wikidata", "websearch", "apollo"),
    "eu": ("gleif", "wikidata", "overpass", "apollo", "websearch"),
    "uk": ("gleif", "wikidata", "public_directory", "apollo", "websearch"),
    "us": ("apollo", "websearch", "places", "overpass", "wikidata"),
}


def policy_for(key: str, snapshot: ProviderSnapshot | None = None) -> SourcePolicy:
    base = BUILTIN_POLICIES.get(key)
    if base:
        return base
    config = dict((snapshot.config if snapshot else {}) or {})
    commercial = bool(config.get("commercial_use_ok", False))
    regions = config.get("supported_regions") or ["global"]
    if isinstance(regions, str):
        regions = [part.strip() for part in regions.split(",") if part.strip()]
    return SourcePolicy(
        key=key,
        commercial_use_ok=commercial,
        pii_classes=tuple(config.get("pii_classes") or ["business_contact"]),
        supported_regions=tuple(regions),
        retention_days=int(config.get("retention_days") or 90),
        requires_key=bool(snapshot and snapshot.kind != "source"),
        cost_class=str(config.get("cost_class") or "paid"),
    )


def allows_region(policy: SourcePolicy, region: str | None) -> bool:
    normalized = (region or "global").lower()
    return "global" in policy.supported_regions or normalized in policy.supported_regions


def source_rank(source_name: str, region: str | None) -> int:
    order = _REGION_PRIORITY.get((region or "global").lower(), ())
    return order.index(source_name) if source_name in order else len(order)


def snapshot_policy(snapshot: ProviderSnapshot | None) -> dict[str, Any]:
    """Serialize policy metadata for provenance without exposing secrets."""
    if not snapshot:
        return {}
    return policy_for(snapshot.key, snapshot).as_dict()
