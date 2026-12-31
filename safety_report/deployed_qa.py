"""Operator-managed model used by the platform and its two types of child process."""

import os


BASE_URL = "http://127.0.0.1:19435/v1"
MODEL = "anshe-private"
TIMEOUT = 600
LOCKED = "当前部署由服务器统一指定问答模型，禁止在网页中更改"


def enabled():
    return os.getenv("ANSHE_DEPLOYED_QA") == "1"


def model_config():
    # The browser submits a settings ID, distinct from the upstream model name.
    return dict(id="environment", name="公司私有模型", provider="custom",
                base_url=BASE_URL, model=MODEL, api_key="", json_mode=True)


def configure_child(env):
    """Apply to a private environment copy only, never to the parent or user files."""
    for name in list(env):
        if name.startswith(("LLM_", "OPENAI_", "DEEPSEEK_", "DASHSCOPE_", "OPENROUTER_")):
            env.pop(name)
    env.update(ENTERPRISE_MODEL_URL=BASE_URL, ENTERPRISE_MODEL_ID=MODEL,
               ENTERPRISE_MODEL_TIMEOUT=str(TIMEOUT), LLM_BASE_URL=BASE_URL,
               LLM_MODEL=MODEL, LLM_JSON_MODE="1", SAFETY_PLATFORM_PRIVATE_MODEL="1")
