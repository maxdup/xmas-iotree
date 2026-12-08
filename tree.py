#!/usr/bin/env python3
"""One command for working with the tree.  Run `python tree.py` for help.

    python tree.py pull 192.168.3.129     fetch the tree's light positions (remembers the address)
    python tree.py new my_lights          start a new script from the template
    python tree.py sim scripts/my_lights.py    preview it in a 3D simulator in your browser
    python tree.py check scripts/my_lights.py  run it for a few seconds without lights, to catch crashes
    python tree.py live scripts/my_lights.py   run it here, showing it on the real tree
    python tree.py send scripts/my_lights.py   upload it to the tree and play it
    python tree.py list | play NAME | stop

Only needs Python 3.8+; scripts that `import numpy` also need numpy.
"""
import os
import ast
import sys
import json
import time
import getpass
import tempfile
import signal
import argparse
import datetime
import subprocess
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(ROOT, 'scripts')
DATA = os.path.join(ROOT, 'data')
TREE_FILE = os.path.join(DATA, 'tree.json')


# ---- helpers ---------------------------------------------------------------

def fail(msg):
    print('✗ ' + msg, file=sys.stderr)
    sys.exit(1)


def ok(msg):
    print('✓ ' + msg)


TREE_PYTHON = (3, 9)   # the Python version on the tree's Raspbian


def saved():
    try:
        with open(TREE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def saved_url():
    return saved().get('url')


def tree_url(arg=None):
    url = arg or os.environ.get('TREE_URL') or saved_url()
    if not url:
        fail("I don't know your tree's address yet. Run: python tree.py pull <address>  (e.g. 192.168.3.129)")
    if '://' not in url:
        url = 'http://' + url
    return url.rstrip('/')


def remember(**values):
    os.makedirs(DATA, exist_ok=True)
    data = saved()
    data.update(values)
    with open(TREE_FILE, 'w') as f:
        json.dump(data, f)


def api(url, path, method='GET', body=None, ctype='application/json', _retry=True):
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {'Content-Type': ctype} if data else {}
    password = os.environ.get('TREE_PASSWORD') or saved().get('password')
    if password:
        headers['X-Tree-Password'] = password
    req = urllib.request.Request(url + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 401 and _retry and sys.stdin.isatty():
            print('This tree has an upload password.' if not password else 'That password was wrong.')
            remember(password=getpass.getpass('Tree password: '))
            return api(url, path, method, body, ctype, _retry=False)
        if e.code == 401:
            fail('Wrong or missing upload password. Run this in a terminal to enter it, '
                 'or set TREE_PASSWORD.')
        fail('The tree answered {} for {} {}'.format(e.code, method, path))
    except (urllib.error.URLError, OSError) as e:
        fail("Couldn't reach the tree at {} ({}). Is it on and on the same Wi-Fi?".format(url, getattr(e, 'reason', e)))
    if resp.headers.get_content_type() == 'application/json' or raw[:1] in (b'{', b'['):
        try:
            return json.loads(raw)
        except ValueError:
            pass
    return raw.decode('utf-8', 'replace')


def find_script(name):
    for cand in (name, os.path.join(SCRIPTS, name), os.path.join(SCRIPTS, name + '.py')):
        if os.path.isfile(cand):
            return os.path.abspath(cand)
    fail("Can't find the script {!r}. Scripts live in scripts/, e.g. scripts/{}.py".format(name, name))


def check_syntax(path):
    with open(path, encoding='utf-8') as f:
        src = f.read()
    name = os.path.basename(path)
    try:
        compile(src, path, 'exec')
    except SyntaxError as e:
        fail('{} has a syntax error on line {}: {}'.format(name, e.lineno, e.msg))
    try:
        ast.parse(src, path, feature_version=TREE_PYTHON)
    except SyntaxError as e:
        fail('{} line {} uses Python syntax newer than the tree has (Python {}.{}): {}'.format(
            name, e.lineno, TREE_PYTHON[0], TREE_PYTHON[1], e.msg))
    return src


def script_env(path, backend):
    return dict(os.environ, TREE_BACKEND=backend, TREE_SCRIPT=path,
                PYTHONPATH=os.pathsep.join(filter(None, [SCRIPTS, os.environ.get('PYTHONPATH')])))


def dry_run(path, seconds):
    """Run a script with no lights for a few seconds. Fails loudly if it crashes."""
    name = os.path.basename(path)
    check_syntax(path)
    print('… running {} for {} s without lights'.format(name, seconds), flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        report, log = os.path.join(tmp, 'report.json'), os.path.join(tmp, 'output.txt')
        env = script_env(path, 'none')
        env['TREE_CHECK_FILE'] = report
        with open(log, 'w') as out:
            child = subprocess.Popen([sys.executable, path], env=env, cwd=os.path.dirname(path),
                                     stdout=out, stderr=subprocess.STDOUT)
            start = time.time()
            try:
                child.wait(timeout=seconds)
                ended = True
            except subprocess.TimeoutExpired:
                ended = False
                child.send_signal(signal.SIGINT)
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
            took = time.time() - start
        with open(log, encoding='utf-8', errors='replace') as f:
            output = f.read()
        try:
            with open(report) as f:
                frames = json.load(f)['frames']
        except (OSError, ValueError, KeyError):
            frames = None

    if ended and child.returncode != 0:
        print(output.rstrip()[-3000:], file=sys.stderr)
        missing = [l.split("'")[1] for l in output.splitlines()
                   if l.startswith('ModuleNotFoundError') and "'" in l]
        if missing:
            fail('{} needs the {} package: pip install {}'.format(name, missing[0], missing[0]))
        fail('{} crashed after {:.1f} s (the error is above)'.format(name, took))
    if frames == 0:
        fail("{} never called rt.show(), so the lights wouldn't change".format(name))
    if ended:
        print('! {} finished after {:.1f} s. Sequences usually loop forever; '
              'on the tree the lights stay on its last frame.'.format(name, took))
    else:
        rate = ' ({:.0f} frames a second)'.format(frames / took) if frames else ''
        ok('{} ran for {} s without errors{}'.format(name, seconds, rate))


def git_name():
    try:
        return subprocess.run(['git', 'config', 'user.name'], capture_output=True, text=True,
                              cwd=ROOT).stdout.strip() or None
    except OSError:
        return None


# ---- commands --------------------------------------------------------------

def cmd_pull(a):
    url = tree_url(a.address)
    data = api(url, '/api/coords/')
    if not isinstance(data, dict) or not data.get('coords'):
        fail("The tree doesn't have light positions yet: calibrate it at {}/calibrate".format(url))
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, 'coordinates.json'), 'w') as f:
        json.dump(data, f)
    remember(url=url)
    ok('Saved {} light positions to data/coordinates.json'.format(len(data['coords'])))
    ok('Remembered the tree at {}'.format(url))

    if a.scripts:
        listing = api(url, '/api/script/')
        for item in listing.get('items') or [{'file': f} for f in listing['scripts']]:
            dest = os.path.join(SCRIPTS, item['file'])
            if os.path.exists(dest) and not a.force:
                print('  skipped {} (already here; --force to overwrite)'.format(item['file']))
                continue
            with open(dest, 'w', encoding='utf-8') as f:
                f.write(api(url, '/api/script/' + item['file']))
            meta = {k: item[k] for k in ('title', 'author', 'description', 'added', 'tags')
                    if item.get(k)}
            if item.get('has_meta'):
                with open(dest[:-3] + '.json', 'w', encoding='utf-8') as f:
                    json.dump(meta, f, indent=2, ensure_ascii=False)
                    f.write('\n')
            print('  pulled ' + item['file'])


def run_local(a, backend):
    path = find_script(a.script)
    check_syntax(path)
    env = script_env(path, backend)
    if backend == 'live':
        env['TREE_URL'] = tree_url(a.tree)
    if backend == 'sim' and a.no_browser:
        env['TREE_SIM_OPEN'] = '0'
    child = subprocess.Popen([sys.executable, path], env=env, cwd=os.path.dirname(path))
    # Ctrl+C reaches the script too: let it finish cleanly (it turns the lights off).
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sys.exit(child.wait())


def cmd_check(a):
    dry_run(find_script(a.script), a.seconds)


def cmd_sim(a):
    run_local(a, 'sim')


def cmd_live(a):
    run_local(a, 'live')


def cmd_send(a):
    url = tree_url(a.tree)
    path = find_script(a.script)
    src = check_syntax(path)
    name = os.path.basename(path)
    if name.startswith('_'):
        fail('Files starting with _ are helpers, not sequences. Rename it first.')
    if not a.no_check:
        dry_run(path, 3)
    api(url, '/api/script/' + name, 'POST', src.encode('utf-8'), 'text/plain;charset=utf-8')
    meta_path = path[:-3] + '.json'
    if os.path.isfile(meta_path):
        with open(meta_path, encoding='utf-8') as f:
            api(url, '/api/script/meta/' + name, 'PUT', json.load(f))
    ok('Uploaded {}{}'.format(name, ' with its metadata' if os.path.isfile(meta_path) else ''))
    if not a.no_play:
        api(url, '/api/script/' + name, 'PUT')
        ok('Playing it on the tree')


def cmd_list(a):
    url = tree_url(a.tree)
    data = api(url, '/api/script/')
    items = data.get('items') or [{'file': f, 'title': f} for f in data['scripts']]
    for i in items:
        mark = '▶' if i['file'] == data.get('running') else ' '
        who = ' by ' + i['author'] if i.get('author') else ''
        print('{} {:<22} {}{}'.format(mark, i['file'], i.get('title', ''), who))


def cmd_play(a):
    url = tree_url(a.tree)
    name = a.name if a.name.endswith('.py') else a.name + '.py'
    api(url, '/api/script/' + name, 'PUT')
    ok('Playing ' + name)


def cmd_stop(a):
    url = tree_url(a.tree)
    running = api(url, '/api/script/').get('running')
    if not running:
        ok('Nothing is playing')
        return
    api(url, '/api/script/' + running, 'DELETE')
    ok('Stopped ' + running)


def cmd_new(a):
    name = a.name[:-3] if a.name.endswith('.py') else a.name
    if not name.replace('_', '').replace('-', '').isalnum():
        fail('Use letters, numbers, - and _ in the name, e.g. python tree.py new snow_globe')
    path = os.path.join(SCRIPTS, name + '.py')
    if os.path.exists(path):
        fail('scripts/{}.py already exists'.format(name))
    with open(os.path.join(SCRIPTS, '_template.py'), encoding='utf-8') as f:
        src = f.read().replace('NAME', name)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(src)
    meta = {
        'title': name.replace('_', ' ').replace('-', ' ').capitalize(),
        'author': a.author or git_name() or 'anonymous',
        'description': '',
        'added': datetime.date.today().isoformat(),
        'tags': [],
    }
    with open(path[:-3] + '.json', 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
        f.write('\n')
    ok('Created scripts/{0}.py and scripts/{0}.json (title, author, description)'.format(name))
    print('  Next: python tree.py sim scripts/{}.py'.format(name))


def main():
    p = argparse.ArgumentParser(
        prog='python tree.py',
        description='Write, preview and play light sequences on the tree.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='First time? Start with:  python tree.py pull <tree-address>   then   python tree.py new my_lights')
    sub = p.add_subparsers(dest='cmd', metavar='COMMAND')

    def add(name, fn, help_, script=False, tree=True):
        s = sub.add_parser(name, help=help_, description=help_)
        if script:
            s.add_argument('script', help='the script, e.g. scripts/candy_cane.py')
        if tree:
            s.add_argument('--tree', metavar='ADDRESS', help='tree address (default: the one from `pull`)')
        s.set_defaults(fn=fn)
        return s

    s = add('pull', cmd_pull, "fetch the tree's light positions into data/coordinates.json", tree=False)
    s.add_argument('address', nargs='?', help='tree address, e.g. 192.168.3.129 (remembered for next time)')
    s.add_argument('--scripts', action='store_true', help="also download the tree's scripts")
    s.add_argument('--force', action='store_true', help='with --scripts: overwrite local copies')

    s = add('new', cmd_new, 'start a new script from the template', tree=False)
    s.add_argument('name', help='e.g. snow_globe')
    s.add_argument('--author', help='your name (default: your git user.name)')

    s = add('sim', cmd_sim, 'preview a script in a 3D simulator in your browser', script=True, tree=False)
    s.add_argument('--no-browser', action='store_true', help="don't open a browser tab")
    s = add('check', cmd_check, 'run a script for a few seconds without lights, to catch crashes',
            script=True, tree=False)
    s.add_argument('--seconds', type=int, default=5)
    add('live', cmd_live, 'run a script here and show it on the real tree', script=True)
    s = add('send', cmd_send, 'upload a script (and its .json) to the tree and play it', script=True)
    s.add_argument('--no-play', action='store_true', help='upload only')
    s.add_argument('--no-check', action='store_true', help="skip the 3-second test run")
    add('list', cmd_list, 'list the scripts on the tree')
    s = add('play', cmd_play, 'play a script that is already on the tree')
    s.add_argument('name')
    add('stop', cmd_stop, 'stop whatever is playing')

    a = p.parse_args()
    if not a.cmd:
        p.print_help()
        return
    a.fn(a)


if __name__ == '__main__':
    main()
