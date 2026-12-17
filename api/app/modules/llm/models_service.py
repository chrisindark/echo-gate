"""Model catalog for the OpenAI/Anthropic model-discovery endpoints.

The catalog is derived from ``DynamicModelRegistry`` (allowed models, aliases,
disabled flags, context windows) plus ``LlmProviderService`` configuration, so
it never becomes a second source of truth: register a model in the registry and
it shows up here.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field

from app.core.pricing import get_model_price_info
from app.modules.llm.llm_provider_service import LlmProviderService
from app.modules.llm.model_registry import DynamicModelRegistry, model_registry
from app.modules.llm.models_schema import (
    AnthropicModelInfo,
    AnthropicModelListResponse,
    ModelInfo,
    ModelListResponse,
    ModelTargetInfo,
)
from app.modules.tenant_policy.tenant_model_allowlist_service import (
    tenant_model_allowlist_service,
)

ALIAS_OWNER = "echo-gate"

# The registry has no release dates. Report a sentinel instead of inventing one;
# `created` is required by OpenAI's schema, `created_at` by Anthropic's.
UNKNOWN_CREATED_TS = 0
UNKNOWN_CREATED_AT = "1970-01-01T00:00:00Z"


@dataclass(frozen=True)
class CatalogEntry:
    """One listable model or alias."""

    id: str
    owned_by: str
    available: bool
    enabled: bool
    providers: tuple[str, ...]
    context_window: int
    cost_known: bool = True
    targets: tuple[ModelTargetInfo, ...] = field(default_factory=tuple)

    @property
    def visible(self) -> bool:
        """An entry is listed by default only when it can actually serve."""
        return self.enabled and self.available


class ModelCatalogService:
    """Builds the model list from the registry and provider configuration."""

    def __init__(
        self,
        provider_service: LlmProviderService,
        registry: DynamicModelRegistry | None = None,
        allowed_providers: frozenset[str] | None = None,
        tenant_id: str | None = None,
        byok_service=None,
    ) -> None:
        self.registry = registry or model_registry
        self.tenant_id = tenant_id
        # Test doubles and lightweight deployments may implement the original
        # no-argument signature; only pass tenant state when it is supported.
        accepts_tenant = (
            "tenant_id"
            in inspect.signature(provider_service.service_availability).parameters
        )
        if tenant_id and byok_service is not None and accepts_tenant:
            self.availability = provider_service.service_availability(
                tenant_id=tenant_id, byok_service=byok_service
            )
        else:
            self.availability = provider_service.service_availability()
        self.allowed_providers = (
            frozenset(p.strip().lower() for p in allowed_providers)
            if allowed_providers is not None
            else None
        )

    def entries(self, *, include_unavailable: bool = False) -> list[CatalogEntry]:
        entries = self._alias_entries() + self._model_entries()
        if include_unavailable:
            return entries
        entries = [entry for entry in entries if entry.visible]

        # Filter by the caller's tenant allowlist: a model/alias is listed only
        # when at least one of its targets is in the tenant's effective set.
        if self.tenant_id:
            effective = tenant_model_allowlist_service.get_effective_model_set(
                self.tenant_id
            )
            allowed = effective.allowed_models
            filtered: list[CatalogEntry] = []
            for entry in entries:
                usable = False
                if entry.targets:
                    # Alias: usable when any target is allowed + enabled.
                    usable = any(
                        t.model in allowed.get(t.service.strip().lower(), set())
                        and t.enabled
                        for t in entry.targets
                    )
                else:
                    # Concrete model: allowed when it appears under any of its
                    # hosting providers in the tenant's effective set.
                    for svc in entry.providers:
                        if entry.id in allowed.get(svc.strip().lower(), set()):
                            usable = True
                            break
                if usable:
                    filtered.append(entry)
            entries = filtered

        return entries

    def openai_response(
        self, *, include_unavailable: bool = False
    ) -> ModelListResponse:
        entries = self.entries(include_unavailable=include_unavailable)
        return ModelListResponse(
            data=[
                ModelInfo(
                    id=entry.id,
                    created=UNKNOWN_CREATED_TS,
                    owned_by=entry.owned_by,
                    available=entry.available,
                    enabled=entry.enabled,
                    providers=list(entry.providers),
                    context_window=entry.context_window,
                    targets=list(entry.targets) or None,
                )
                for entry in entries
            ]
        )

    def anthropic_response(
        self, *, include_unavailable: bool = False
    ) -> AnthropicModelListResponse:
        entries = self.entries(include_unavailable=include_unavailable)
        data = [
            AnthropicModelInfo(
                id=entry.id,
                display_name=entry.id,
                created_at=UNKNOWN_CREATED_AT,
            )
            for entry in entries
        ]
        return AnthropicModelListResponse(
            data=data,
            first_id=data[0].id if data else None,
            last_id=data[-1].id if data else None,
        )

    def _alias_entries(self) -> list[CatalogEntry]:
        entries: list[CatalogEntry] = []
        for alias, targets in self.registry.get_aliases().items():
            filtered_targets = [
                target
                for target in targets
                if self.allowed_providers is None
                or target.service.strip().lower() in self.allowed_providers
            ]
            if not filtered_targets:
                continue
            target_info = tuple(
                ModelTargetInfo(
                    service=target.service,
                    model=target.model,
                    available=self._available(target.service),
                    enabled=self.registry.is_model_enabled(
                        target.service, target.model
                    ),
                )
                for target in filtered_targets
            )
            # The router walks the ranked targets, so the alias works if any of
            # them is both configured and enabled.
            usable = [t for t in target_info if t.available and t.enabled]
            # An alias is "priced" when at least one of its targets has a known
            # price; otherwise it lands in the unpriced analytics bucket.
            alias_cost_known = any(
                get_model_price_info(t.service, t.model)[2] for t in target_info
            )
            entries.append(
                CatalogEntry(
                    id=alias,
                    owned_by=ALIAS_OWNER,
                    available=bool(usable),
                    # Aliases have no disable flag of their own.
                    enabled=True,
                    providers=tuple(t.service for t in target_info),
                    context_window=self.registry.get_context_window(alias),
                    cost_known=alias_cost_known,
                    targets=target_info,
                )
            )
        return entries

    def _model_entries(self) -> list[CatalogEntry]:
        # One provider may expose a model under two service names (gemini /
        # google-genai, claude / anthropic). Collapse by model id so SDK clients
        # never see duplicate `data[].id`, and keep the canonical service the
        # registry would pick for routing.
        hosts: dict[str, list[tuple[str, bool, bool]]] = {}
        for service, models in self.registry.get_allowed_models_dict().items():
            if (
                self.allowed_providers is not None
                and service.strip().lower() not in self.allowed_providers
            ):
                continue
            for model in models:
                hosts.setdefault(model, []).append(
                    (
                        service,
                        self._available(service),
                        self.registry.is_model_enabled(service, model),
                    )
                )

        entries: list[CatalogEntry] = []
        for model in sorted(hosts):
            services = [service for service, _, _ in hosts[model]]
            canonical_owner = self.registry.get_service_for_model(model)
            owned_by = (
                canonical_owner
                if canonical_owner
                and (
                    self.allowed_providers is None
                    or canonical_owner.strip().lower() in self.allowed_providers
                )
                else services[0]
            )
            # Price is resolved against the canonical service so a model hosted
            # under two service names (gemini/google-genai, claude/anthropic)
            # reports a single consistent cost_known flag.
            price_owner = canonical_owner or services[0]
            _, _, cost_known = get_model_price_info(price_owner, model)
            entries.append(
                CatalogEntry(
                    id=model,
                    owned_by=owned_by,
                    available=any(available for _, available, _ in hosts[model]),
                    enabled=any(enabled for _, _, enabled in hosts[model]),
                    providers=tuple(services),
                    context_window=self.registry.get_context_window(model),
                    cost_known=cost_known,
                )
            )
        return entries

    def _available(self, service: str) -> bool:
        # Unknown services (custom ALLOWED_MODELS_JSON entries) have no
        # dispatch path, so they are reported as unavailable rather than
        # silently offered to clients.
        return self.availability.get(service.strip().lower(), False)
