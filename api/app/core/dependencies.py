import logging

from app.core.config import config
from app.core.database import SessionLocal, SessionLocalRead
from app.core.storage import default_factory
from app.modules.api_keys.api_keys_service import get_api_key_service
from app.modules.cache_audit.cache_audit_service import CacheAuditService
from app.modules.cache_audit.calibration_service import IntentCalibrationService
from app.modules.embedding.embedding_service import EmbeddingService
from app.modules.gateway_requests.gateway_requests_service import GatewayRequestsService
from app.modules.guardrails.guardrails_service import GuardrailsService
from app.modules.inference.inference_client import InferenceClient
from app.modules.intent_classifier.entity_extractor_service import (
    EntityExtractorService,
)
from app.modules.intent_classifier.intent_classifier_service import (
    IntentClassifierService,
)
from app.modules.llm.llm_provider_service import LlmProviderService
from app.modules.llm.llm_router_service import LlmRouterService
from app.modules.llm_quota.llm_quota_rule_service import LlmQuotaRuleService
from app.modules.llm_quota.llm_quota_service import LlmQuotaService
from app.modules.llm_usage.llm_usage_service import LlmUsageService
from app.modules.pii_scrubber.pii_scrubber_service import PiiScrubberService
from app.modules.prompt_optimization.prompt_optimizer import PromptOptimizer
from app.modules.provider_credentials.crypto import validate_kek
from app.modules.provider_credentials.provider_credentials_service import (
    get_provider_credential_service,
)
from app.modules.qdrant.llm_cache_collection_service import LlmCacheCollectionService
from app.modules.qdrant.qdrant_client_service import QdrantClientService
from app.modules.redis.redis_service import RedisService
from app.modules.reranking.reranker_service import RerankerService
from app.modules.shadow_cache.shadow_cache_service import ShadowCacheService
from app.modules.tenant_policy.tenant_policy_service import TenantPolicyService
from app.modules.verifier.cross_encoder_service import CrossEncoderService
from app.modules.verifier.instruction_service import InstructionVerifier
from app.modules.verifier.judge_service import JudgeService

logger = logging.getLogger(__name__)


class DependencyContainer:
    _embedding_service: EmbeddingService | None = None
    _qdrant_client_service: QdrantClientService | None = None
    _llm_cache_collection_service: LlmCacheCollectionService | None = None
    _llm_provider_service: LlmProviderService | None = None
    _llm_router_service: LlmRouterService | None = None
    _redis_service: RedisService | None = None
    _reranker_service: RerankerService | None = None
    _intent_classifier_service: IntentClassifierService | None = None
    _entity_extractor_service: EntityExtractorService | None = None
    _llm_usage_service: LlmUsageService | None = None
    _llm_quota_service: LlmQuotaService | None = None
    _llm_quota_rule_service: LlmQuotaRuleService | None = None
    _cross_encoder_service: CrossEncoderService | None = None
    _judge_service: JudgeService | None = None
    _instruction_service: InstructionVerifier | None = None
    _gateway_requests_service: GatewayRequestsService | None = None
    _shadow_cache_service: ShadowCacheService | None = None
    _cache_audit_service: CacheAuditService | None = None
    _intent_calibration_service: IntentCalibrationService | None = None
    _inference_client: InferenceClient | None = None
    _prompt_optimizer: PromptOptimizer | None = None
    _pii_scrubber: PiiScrubberService | None = None
    _guardrails_service: GuardrailsService | None = None
    _tenant_policy_service: TenantPolicyService | None = None

    @classmethod
    async def initialize(cls) -> None:
        # Fail closed: an enabled BYOK feature with no KEK would store secrets
        # that can never be decrypted (or, worse, silently use a weak key).
        validate_kek()
        redis_cache = config.redis_cache_enabled
        qdrant_cache = config.qdrant_cache_enabled
        vector_cache = config.vector_cache_enabled
        inference_cache = config.inference_cache_enabled
        shadow_cache = config.shadow_cache_enabled
        cache_audit = config.cache_audit_enabled

        # Redis is constructed for LlmQuotaService (which fails open when no server
        # is running). Only ping at startup when Redis caching is enabled.
        await cls.get_redis_service(ping=redis_cache)

        if inference_cache:
            cls.get_embedding_service()
            cls.get_cross_encoder_service()
            cls.get_instruction_service()
            cls.get_reranker_service()

        if qdrant_cache:
            cls.get_qdrant_client_service()
        if vector_cache:
            cache_service = cls.get_llm_cache_collection_service()
            await cache_service.ensure_indexes_async()
            await cls.get_intent_classifier_service()
            cls.get_entity_extractor_service()

        if shadow_cache:
            cls.get_entity_extractor_service()
            cls.get_shadow_cache_service()

        if cache_audit:
            cls.get_cache_audit_service()

        if (shadow_cache and config.SHADOW_JUDGE_ENABLED) or cache_audit:
            cls.get_judge_service()

        cls.get_llm_provider_service()
        await cls.get_llm_router_service()
        cls.get_llm_usage_service()
        cls.get_llm_quota_service()
        cls.get_gateway_requests_service()

        if inference_cache:
            # Last, because it is the only check that can refuse to start: every
            # role is served over HTTP now, so an unreachable or skewed engine
            # means a process that answers every request with no cache.
            engine = await cls.get_inference_client().verify()
            logger.info(
                "inference engine verified (roles=%s, device=%s)",
                sorted(engine.get("loaded") or {}),
                engine.get("device"),
            )

    @classmethod
    async def shutdown(cls) -> None:
        """
        Close the services in the lifespan event, waiting for any background tasks to finish.
        """
        if cls._llm_router_service is not None:
            await cls._llm_router_service.shutdown()
        try:
            if cls._inference_client is not None:
                await cls._inference_client.aclose()
                cls._inference_client = None
            if cls._redis_service is not None:
                await cls._redis_service.close()
        finally:
            if cls._qdrant_client_service is not None:
                await cls._qdrant_client_service.aclose()
            cls._embedding_service = None
            cls._qdrant_client_service = None
            cls._llm_cache_collection_service = None
            cls._llm_provider_service = None
            cls._llm_router_service = None
            cls._redis_service = None
            cls._reranker_service = None
            cls._intent_classifier_service = None
            cls._entity_extractor_service = None
            cls._llm_usage_service = None
            cls._llm_quota_service = None
            cls._llm_quota_rule_service = None
            cls._cross_encoder_service = None
            cls._judge_service = None
            cls._instruction_service = None
            cls._gateway_requests_service = None
            cls._shadow_cache_service = None
            cls._cache_audit_service = None
            cls._intent_calibration_service = None
            cls._inference_client = None

    @classmethod
    def get_inference_client(cls) -> InferenceClient:
        """Shared HTTP client for the inference platform.

        One client (and one connection pool) per process, regardless of how many
        services use it; the async client binds lazily to the running loop.
        """
        if cls._inference_client is None:
            cls._inference_client = InferenceClient()
        return cls._inference_client

    @classmethod
    def get_embedding_service(cls) -> EmbeddingService:
        if cls._embedding_service is None:
            cls._embedding_service = EmbeddingService(
                inference_client=cls.get_inference_client()
            )
        return cls._embedding_service

    @classmethod
    def get_qdrant_client_service(cls) -> QdrantClientService:
        if cls._qdrant_client_service is None:
            cls._qdrant_client_service = default_factory().qdrant(
                url=config.QDRANT_URL, api_key=config.QDRANT_API_KEY
            )
        return cls._qdrant_client_service

    @classmethod
    def get_llm_cache_collection_service(cls):
        if cls._llm_cache_collection_service is None:
            cls._llm_cache_collection_service = default_factory().cache_backend(
                backend=config.CACHE_BACKEND,
                collection_name=config.QDRANT_COLLECTION_NAME,
                vector_size=config.INFERENCE_EMBEDDING_DIM,
            )
        return cls._llm_cache_collection_service

    @classmethod
    async def get_redis_service(cls, *, ping: bool = True) -> RedisService:
        if cls._redis_service is None:
            cls._redis_service = RedisService()
        if ping:
            await cls._redis_service.ping()
        return cls._redis_service

    @classmethod
    def get_reranker_service(cls) -> RerankerService:
        if cls._reranker_service is None:
            cls._reranker_service = RerankerService(
                cross_encoder_service=cls.get_cross_encoder_service(),
                instruction_service=cls.get_instruction_service(),
            )
        return cls._reranker_service

    @classmethod
    def get_llm_provider_service(cls) -> LlmProviderService:
        if cls._llm_provider_service is None:
            cls._llm_provider_service = LlmProviderService()
        return cls._llm_provider_service

    @classmethod
    async def get_intent_classifier_service(cls) -> IntentClassifierService:
        if cls._intent_classifier_service is None:
            cls._intent_classifier_service = IntentClassifierService(
                llm_provider_service=cls.get_llm_provider_service()
            )
        return cls._intent_classifier_service

    @classmethod
    def get_entity_extractor_service(cls) -> EntityExtractorService:
        if cls._entity_extractor_service is None:
            cls._entity_extractor_service = EntityExtractorService()
        return cls._entity_extractor_service

    @classmethod
    async def get_llm_router_service(cls) -> LlmRouterService:
        if cls._llm_router_service is None:
            redis_cache = config.redis_cache_enabled
            vector_cache = config.vector_cache_enabled
            inference_cache = config.inference_cache_enabled
            shadow_cache = config.shadow_cache_enabled
            cache_audit = config.cache_audit_enabled
            cls._llm_router_service = LlmRouterService(
                llm_provider_service=cls.get_llm_provider_service(),
                embedding_service=(
                    cls.get_embedding_service() if inference_cache else None
                ),
                llm_cache_service=(
                    cls.get_llm_cache_collection_service() if vector_cache else None
                ),
                redis_service=(
                    await cls.get_redis_service(ping=False) if redis_cache else None
                ),
                reranker_service=(
                    cls.get_reranker_service() if inference_cache else None
                ),
                intent_classifier_service=(
                    await cls.get_intent_classifier_service() if vector_cache else None
                ),
                entity_extractor_service=(
                    cls.get_entity_extractor_service()
                    if (vector_cache or shadow_cache)
                    else None
                ),
                llm_usage_service=cls.get_llm_usage_service(),
                llm_quota_service=cls.get_llm_quota_service(),
                gateway_requests_service=cls.get_gateway_requests_service(),
                shadow_cache_service=(
                    cls.get_shadow_cache_service() if shadow_cache else None
                ),
                judge_service=(
                    cls.get_judge_service()
                    if ((shadow_cache and config.SHADOW_JUDGE_ENABLED) or cache_audit)
                    else None
                ),
                cache_audit_service=(
                    cls.get_cache_audit_service() if cache_audit else None
                ),
                prompt_optimizer=cls.get_prompt_optimizer(),
                pii_scrubber=cls.get_pii_scrubber(),
                guardrails_service=cls.get_guardrails_service(),
                tenant_policy_service=cls.get_tenant_policy_service(),
                provider_credential_service=get_provider_credential_service(),
            )
        return cls._llm_router_service

    @classmethod
    def get_llm_usage_service(cls) -> LlmUsageService:
        if cls._llm_usage_service is None:
            cls._llm_usage_service = LlmUsageService(
                session_factory=SessionLocal, session_factory_read=SessionLocalRead
            )
        return cls._llm_usage_service

    @classmethod
    def get_llm_quota_service(cls) -> LlmQuotaService:
        if cls._llm_quota_service is None:
            if cls._redis_service is None:
                # Tests and lightweight overlays may resolve the dependency
                # without running lifespan startup. RedisService itself fails
                # open when Redis is unreachable, so a lazy default is safe.
                cls._redis_service = RedisService()
            cls._llm_quota_service = LlmQuotaService(
                redis_service=cls._redis_service, session_factory=SessionLocal
            )
        return cls._llm_quota_service

    @classmethod
    def get_llm_quota_rule_service(cls) -> LlmQuotaRuleService:
        if cls._llm_quota_rule_service is None:
            cls._llm_quota_rule_service = LlmQuotaRuleService(
                session_factory=SessionLocal
            )
        return cls._llm_quota_rule_service

    @classmethod
    def get_cross_encoder_service(cls) -> CrossEncoderService:
        if cls._cross_encoder_service is None:
            cls._cross_encoder_service = CrossEncoderService(
                inference_client=cls.get_inference_client()
            )
        return cls._cross_encoder_service

    @classmethod
    def get_instruction_service(cls) -> InstructionVerifier:
        if cls._instruction_service is None:
            cls._instruction_service = InstructionVerifier()
        return cls._instruction_service

    @classmethod
    def get_judge_service(cls) -> JudgeService:
        if cls._judge_service is None:
            cls._judge_service = JudgeService(
                llm_provider_service=cls.get_llm_provider_service(),
                cross_encoder_service=(
                    cls.get_cross_encoder_service()
                    if config.inference_cache_enabled
                    else None
                ),
                instruction_service=cls.get_instruction_service(),
            )
        return cls._judge_service

    @classmethod
    def get_gateway_requests_service(cls) -> GatewayRequestsService:
        if cls._gateway_requests_service is None:
            cls._gateway_requests_service = GatewayRequestsService(
                session_factory=SessionLocal, session_factory_read=SessionLocalRead
            )
        return cls._gateway_requests_service

    @classmethod
    def get_shadow_cache_service(cls) -> ShadowCacheService:
        if cls._shadow_cache_service is None:
            cls._shadow_cache_service = ShadowCacheService(
                session_factory=SessionLocal, session_factory_read=SessionLocalRead
            )
        return cls._shadow_cache_service

    @classmethod
    def get_cache_audit_service(cls) -> CacheAuditService:
        if cls._cache_audit_service is None:
            cls._cache_audit_service = CacheAuditService(
                session_factory=SessionLocal, session_factory_read=SessionLocalRead
            )
        return cls._cache_audit_service

    @classmethod
    async def get_intent_calibration_service(cls) -> IntentCalibrationService:
        if cls._intent_calibration_service is None:
            # No session_factory: calibration reads every tenant through
            # task_db_session. SessionLocal would be limited to the caller tenant.
            cls._intent_calibration_service = IntentCalibrationService(
                redis_service=await cls.get_redis_service(),
            )
        return cls._intent_calibration_service

    @classmethod
    def get_prompt_optimizer(cls) -> PromptOptimizer:
        if cls._prompt_optimizer is None:
            cls._prompt_optimizer = PromptOptimizer()
        return cls._prompt_optimizer

    @classmethod
    def get_pii_scrubber(cls) -> PiiScrubberService:
        if cls._pii_scrubber is None:
            cls._pii_scrubber = PiiScrubberService()
        return cls._pii_scrubber

    @classmethod
    def get_guardrails_service(cls) -> GuardrailsService:
        if cls._guardrails_service is None:
            cls._guardrails_service = GuardrailsService()
        return cls._guardrails_service

    @classmethod
    def get_tenant_policy_service(cls) -> TenantPolicyService:
        if cls._tenant_policy_service is None:
            cls._tenant_policy_service = TenantPolicyService(
                session_factory=SessionLocal,
                session_factory_read=SessionLocalRead,
            )
        return cls._tenant_policy_service


# FastAPI Depends compatible functions
def get_embedding_service() -> EmbeddingService:
    return DependencyContainer.get_embedding_service()


def get_qdrant_client_service() -> QdrantClientService:
    return DependencyContainer.get_qdrant_client_service()


def get_llm_cache_collection_service() -> LlmCacheCollectionService:
    return DependencyContainer.get_llm_cache_collection_service()


async def get_redis_service() -> RedisService:
    # Request-path dependency: never ping on every call.
    return await DependencyContainer.get_redis_service(ping=False)


def get_reranker_service() -> RerankerService:
    return DependencyContainer.get_reranker_service()


def get_llm_provider_service() -> LlmProviderService:
    return DependencyContainer.get_llm_provider_service()


async def get_intent_classifier_service() -> IntentClassifierService:
    return await DependencyContainer.get_intent_classifier_service()


def get_entity_extractor_service() -> EntityExtractorService:
    return DependencyContainer.get_entity_extractor_service()


async def get_llm_router_service() -> LlmRouterService:
    return await DependencyContainer.get_llm_router_service()


def get_llm_usage_service() -> LlmUsageService:
    return DependencyContainer.get_llm_usage_service()


def get_llm_quota_service() -> LlmQuotaService:
    return DependencyContainer.get_llm_quota_service()


def get_inference_client() -> InferenceClient:
    return DependencyContainer.get_inference_client()


def get_llm_quota_rule_service() -> LlmQuotaRuleService:
    return DependencyContainer.get_llm_quota_rule_service()


def get_cross_encoder_service() -> CrossEncoderService:
    return DependencyContainer.get_cross_encoder_service()


def get_gateway_requests_service() -> GatewayRequestsService:
    return DependencyContainer.get_gateway_requests_service()


def get_shadow_cache_service() -> ShadowCacheService:
    return DependencyContainer.get_shadow_cache_service()


def get_judge_service() -> JudgeService:
    return DependencyContainer.get_judge_service()


def get_cache_audit_service() -> CacheAuditService:
    return DependencyContainer.get_cache_audit_service()


async def get_intent_calibration_service() -> IntentCalibrationService:
    return await DependencyContainer.get_intent_calibration_service()


def get_prompt_optimizer() -> PromptOptimizer:
    return DependencyContainer.get_prompt_optimizer()


def get_tenant_policy_service() -> TenantPolicyService:
    return DependencyContainer.get_tenant_policy_service()


# Re-exported for FastAPI Depends wiring in controllers.
__all__ = [
    "get_api_key_service",
    "get_provider_credential_service",
    "get_prompt_optimizer",
    "get_tenant_policy_service",
]
