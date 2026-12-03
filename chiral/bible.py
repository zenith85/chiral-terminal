"""Bibles: an encrypted map of class names for each project, which AI agents follow when you have faith.

When an agent opens, Chiral asks "Do we have faith in the bible?". Yes: the project's bible is created
if it does not exist yet, and the agent is told to name every class it creates from it. The agent runs
`bible name openTheFridge` and gets back the code to use as the class name: OTF, the initials. When
OTF is taken by another name (OnTheFridge), the next one is OTF_a, then OTF_b ... The same descriptive
name always gets the same code back. No: a normal agent.

A bible is a Markdown table, stored encrypted (Fernet) as <config>/chiral/bibles/<project>_bible.md.
The key is <config>/chiral/bible.key, readable only by you. <project> is the git repository's folder
name, or the folder's own name outside git. Shift+↑ → "bibles" lists every map.

    python3 -m chiral.bible name <DescriptiveName> [--project P]   print the code (adds it when new)
    python3 -m chiral.bible find <code or name>    [--project P]   look a name up
    python3 -m chiral.bible show                   [--project P]   the project's whole map
    python3 -m chiral.bible list [project]                         every bible (or one), as tables
The project defaults to $CHIRAL_BIBLE (set in agent windows), else the current folder's project.
"""
import contextlib
import datetime
import fcntl
import os
import re
import subprocess
import sys

from cryptography.fernet import Fernet, InvalidToken

from .config import CONFIG_DIR

DIR = os.path.join(CONFIG_DIR, 'bibles')
KEY_PATH = os.path.join(CONFIG_DIR, 'bible.key')
SUFFIX = '_bible.md'
_ROW = re.compile(r'^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*$')


# --- naming ---
def project_of(folder):
    """The project a folder belongs to: its git repository's folder name, else its own name."""
    folder = os.path.abspath(folder or os.getcwd())
    try:
        top = subprocess.run(['git', '-C', folder, 'rev-parse', '--show-toplevel'], capture_output=True,
                             text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        top = ''
    name = os.path.basename(top or folder.rstrip('/')) or 'root'
    return re.sub(r'[^\w.-]+', '_', name)


def initials(name):
    """openTheFridge, OnTheFridge, open_the_fridge → OTF. Digits stay whole: Vector3D → V3D."""
    words = re.findall(r'[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+', name)
    code = ''.join(w if w.isdigit() else w[0].upper() for w in words)
    if not code:
        raise ValueError('no letters in %r' % name)
    return code if code[0].isalpha() else 'C' + code         # a class name cannot start with a digit


def _suffix(n):
    """0 → a, 25 → z, 26 → aa ..."""
    s = ''
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(ord('a') + r) + s
    return s


def next_code(base, taken):
    if base not in taken:
        return base
    n = 0
    while '%s_%s' % (base, _suffix(n)) in taken:
        n += 1
    return '%s_%s' % (base, _suffix(n))


# --- storage ---
def _key():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    if not os.path.exists(KEY_PATH):
        fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(Fernet.generate_key())
    with open(KEY_PATH, 'rb') as f:
        return Fernet(f.read().strip())


def path(project):
    return os.path.join(DIR, project + SUFFIX)


def projects():
    try:
        return sorted(f[:-len(SUFFIX)] for f in os.listdir(DIR) if f.endswith(SUFFIX))
    except OSError:
        return []


@contextlib.contextmanager
def _locked(project):
    os.makedirs(DIR, exist_ok=True)
    with open(os.path.join(DIR, '.%s.lock' % project), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read(project):
    """[(code, name, added)], oldest first. [] when the project has no bible."""
    try:
        with open(path(project), 'rb') as f:
            text = _key().decrypt(f.read()).decode()
    except FileNotFoundError:
        return []
    except InvalidToken:
        raise SystemExit('chiral bible: %s cannot be decrypted with %s' % (path(project), KEY_PATH))
    rows = []
    for line in text.splitlines():
        m = _ROW.match(line)
        if m and m.group(1) not in ('Code', '---'):
            rows.append(m.groups())
    return rows


def markdown(project, rows):
    out = ['# %s bible' % project, '',
           'Class names in %s follow this map: the code is the class name, the name is what it means.' % project,
           '', '| Code | Name | Added |', '|---|---|---|']
    out += ['| %s | %s | %s |' % r for r in rows]
    return '\n'.join(out) + '\n'


def _write(project, rows):
    os.makedirs(DIR, exist_ok=True)
    tmp = path(project) + '.tmp'
    with open(tmp, 'wb') as f:
        f.write(_key().encrypt(markdown(project, rows).encode()))
    os.replace(tmp, path(project))


def ensure(project):
    """Creates an empty bible for the project when it has none."""
    with _locked(project):
        if not os.path.exists(path(project)):
            _write(project, [])
    return path(project)


def name(project, descriptive):
    """The code for a descriptive class name: the same one as before, or a new one added to the bible."""
    descriptive = descriptive.strip()
    with _locked(project):
        rows = read(project)
        for code, nm, _ in rows:
            if nm == descriptive:
                return code
        code = next_code(initials(descriptive), {r[0] for r in rows})
        rows.append((code, descriptive, datetime.date.today().isoformat()))
        _write(project, rows)
        return code


def find(project, what):
    w = what.strip().lower()
    return [r for r in read(project) if r[0].lower() == w or w in r[1].lower()]


# --- showing ---
def table(project, rows, colour=False):
    bold, dim, acc, off = ('\033[1m', '\033[2m', '\033[36m', '\033[0m') if colour else ('',) * 4
    lines = ['%s%s_bible%s %s(%d name%s)%s' % (bold + acc, project, off, dim, len(rows),
                                                '' if len(rows) == 1 else 's', off)]
    if not rows:
        lines.append('  %sempty: no classes named yet%s' % (dim, off))
        return '\n'.join(lines)
    cw = max(4, *(len(r[0]) for r in rows))
    nw = max(4, *(len(r[1]) for r in rows))
    lines.append('  %s%-*s  %-*s  %s%s' % (dim, cw, 'code', nw, 'name', 'added', off))
    for code, nm, added in rows:
        lines.append('  %s%-*s%s  %-*s  %s%s%s' % (bold, cw, code, off, nw, nm, dim, added, off))
    return '\n'.join(lines)


def main(argv):
    args = list(argv)
    project = None
    if '--project' in args:
        i = args.index('--project')
        project = args[i + 1]
        del args[i:i + 2]
    project = project or os.environ.get('CHIRAL_BIBLE') or project_of(os.getcwd())
    cmd = args[0] if args else 'show'
    colour = sys.stdout.isatty() or os.environ.get('CHIRAL_BIBLE_COLOUR') == '1'
    if cmd == 'name' and len(args) == 2:
        print(name(project, args[1]))
    elif cmd == 'find' and len(args) == 2:
        rows = find(project, args[1])
        print(table(project, rows, colour) if rows else 'not in the %s bible: %s' % (project, args[1]))
        return 0 if rows else 1
    elif cmd == 'show':
        print(table(project, read(project), colour))
    elif cmd == 'list':
        names = args[1:] or projects()
        if not names:
            print('No bibles yet. Answer Yes to "Do we have faith in the bible?" when an AI agent opens.')
        print('\n\n'.join(table(p, read(p), colour) for p in names))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
