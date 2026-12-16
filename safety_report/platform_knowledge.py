"""Report-side adapter: retrieve from the canonical, permission-checked library.

The gateway holds the user's session. Report workers only hold a private worker
secret and cannot select another user, realm or library URL in a request.
"""
import json
import os
import urllib.error
import urllib.request


class PlatformKnowledge:
    index_mode = 'platform_permission_filtered'

    def __init__(self, model=None):
        from .enterprise_store import private_model_url
        self.public_only = True
        if model:
            try:
                private_model_url(model.get('base_url', ''))
                self.public_only = False
            except ValueError:
                pass

    def search(self, query, limit=5, purpose='report'):
        result = self._request({'query': str(query)[:1000], 'limit': min(int(limit), 20), 'purpose': purpose})
        self.index_mode = result.get('mode', self.index_mode)
        return result['results']

    def revision(self):
        return self._request({'revision_only': True})['revision']

    def _request(self, payload):
        request = urllib.request.Request(
            os.environ['SAFETY_PLATFORM_BRIDGE'] + '/api/platform/report-evidence',
            data=json.dumps({**payload, 'public_only':self.public_only}).encode(),
            headers={'Content-Type': 'application/json', 'X-Report-Worker': os.environ['SAFETY_PLATFORM_WORKER']},
        )
        # Never route private evidence through an environment HTTP proxy.
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=90) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise ValueError('知识中心授权已变化，请重新登录或核对知识权限后再编写') from exc

    def list(self, status=None, category=None):
        # Management has a single canonical UI; the old editor no longer keeps
        # a second mutable public knowledge store.
        return []

    def find_duplicate_document(self, *args, **kwargs):
        return None

    def _approved_chunks(self, purpose='report'):
        return []

    def close(self):
        pass
