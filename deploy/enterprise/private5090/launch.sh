#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
if [[ ! -x .venv-openrag/bin/python ]]; then
    echo '找不到本机离线问答环境 .venv-openrag' >&2
    exit 1
fi
unset PYTHONPATH PYTHONHOME LLM_BASE_URL LLM_API_KEY OPENAI_API_KEY
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
source deploy/enterprise/private5090/env.sh "${1:-}"
exec .venv-openrag/bin/python -B deploy/enterprise/private5090/launch.py "$@"
