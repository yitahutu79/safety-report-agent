#!/bin/bash
# Source this file with the same mode for a separate offline QA smoke test.
private_qa_root=$(CDPATH= cd -P -- "$(dirname -- "${BASH_SOURCE[0]:-$0}")/../../.." && pwd -P) || return 1
case "${1:-}" in
    5090)
        private_qa_home="$private_qa_root/.enterprise/private5090"
        private_qa_port=8891
        export ENTERPRISE_MODEL_URL=http://127.0.0.1:19509/v1
        export ENTERPRISE_MODEL_ID=qwen2.5:32b
        ;;
    lite)
        private_qa_home="$private_qa_root/.enterprise/private5090-lite"
        private_qa_port=8890
        export ENTERPRISE_MODEL_URL=http://127.0.0.1:19508/v1
        export ENTERPRISE_MODEL_ID=qwen3:8b
        ;;
    demo)
        private_qa_home="$private_qa_root/.enterprise/qa-local-preview"
        private_qa_port=8892
        export ENTERPRISE_MODEL_URL=http://127.0.0.1:11434/v1
        export ENTERPRISE_MODEL_ID=gemma4:e2b-it-q4_K_M
        ;;
    *)
        printf '%s\n' '请选择 5090、lite（5090 CPU 轻量版）或 demo 模式。' >&2
        return 2
        ;;
esac

export ANSHE_PRIVATE_QA_PINNED=1 ENTERPRISE_MODEL_TIMEOUT=600
export ENTERPRISE_MODELS_DIR="$private_qa_root/.enterprise/models"
export FASTEMBED_CACHE_PATH="$ENTERPRISE_MODELS_DIR/embeddings"
export ANSHE_OPEN_RAG_MODEL_DIR="$ENTERPRISE_MODELS_DIR/rerank/bge-v2-m3"
export SAFETY_OCR_MODELS_DIR="$ENTERPRISE_MODELS_DIR/rapidocr"
export ENTERPRISE_ASR_MODEL="$ENTERPRISE_MODELS_DIR/whisper-small"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
export HAYSTACK_TELEMETRY_ENABLED=false SAFETY_LOCAL_EMBEDDINGS_ONLY=1
export TOKENIZERS_PARALLELISM=false ANSHE_LOW_MEMORY=1

unset ANSHE_QA_RERANK_DIR ANSHE_QA_PACK_FIELDS ANSHE_QA_LINKED_EVIDENCE
export ANSHE_QA_ENGINE=open ANSHE_QA_STRUCTURED_REVIEW=1 ANSHE_QA_PLANNER=1
export ANSHE_QA_ADAPTIVE=1 ANSHE_QA_REWRITE=1 ANSHE_QA_TABLE_VIEW=1
export ANSHE_QA_COMPACT_PROJECT=1 ANSHE_QA_VERIFIED_SUMS=1
export ANSHE_QA_EXECUTION=1 ANSHE_QA_AUTO_ROUTE=1
