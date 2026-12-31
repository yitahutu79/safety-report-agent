#!/bin/bash
# Foreground only. The outer launcher owns the SSH tunnel and model health check.
set -euo pipefail
umask 077

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

if [[ $# -lt 1 || $# -gt 2 || ( $# -eq 2 && $2 != --init-only ) ]]; then
    fail '用法为 bash deploy/enterprise/private5090/client.sh {5090|lite|demo} [--init-only]'
fi
source "$(dirname -- "${BASH_SOURCE[0]}")/env.sh" "$1"
cd "$private_qa_root"
runtime="$private_qa_root/.venv-openrag/bin/python"
[[ -x "$runtime" ]] || fail '缺少本机 .venv-openrag Python 环境。'
unset PYTHONHOME PYTHONPATH ENTERPRISE_TRUSTED_PROXY ANSHE_MAIL_SOCKET ANSHE_MAIL_PUBLISH
unset ANSHE_MAIL_TOKEN ANSHE_SMTP_HOST LLM_BASE_URL LLM_API_KEY OPENAI_API_KEY
unset ANSHE_SMTP_PORT ANSHE_SMTP_USERNAME ANSHE_SMTP_PASSWORD_FILE ANSHE_SMTP_SECURITY ANSHE_SMTP_FROM
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY='127.0.0.1,localhost,::1' no_proxy='127.0.0.1,localhost,::1'
export PYTHONNOUSERSITE=1 PYTHONUNBUFFERED=1

data="$private_qa_home/data"
key="$private_qa_home/keys/storage.key"
admin="$private_qa_home/keys/storage.admin.json"
config="$data/model-config.aesgcm"
for entry in "$private_qa_root/.enterprise" "$private_qa_home" "$private_qa_home/keys" \
             "$key" "$admin" "$data" "$data/realm.json" "$data/catalog.sqlite3"; do
    [[ ! -L "$entry" ]] || fail "资料库或密钥路径为符号链接，已停止启动 $entry"
done
[[ ! -e "$config" && ! -L "$config" ]] || fail "发现已有模型配置，已停止启动并保留原文件 $config"

# Check the same local cache paths that the retriever reads. Never download on launch.
"$runtime" - <<'PY'
import os
from pathlib import Path
from safety_report.qa_openrag import model_dir

model_dir()
cache = Path(os.environ["FASTEMBED_CACHE_PATH"]) / "models--Qdrant--bge-small-zh-v1.5" / "snapshots"
if not any((f.parent / "tokenizer.json").is_file() for f in cache.glob("*/model_optimized.onnx") if f.is_file()):
    raise SystemExit("缺少本地中文向量模型或分词器，请核对 .enterprise/models/embeddings")
PY

server=("$runtime" -m safety_report.enterprise_server --realm internal --data "$data"
        --key-file "$key" --bind 127.0.0.1 --port "$private_qa_port" --private-password-login)
if [[ ! -e "$key" ]]; then
    # Permit an empty directory left by the outer launcher, never a partial instance.
    shopt -s nullglob dotglob
    existing=("$private_qa_home"/*)
    (( ${#existing[@]} == 0 )) || fail "资料库非空且缺少原始密钥，已停止初始化 $private_qa_home"
    mkdir -p "$private_qa_home"
    "${server[@]}" --init
fi
[[ -f "$key" && -s "$data/catalog.sqlite3" && -f "$data/realm.json" ]] \
    || fail "密钥或资料库不完整，请核对原有文件 $private_qa_home"
"$runtime" - "$key" "$data/realm.json" <<'PY'
import hashlib, json, sys
from pathlib import Path

key = Path(sys.argv[1]).read_bytes()
identity = {"realm": "internal", "key_fingerprint": hashlib.sha256(key).hexdigest()}
if len(key) != 32 or json.loads(Path(sys.argv[2]).read_text()) != identity:
    raise SystemExit("资料库与原有密钥不匹配，已停止启动。")
PY

if [[ $1 == lite ]]; then
    printf '%s\n' '5090 CPU 轻量版'
fi
printf '问答模型 %s，网页 http://127.0.0.1:%s/\n' "$ENTERPRISE_MODEL_ID" "$private_qa_port"
printf '%s\n' '请用账号密码登录。可在账号设置中修改密码、配置发信并绑定邮箱。'
if [[ ${2:-} == --init-only ]]; then
    if [[ -e "$admin" ]]; then "${server[@]}" --init-private-login-only; fi
    printf '%s\n' '资料库检查完成，未启动网页服务。'
    exit 0
fi
exec "${server[@]}"
