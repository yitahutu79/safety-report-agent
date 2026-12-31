#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
exec /bin/bash deploy/enterprise/private5090/launch.sh 5090 --wait
