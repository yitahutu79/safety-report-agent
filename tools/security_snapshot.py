"""Publish only aggregate results of selected local pytest checks, never XML logs."""

import json
import sys
from datetime import datetime
from pathlib import Path

from defusedxml import ElementTree

CHECKS = {
    "域隔离与共享授权": [
        "physical_realm_key_and_external_isolation",
        "single_realm_external_http_never_accesses_internal_fixtures",
        "credentials_not_shared_between_realms",
        "http_external_cannot_use_internal_ids_or_legacy_routes",
        "project_center_private_preview_and_authorized_share",
        "security_center_realm_counts_and_denials",
        "isolation_status_uses_session_role_and_realm",
    ],
    "检索、预览与问答权限": [
        "acl_before_search_download_and_qa",
        "revoked_download_and_department_cannot_escalate",
        "file_permissions_across_views_and_audit",
        "qa_only_no_verbatim_answer_or_debug_and_async_audit",
        "async_download_downgrade_hides_previous_full_text",
        "offboarding_invalidates_all_employee_credentials_and_grants",
        "report_evidence_and_export_audit",
    ],
    "商用白名单与账号限制": [
        "commercial_source_whitelist_and_default_deny",
        "commercial_false_public_label_cannot_publish_private_data",
        "fetch_dns_private_rebinding_blocked",
        "api_scope_limits_and_revocation",
        "login_rate_limit_and_failed_attempt_audit",
        "registration_opens_workspace_but_charges_at_export_or_qa",
    ],
}


def snapshot(path):
    suite = ElementTree.parse(path).find("testsuite")
    cases = {c.attrib["name"]: c for c in suite.findall("testcase")}
    groups = []
    for group, checks in CHECKS.items():
        counts = {"name": group, "passed": 0, "failed": 0, "skipped": 0}
        for name in checks:
            case = cases["test_" + name]
            if case.find("skipped") is not None:
                counts["skipped"] += 1
            elif case.find("failure") is not None or case.find("error") is not None:
                counts["failed"] += 1
            else:
                counts["passed"] += 1
        groups.append(counts)
    return {
        "date": datetime.fromisoformat(suite.attrib["timestamp"]).date().isoformat(),
        "groups": groups,
    }


if __name__ == "__main__":
    output = Path(__file__).resolve().parents[1] / "docs/数据库改造/隔离回归结果.json"
    output.write_text(
        json.dumps(snapshot(sys.argv[1]), ensure_ascii=False, indent=2) + "\n",
        encoding="utf8",
    )
