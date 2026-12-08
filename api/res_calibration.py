from flask import current_app as app, request, make_response
from flask_restx import Resource, abort, Namespace

import os
import sys
import json
import time
import pika

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'calibration'))

import protocol  # NOQA: E402

calibration_api = Namespace('Calibration', path='/calibration',
                            description="Live calibration with a phone camera")

DATA_DIR = os.path.join(ROOT, 'data')
STATE_FILE = os.path.join(DATA_DIR, 'calibration_state.json')
REQUEST_FILE = os.path.join(DATA_DIR, 'calibration_request.json')
ENGINE = os.path.abspath(os.path.join(ROOT, 'calibration', 'live_engine.py'))
QUEUE = 'calibration'


def respond(data, code=200):
    response = make_response(json.dumps(data), code)
    response.mimetype = 'application/json'
    return response


def publish(queue, message):
    connection = pika.BlockingConnection()
    channel = connection.channel()
    channel.queue_declare(queue=queue)
    channel.basic_publish(exchange='', routing_key=queue, body=json.dumps(message))
    connection.close()


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by another user (the worker)
    return True


def read_state():
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {'running': False}
    if state.get('running') and not pid_alive(state.get('pid', -1)):
        state['running'] = False
    return state


@calibration_api.route('/protocol')
class protocol_res(Resource):

    def get(self):
        return respond(protocol.protocol_dict(app.config['NLED']))


@calibration_api.route('/start')
class start_res(Resource):

    def post(self):
        content = request.get_json(silent=True) or {}
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(REQUEST_FILE, 'w') as f:
            json.dump({'resume': bool(content.get('resume')), 'time': time.time()}, f)
        # the neopixel worker kills the running script and starts the engine
        publish('neopixel', {'run_script': ENGINE})
        return respond({'started': True})


@calibration_api.route('/view')
class view_res(Resource):

    def post(self):
        content = request.get_json(silent=True)
        try:
            obs = [[int(o[0]), float(o[1]), float(o[2])] for o in content['obs']]
            size = [int(content['size'][0]), int(content['size'][1])]
            up = content.get('up')
            if up is not None:
                up = [float(u) for u in up][:3]
        except Exception as e:
            print(e)
            return abort(400)
        publish(QUEUE, {'type': 'view', 'obs': obs, 'size': size, 'up': up,
                        'client_id': content.get('client_id')})
        return respond(read_state())


@calibration_api.route('/command')
class command_res(Resource):

    def post(self):
        content = request.get_json(silent=True) or {}
        cmd = content.get('command')
        if cmd not in ('finish', 'resume', 'reset', 'groups'):
            return abort(400)
        msg = {'type': cmd}
        if cmd == 'groups':
            try:
                msg['groups'] = min(4, max(1, int(content.get('groups', 1))))
            except (TypeError, ValueError):
                return abort(400)
        publish(QUEUE, msg)
        return respond(read_state())


@calibration_api.route('/state')
class state_res(Resource):

    def get(self):
        return respond(read_state())
