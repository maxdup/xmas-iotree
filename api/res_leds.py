from flask import current_app as app, request
from flask_restx import Resource, fields, marshal, marshal_with, abort, Namespace
from api.utils import RequestParser

import os
import json
import threading
import pika

from api.res_script import get_running, set_running

_lock = threading.Lock()
_channel = None


def publish(message):
    # Reuse one RabbitMQ connection: live streaming posts many frames a second.
    global _channel
    with _lock:
        for attempt in range(2):
            try:
                if _channel is None or _channel.is_closed:
                    _channel = pika.BlockingConnection().channel()
                    _channel.queue_declare(queue='neopixel')
                _channel.basic_publish(exchange='', routing_key='neopixel', body=message)
                return
            except pika.exceptions.AMQPError:
                _channel = None
                if attempt:
                    raise


leds_api = Namespace('Leds', path='/leds',
                     description="Leds resource")

rgb_render = leds_api.model('rgb', {
    'r': fields.Integer,
    'g': fields.Integer,
    'b': fields.Integer,
})

leds_render = leds_api.model('config', {
    'colors': fields.List(fields.Nested(rgb_render)),
})


@leds_api.route('/')
class leds_res(Resource):

    def post(self):
        try:
            content = request.get_json()
            response = []
            colors = []
            if 'array' in content:
                # Compact form used by live streaming: [[r, g, b], ...]
                leds = content['array']
                for i in range(app.config['NLED']):
                    r, g, b = leds[i % len(leds)]
                    colors.append([int(r), int(g), int(b)])
            else:
                leds = content['colors']
                for i in range(app.config['NLED']):
                    c = leds[i % len(leds)]
                    response.append(c)
                    colors.append([int(c['r']), int(c['g']), int(c['b'])])

        except Exception as e:
            print(e)
            abort(400)


        # Posting colours stops whatever script was playing.
        if get_running():
            set_running(None)
        publish(json.dumps({'array': colors}))

        if 'array' in content:
            return {}
        return {'colors': response}
