#!/usr/bin/python
# Apache mod_wsgi entry point for the tree's web app and API.
# pi/setup.sh writes the Apache config that points here.
import os
import sys
import glob
import logging

logging.basicConfig(stream=sys.stderr)

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
# The API's packages live in a virtualenv at api/env (created by pi/setup.sh).
for site in glob.glob(os.path.join(ROOT, 'api', 'env', 'lib', 'python3*', 'site-packages')):
    sys.path.insert(0, site)

from api import create_app  # NOQA: E402
application = create_app('config')
