from flask import current_app as app, request, make_response
from flask_restx import Resource, fields, marshal, marshal_with, abort, Namespace
from api.utils import RequestParser, require_password

import os
import re
import json
import time
import datetime
import pika

script_api = Namespace('Script', path='/script',
                       description="Script resource")


def getScriptDir():
    scriptDir = os.path.join(os.path.dirname(__file__), '..')
    scriptDir = os.path.join(scriptDir, app.config['SCRIPTS_FOLDER'])
    return scriptDir


def list_scripts():
    sdir = getScriptDir()
    return sorted(f for f in os.listdir(sdir)
                  if f.endswith(".py") and not f.startswith('_'))


# Each script may have a sidecar <name>.json next to it:
# {"title", "author", "description", "added": "YYYY-MM-DD", "tags": [...]}
# -- every field optional.
META_FIELDS = {'title': str, 'author': str, 'description': str,
               'added': str, 'tags': list}


def get_metapath(filename):
    return get_filepath(filename)[:-3] + '.json'


def read_meta(filename):
    path = get_metapath(filename)
    try:
        with open(path, 'r', encoding='utf-8') as f:
            meta = json.load(f)
        if not isinstance(meta, dict):
            meta = {}
    except (OSError, ValueError):
        meta = {}
    return {k: v for k, v in meta.items()
            if k in META_FIELDS and isinstance(v, META_FIELDS[k])}


def write_meta(filename, meta):
    clean = {k: v for k, v in meta.items()
             if k in META_FIELDS and isinstance(v, META_FIELDS[k])}
    with open(get_metapath(filename), 'w', encoding='utf-8') as f:
        json.dump(clean, f, indent=2, ensure_ascii=False)
        f.write('\n')
    return clean


def default_title(filename):
    name = re.sub(r'\.py$', '', os.path.basename(filename))
    return re.sub(r'[-_]+', ' ', name).strip().capitalize()


def iso_date(ts):
    return datetime.date.fromtimestamp(ts).isoformat()


def script_info(filename):
    path = get_filepath(filename)
    st = os.stat(path)
    meta = read_meta(filename)
    return {
        'file': filename,
        'title': meta.get('title') or default_title(filename),
        'author': meta.get('author'),
        'description': meta.get('description'),
        'added': meta.get('added') or iso_date(st.st_mtime),
        'updated': iso_date(st.st_mtime),
        'tags': meta.get('tags', []),
        'has_meta': os.path.isfile(get_metapath(filename)),
    }


def running_path():
    return os.path.join(getScriptDir(), '..', 'data', 'running_script.json')


def get_running():
    try:
        with open(running_path()) as f:
            return json.load(f).get('file')
    except (OSError, ValueError):
        return None


def set_running(filename):
    try:
        os.makedirs(os.path.dirname(running_path()), exist_ok=True)
        with open(running_path(), 'w') as f:
            json.dump({'file': filename, 'since': time.time()}, f)
    except OSError as e:
        print(e)


def get_filepath(filename=None):
    filename = os.path.basename(filename)
    if not filename.endswith('.py'):
        filename += '.py'
    return os.path.join(getScriptDir(), filename)


def get_file(filename=None):
    if not filename:
        raise Exception("no filename")
    filepath = get_filepath(filename)

    if not os.path.isfile(filepath):
        raise Exception("file missing")

    with open(filepath, 'r') as f:
        content = f.read()

    return content


def write_file(filename=None, content=None):
    if not filename:
        raise Exception("no filename")
    filepath = get_filepath(filename)

    with open(filepath, 'w', encoding="utf-8") as f:
        f.write(content)

    # A newly added script gets a sidecar stamped with today's date.
    if not os.path.isfile(get_metapath(filename)):
        write_meta(filename, {'added': datetime.date.today().isoformat()})


def run_file(filename=None):
    if not filename:
        raise Exception("no filename")
    filepath = get_filepath(filename)

    message = json.dumps({'run_script': os.path.abspath(filepath)})

    connection = pika.BlockingConnection()
    channel = connection.channel()
    channel.queue_declare(queue='neopixel')
    channel.basic_publish(exchange='',
                          routing_key='neopixel',
                          body=message)
    connection.close()
    set_running(os.path.basename(filepath))


def stop_file(filename=None):
    if not filename:
        raise Exception("no filename")
    filepath = get_filepath(filename)

    message = json.dumps({'kill_script': os.path.abspath(filepath)})

    connection = pika.BlockingConnection()
    channel = connection.channel()
    channel.queue_declare(queue='neopixel')
    channel.basic_publish(exchange='',
                          routing_key='neopixel',
                          body=message)
    connection.close()
    set_running(None)


@script_api.route('/meta/<string:_filename>')
class script_meta_res(Resource):

    def get(self, _filename):
        if not os.path.isfile(get_filepath(_filename)):
            abort(404)
        return script_info(os.path.basename(get_filepath(_filename)))

    def put(self, _filename):
        require_password()
        if not os.path.isfile(get_filepath(_filename)):
            abort(404)
        body = request.get_json(force=True, silent=True)
        if not isinstance(body, dict):
            abort(400)
        meta = read_meta(_filename)
        if 'added' not in meta:
            meta['added'] = iso_date(os.stat(get_filepath(_filename)).st_mtime)
        meta.update(body)
        write_meta(_filename, meta)
        return script_info(os.path.basename(get_filepath(_filename)))


@script_api.route('/')
@script_api.route('/<string:_filename>')
class scripts_res(Resource):

    def get(self, _filename=None):
        if _filename:
            try:
                content = get_file(_filename)
            except Exception as e:
                if e.args == 'file missing':
                    abort(404)
                else:
                    abort(400)

            response = make_response(content, 200)
            response.mimetype = "text/plain;charset=utf-8"
            return response
        else:
            scripts = list_scripts()
            items = []
            for s in scripts:
                try:
                    items.append(script_info(s))
                except OSError:
                    pass
            content = json.dumps({'scripts': scripts, 'items': items,
                                  'running': get_running()})
            response = make_response(content, 200)
            response.mimetype = "application/json"
            return response

    def post(self, _filename=None):
        if not _filename:
            abort(404)
        require_password()
        try:
            content = request.get_data(as_text=True)
            write_file(_filename, content)

        except Exception as e:
            print(e)
            abort(400)

        response = make_response(content, 200)
        response.mimetype = "text/plain;charset=utf-8"
        return response

    def put(self, _filename=None):
        if not _filename:
            abort(404)
        try:
            run_file(_filename)
        except Exception as e:
            if e.args == 'file missing':
                abort(404)
            else:
                print(e)
                abort(400)
        return make_response('', 200)

    def delete(self, _filename=None):
        if not _filename:
            abort(404)
        try:
            stop_file(_filename)
        except Exception as e:
            if e.args == 'file missing':
                abort(404)
            else:
                print(e)
                abort(400)
        return make_response('', 200)
