"""Cost job persists ``cost_known`` alongside calculated cost."""

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.modules.llm_usage.llm_usage_model import LlmUsageLog
from app.modules.llm_usage.tasks import execute_process_uncalculated_costs_job


def test_cost_job_persists_cost_known_true_and_false():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        session.add_all(
            [
                LlmUsageLog(
                    service_name="openai",
                    model="gpt-4o-mini",
                    caller_service_name="tests",
                    prompt_tokens=100,
                    completion_tokens=20,
                    total_tokens=120,
                    cost_calculated=False,
                ),
                LlmUsageLog(
                    service_name="mystery",
                    model="mystery-model",
                    caller_service_name="tests",
                    prompt_tokens=10,
                    completion_tokens=5,
                    total_tokens=15,
                    cost_calculated=False,
                ),
            ]
        )
        session.commit()

        result = execute_process_uncalculated_costs_job(
            task_id="cost-known-test", db_session=session
        )
        assert "Updated 2 rows" in result

        session.expire_all()
        rows = {
            row.model: row
            for row in session.execute(
                select(LlmUsageLog).order_by(LlmUsageLog.id)
            ).scalars()
        }
        assert rows["gpt-4o-mini"].extra_metadata == {"cost_known": True}
        assert rows["mystery-model"].extra_metadata == {"cost_known": False}
        assert float(rows["mystery-model"].cost) == 0.0
        assert rows["mystery-model"].cost_calculated is True
        assert float(rows["gpt-4o-mini"].cost) > 0
    finally:
        session.close()
        engine.dispose()
