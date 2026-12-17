"""Open the local setup wizard without exposing the persistent admin token."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import time
import urllib.parse
import urllib.request
import webbrowser


def setup_url(url, home):
    try:
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with client.open(url + '/api/platform/login-options', timeout=2) as response:
            pending = json.load(response).get('setup', [])
    except (OSError, ValueError, AttributeError):
        return url
    issued = str(int(time.time()))
    proofs = {}
    for realm in ('internal', 'commercial'):
        if realm not in pending:
            continue
        try:
            token = json.loads((home / realm / 'keys/storage.admin.json').read_text())['token']
        except (OSError, ValueError, KeyError, TypeError):
            continue
        message = f'initial-setup:{realm}:{issued}'.encode()
        proofs[realm] = issued + '.' + hmac.new(token.encode(), message, hashlib.sha256).hexdigest()
    return url + '/#setup?' + urllib.parse.urlencode(proofs) if proofs else url


def open_workbench(url='http://127.0.0.1:8765'):
    home = Path(os.environ.get('ENTERPRISE_HOME') or Path(__file__).resolve().parents[1] / '.enterprise')
    webbrowser.open(setup_url(url, home))


if __name__ == '__main__':
    open_workbench()
