#!/bin/bash
# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

set -euo pipefail
cd /Users/umut/mycodespaces/cloud-logger
/usr/bin/python3 -m src.customer_watchdog --tiers P0,P1 || true
