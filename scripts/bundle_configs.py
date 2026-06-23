#!/usr/bin/env python3
from __future__ import annotations

import sys

from easy_configs import main

if __name__ == "__main__":
    raise SystemExit(main(["bundle", *sys.argv[1:]]))
