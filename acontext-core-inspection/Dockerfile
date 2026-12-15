FROM ghcr.io/memodb-io/acontext-core:latest

COPY acu_learning_prompts.py /app/acontext_core/llm/prompt/acu_learning_prompts.py

COPY patch_skill_language.py /app/patch_skill_language.py
RUN /app/.venv/bin/python /app/patch_skill_language.py

COPY learning_events.py /app/acontext_core/service/learning_events.py
COPY patch_learning_events.py /app/patch_learning_events.py
RUN /app/.venv/bin/python /app/patch_learning_events.py
COPY learning_snapshot.py patch_learning_snapshot.py /app/
RUN /app/.venv/bin/python /app/patch_learning_snapshot.py

COPY patch_film_multimodal_distillation.py /app/patch_film_multimodal_distillation.py
RUN /app/.venv/bin/python /app/patch_film_multimodal_distillation.py

COPY patch_llm_retries.py /app/patch_llm_retries.py
RUN /app/.venv/bin/python /app/patch_llm_retries.py

COPY patch_usage_profile.py /app/patch_usage_profile.py
RUN /app/.venv/bin/python /app/patch_usage_profile.py

COPY patch_opencode_session.py /app/patch_opencode_session.py
RUN /app/.venv/bin/python /app/patch_opencode_session.py

COPY inspection.py /app/inspection.py
COPY api_with_inspection.py /app/api_with_inspection.py
COPY preference_controls.py /app/preference_controls.py
COPY preference_document.py /app/preference_document.py
COPY usage_ledger.py /app/usage_ledger.py
COPY ledger_startup.py /app/ledger_startup.py
COPY deployment.py /app/deployment.py
COPY preference_quality.py /app/acontext_core/llm/prompt/preference_quality.py
COPY patch_preference_quality.py /app/patch_preference_quality.py
RUN /app/.venv/bin/python /app/patch_preference_quality.py
COPY learning_budget.py learning_writer.py patch_learning_budget.py /app/
RUN /app/.venv/bin/python /app/patch_learning_budget.py

CMD ["/app/.venv/bin/uvicorn", "api_with_inspection:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-keep-alive", "600"]
