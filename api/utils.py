from flask_restx import reqparse


class RequestParser(reqparse.RequestParser):

    def __init__(self, argument_class=reqparse.Argument,
                 result_class=reqparse.ParseResult, arguments={}):
        super().__init__(argument_class=reqparse.Argument,
                         result_class=reqparse.ParseResult)
        self.add_arguments(arguments)
        return

    def add_argument(self, *args, **kwargs):
        return super().add_argument(*args, store_missing=False, **kwargs)

    def add_arguments(self, args):
        for key, value in args.items():
            self.add_argument(key, **value)


# ---- optional upload password ------------------------------------------------
#
# Uploaded scripts run as root on the Pi. To stop anyone on your Wi-Fi from
# uploading code, put a password in data/settings.json on the tree:
#     {"upload_password": "something"}
# (pi/setup.sh asks for one). Clients send it in the X-Tree-Password header.

import os as _os
import hmac as _hmac
import json as _json

SETTINGS_FILE = _os.path.join(_os.path.dirname(__file__), '..', 'data', 'settings.json')


def upload_password():
    try:
        with open(SETTINGS_FILE) as f:
            return _json.load(f).get('upload_password') or None
    except (OSError, ValueError):
        return None


def require_password():
    """Abort with 401 unless the request carries the upload password (if one is set)."""
    from flask import request
    from flask_restx import abort
    expected = upload_password()
    if not expected:
        return
    given = request.headers.get('X-Tree-Password', '')
    if not _hmac.compare_digest(given.encode(), expected.encode()):
        abort(401, 'This tree needs its upload password (X-Tree-Password header).')
