"""Service status of a provider, from its public status page. No account data is sent."""
from __future__ import annotations

from typing import Mapping, Optional

from .domain import (OTHER_TROUBLE, SERVICE_OK, SERVICE_SYNONYMS, SERVICE_TROUBLES, ServiceTrouble,
                     StatusPage)
from .infra import HttpClient, JsonCache


class ServiceStatus:
    """The current trouble of each provider, asking its status page at most every max_age
    seconds. A page that cannot be read counts as no trouble until the next check: an old
    outage is never shown as current, and a dead page does not delay every redraw."""

    def __init__(self, http: HttpClient, cache: JsonCache, max_age: float,
                 pages: Mapping[str, StatusPage]):
        """pages: provider -> its status page; a provider without one never has trouble."""
        self._http = http
        self._cache = cache
        self._max_age = max_age
        self._pages = pages

    def trouble(self, provider: str, force: bool = False) -> Optional[ServiceTrouble]:
        """force: ask the page now, even within max_age."""
        page = self._pages.get(provider)
        if page is None:
            return None
        name = "status-" + provider
        cached = None if force else self._cache.fresh(name, self._max_age)
        if isinstance(cached, dict):
            status = cached.get("status")
        else:
            status = self._worst(page)
            self._cache.save(name, {"status": status})
        return ServiceTrouble(status, page.url) if status in SERVICE_TROUBLES else None

    def _worst(self, page: StatusPage) -> str:
        """The worst trouble among the page's watched components, "" when there is none or
        the page cannot be read."""
        try:
            r = self._http.request(page.api + "/api/v2/summary.json", timeout=5)
            found = {SERVICE_SYNONYMS.get(c["status"], c["status"])
                     for c in r.json()["components"] if c["id"] in page.components}
        except Exception:
            return ""
        found.discard(SERVICE_OK)
        return next((s for s in SERVICE_TROUBLES if s in found), OTHER_TROUBLE if found else "")
