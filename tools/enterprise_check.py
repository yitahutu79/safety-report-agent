"""Machine-readable local readiness checks. Does not contact a cloud LLM."""

import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from safety_report.enterprise_media import capabilities

values = capabilities()
result = {
    "adapters": values,
    "all_adapters_ready": all(values.values()),
    "notes": ["依赖就绪不等于业务验收通过", "等保、ICP、支付商户正式联调需独立验收"],
}
print(json.dumps(result, ensure_ascii=False, indent=2))
sys.exit(0 if result["all_adapters_ready"] else 1)
