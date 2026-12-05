#!/usr/bin/env python3
# SPDX-License-Identifier: LicenseRef-NL-NC
# Copyright (c) 2026 Nique_372 and Leo. NL-NC License: https://forge.mql5.io/nique_372/TSNReposIndex/src/branch/main/Licenses/LICENSE-NL-NC
"""
bundle.py - amalgama un arbol de .mqh en un solo archivo (single header).

  python bundle.py Src/JsonFull.mqh -o JsonSingleHeaderFull.mqh -I ".../MQL5/Include" --only TSN --title JsonParserByLeo --version 1.2.3

Opciones:
  -I RUTA         carpeta raiz de busqueda de includes (repetible)
  -D NAME[=VAL]   define para evaluar condicionales que contienen #include
  --only PREFIJO  si hay -I a MQL5/Include, solo amalgama los includes <...>
                  cuyo primer directorio sea PREFIJO (repetible). Los demas
                  <...> quedan intactos. Ej: --only TSN
  --both          no elige rama: expande los includes dentro de TODAS las ramas
  --overrides f   JSON {"ruta/parcial.mqh": "mac_roman"} para forzar codificacion
  --after BUNDLE  bundle previo del que depende este

Licencias y reproducibilidad (puerta de calidad, falla con codigo 2):
  - Cada repo que aporta archivos debe tener LICENSE y su licencia debe estar en --allow (por defecto NL-NC,MIT).
  - Los archivos incluidos no pueden tener cambios sin commitear y el repo no puede tener commits sin publicar
    (el bundle debe ser reproducible desde lo que esta en el remoto). --lenient lo baja a avisos.
  - La cabecera del bundle lista los componentes (licencia, commit, archivos) y copia sus LICENSE.
  --title T / --version V   texto de la cabecera
  --allow A,B               licencias permitidas
  --lenient                 avisos en vez de errores en la comprobacion de git
Verificaciones adicionales:
  - Falla (codigo 3) si queda un include <PREFIJO\...> sin resolver (con --only).
  - --metaeditor EXE [--smoke "codigo"]: compila un .mq5 aislado que solo incluye el bundle; falla (codigo 4) si da errores.
  --no-side-files           no escribe .manifest ni .report.txt (en CI)
La primera linea del bundle es "// @generated ..." para que las herramientas (license_sync, Doxygen via EXCLUDE) lo salten.
"""
import re, os, sys, json, argparse, subprocess, tempfile, shutil
from pathlib import Path

NL   = re.compile(r'\r\n|\r|\n')
DIR  = re.compile(r'^\s*#\s*(\w+)\s*(.*)$', re.S)
INC  = re.compile(r'^\s*#\s*include\s+(.*)$', re.S)
WORD = re.compile(r'[a-záéíóúñüàèìòùâêîôûç]{2,}', re.I)


def clean(s):
    s = re.sub(r'/\*.*?\*/', '', s, flags=re.S)
    return re.sub(r'//.*', '', s).strip()


# ---------------------------------------------------------------- codificación
def score(t):
    return len(WORD.findall(t)) - t.count('\ufffd') * 10


def decode(p, ov):
    b = p.read_bytes()
    pp = p.as_posix().lower()
    forced = next((v for k, v in ov.items()
                   if pp.endswith(k.replace('\\', '/').lower())), None)
    if forced:
        return b.decode(forced, errors='replace'), forced + '(override)'
    if b.startswith(b'\xef\xbb\xbf'):
        return b[3:].decode('utf-8', errors='replace'), 'utf-8-bom'
    if b.startswith(b'\xff\xfe'):
        return b[2:].decode('utf-16-le', errors='replace'), 'utf-16le-bom'
    if b.startswith(b'\xfe\xff'):
        return b[2:].decode('utf-16-be', errors='replace'), 'utf-16be-bom'
    head = b[:400]
    if b'\x00' in head:
        enc = 'utf-16-le' if head[1::2].count(0) > head[0::2].count(0) else 'utf-16-be'
        return b.decode(enc, errors='replace'), enc + '-sinbom'
    if all(c < 128 for c in b):
        return b.decode('ascii'), 'ascii'
    try:
        return b.decode('utf-8'), 'utf-8'
    except UnicodeDecodeError:
        pass
    if re.search(rb'\r(?!\n)', b) and b'\n' not in b:
        return b.decode('mac_roman'), 'mac_roman(CR) ?'
    win = b.decode('cp1252', errors='replace')
    mac = b.decode('mac_roman')
    return (mac, 'mac_roman ?') if score(mac) > score(win) else (win, 'cp1252 ?')


# ---------------------------------------------------------------- parseo
def logical_lines(text):
    """Une continuaciones '\\' de directivas. Devuelve [(raw, logico)]."""
    ls = NL.sub('\n', text).split('\n')
    out = []
    i = 0
    while i < len(ls):
        raw = ls[i]
        lg = raw
        if raw.lstrip().startswith('#'):
            while lg.rstrip().endswith('\\') and i + 1 < len(ls):
                i += 1
                raw += '\n' + ls[i]
                lg = lg.rstrip()[:-1] + ' ' + ls[i]
        out.append((raw, lg))
        i += 1
    return out


def parse(items, i=0):
    nodes = []
    while i < len(items):
        raw, lg = items[i]
        m = DIR.match(lg)
        kw = m.group(1) if m else None
        if kw in ('else', 'elif', 'endif'):
            return nodes, i
        if kw in ('if', 'ifdef', 'ifndef'):
            br = [[kw, clean(m.group(2)), raw, None]]
            endraw = '#endif'
            i += 1
            while True:
                kids, i = parse(items, i)
                br[-1][3] = kids
                if i >= len(items):
                    break
                r2, l2 = items[i]
                m2 = DIR.match(l2)
                k2 = m2.group(1)
                if k2 == 'endif':
                    endraw = r2
                    i += 1
                    break
                br.append([k2, clean(m2.group(2)), r2, None])
                i += 1
            nodes.append(('cond', br, endraw))
        else:
            nodes.append(('line', raw, lg))
            i += 1
    return nodes, i


def parse_all(items):
    nodes, i = parse(items)
    while i < len(items):                      # #else/#endif huérfanos
        nodes.append(('line', items[i][0], items[i][1]))
        i += 1
        more, i = parse(items, i)
        nodes += more
    return nodes


def has_inc(n):
    if n[0] == 'line':
        return bool(INC.match(n[2]))
    return any(has_inc(k) for b in n[1] for k in b[3])


def is_guard(b):
    for k in b[3]:
        if k[0] == 'line' and (k[2].strip() == '' or k[2].strip().startswith('//')):
            continue
        return (k[0] == 'line' and
                re.match(r'\s*#\s*define\s+' + re.escape(b[1]) + r'\b', k[2]) is not None)
    return False


def dump(n, out):
    if n[0] == 'line':
        out.append(n[1])
        return
    for b in n[1]:
        out.append(b[2])
        for k in b[3]:
            dump(k, out)
    out.append(n[2])


# ---------------------------------------------------------------- rutas
def find_ci(base, rel):
    cur = Path(base)
    for part in rel.split('/'):
        if part in ('', '.'):
            continue
        if part == '..':
            cur = cur.parent
            continue
        try:
            names = {n.lower(): n for n in os.listdir(cur)}
        except OSError:
            return None
        n = names.get(part.lower())
        if n is None:
            return None
        cur = cur / n
    return cur.resolve() if cur.is_file() else None


# ---------------------------------------------------------------- bundler
class Bundler:
    def __init__(s, roots, defs, ov, provided, both, only=()):
        s.roots, s.defs, s.ov, s.provided, s.both = roots, defs, ov, provided, both
        s.only = {o.lower() for o in only}
        s.seen, s.stack, s.out = set(), set(), []
        s.report, s.unresolved, s.unknown = [], set(), set()

    def resolve(s, kind, name, cur_dir):
        name = re.sub(r'[\\/]+', '/', name.strip())
        if s.only and kind == '<' and name.split('/')[0].lower() not in s.only:
            return None
        bases = ([cur_dir] + s.roots) if kind == '"' else (s.roots + [cur_dir])
        for b in bases:
            h = find_ci(b, name)
            if h:
                return h
        return None

    def inc_target(s, arg):
        arg = clean(arg)
        if arg and arg[0] not in '<"':
            arg = s.defs.get(arg, arg).strip()          # #include MACRO
        m = re.match(r'([<"])\s*([^>"]+?)\s*[>"]', arg)
        return m.groups() if m else None

    def eval_expr(s, e):
        e = re.sub(r'defined\s*\(\s*(\w+)\s*\)|defined\s+(\w+)',
                   lambda m: '1' if (m.group(1) or m.group(2)) in s.defs else '0', e)
        e = e.replace('&&', ' and ').replace('||', ' or ')
        e = re.sub(r'!(?!=)', ' not ', e)

        def ident(m):
            n = m.group(0)
            if n in ('and', 'or', 'not'):
                return n
            v = s.defs.get(n)
            if v is None:
                s.unknown.add(n)
                return '0'
            return v.strip() if re.fullmatch(r'-?\d+', v.strip()) else '1'

        e = re.sub(r'\b[A-Za-z_]\w*', ident, e)
        try:
            return bool(eval(e, {'__builtins__': {}}))
        except Exception:
            print('AVISO: no pude evaluar "%s"' % e, file=sys.stderr)
            return False

    def test(s, b):
        kw, arg = b[0], b[1]
        if kw == 'ifdef':
            return arg in s.defs
        if kw == 'ifndef':
            return arg not in s.defs
        if kw == 'else':
            return True
        return s.eval_expr(arg)

    def emit_file(s, p, under_cond):
        if p in s.seen or p in s.provided or p in s.stack:
            return
        if not under_cond:
            s.seen.add(p)
        s.stack.add(p)
        text, enc = decode(p, s.ov)
        s.report.append((str(p), enc, any(ord(c) > 127 for c in text)))
        s.out.append('//==== BEGIN ' + p.name + ' ====')
        s.walk(parse_all(logical_lines(text)), p, under_cond)
        s.out.append('//==== END ' + p.name + ' ====')
        s.stack.discard(p)

    def walk(s, nodes, cur, uc):
        for n in nodes:
            if n[0] == 'line':
                s.line(n, cur, uc)
            else:
                s.cond(n, cur, uc)

    def line(s, n, cur, uc):
        _, raw, lg = n
        m = INC.match(lg)
        if m:
            r = s.inc_target(m.group(1))
            t = s.resolve(r[0], r[1], cur.parent) if r else None
            if t:
                s.emit_file(t, uc)
            else:
                s.unresolved.add(clean(lg))
                s.out.append(raw)                       # estándar o no encontrado
            return
        d = DIR.match(lg)
        if d and d.group(1) == 'define':
            m2 = re.match(r'(\w+)(\(.*?\))?\s*(.*)', clean(d.group(2)), re.S)
            if m2 and not m2.group(2):
                s.defs[m2.group(1)] = m2.group(3).strip()
        elif d and d.group(1) == 'undef':
            s.defs.pop(clean(d.group(2)), None)
        s.out.append(raw)

    def cond(s, n, cur, uc):
        _, br, endraw = n
        if len(br) == 1 and br[0][0] == 'ifndef' and is_guard(br[0]):   # include guard
            s.out.append(br[0][2])
            s.walk(br[0][3], cur, uc)
            s.out.append(endraw)
            return
        if not has_inc(n):                                              # no toca includes
            dump(n, s.out)
            return
        if s.both:
            for b in br:
                s.out.append(b[2])
                s.walk(b[3], cur, True)
            s.out.append(endraw)
            return
        for b in br:                                                    # elige rama
            if s.test(b):
                s.walk(b[3], cur, uc)
                return


# ---------------------------------------------------------------- licencias / git
LIC_RX = [('NL-ND-P', r'NL-ND-P'), ('NL-ND', r'NL-ND\b'), ('NL-NC', r'NL-NC'),
          ('AFS', r'\bAFS\b|App Final Simple'), ('MIT', r'MIT License|Permission is hereby granted'),
          ('ARR', r'All Rights Reserved')]
SPDX = {'NL-NC': 'LicenseRef-NL-NC', 'NL-ND': 'LicenseRef-NL-ND', 'NL-ND-P': 'LicenseRef-NL-ND-P',
        'AFS': 'LicenseRef-AFS', 'MIT': 'MIT', 'ARR': 'LicenseRef-ARR'}
STUB_LINE = re.compile(r'#\s*(property|include|ifndef|define|endif|pragma)\b')


def git(root, *args):
    r = subprocess.run(['git', '-C', str(root)] + list(args), capture_output=True, text=True)
    return r.returncode, r.stdout.strip()


def repo_root(p):
    for d in [p.parent] + list(p.parent.parents):
        if (d / '.git').exists():
            return d
    return None


def repo_name(root):
    """Nombre del repo: el de la URL de origin (un checkout de CI vive en una carpeta con otro nombre); si no, el de la carpeta."""
    rc, url = git(root, 'config', '--get', 'remote.origin.url')
    if rc == 0 and url:
        n = re.sub(r'\.git$', '', re.split(r'[/\\]', url.rstrip('/'))[-1])
        if n:
            return n
    return root.name


def license_of(root):
    f = root / 'LICENSE'
    if not f.exists():
        return None, ''
    text = decode(f, {})[0]
    for name, rx in LIC_RX:
        if re.search(rx, text):
            return name, text
    return 'otra', text


def is_stub(text):
    """Archivo de reenvio (solo #include/#property/guard), p. ej. los de MQL5/Include/TSN."""
    body = [l.strip() for l in clean(text).split('\n') if l.strip()]
    return all(STUB_LINE.match(l) for l in body)


def components(b):
    comps, stubs, orphans = {}, 0, []
    for p, _enc, _na in b.report:
        P = Path(p)
        if is_stub(NL.sub('\n', decode(P, {})[0])):   # reenvios (Include/TSN/...): no aportan codigo ni licencia
            stubs += 1
            continue
        root = repo_root(P)
        if root is None:
            orphans.append(P)
            continue
        comps.setdefault(root, []).append(P)
    return comps, stubs, orphans


def gate(comps, orphans, allow, lenient):
    errs, warns, info = [], [], []
    for root in sorted(comps, key=lambda r: repo_name(r).lower()):
        name, files = repo_name(root), comps[root]
        lic, text = license_of(root)
        if lic is None:
            errs.append('%s: no tiene LICENSE' % name)
        elif lic not in allow:
            errs.append('%s: la licencia %s no permite amalgamar (permitidas: %s)' % (name, lic, ', '.join(allow)))
        _, head = git(root, 'rev-parse', '--short', 'HEAD')
        rels = [os.path.relpath(str(f), str(root)) for f in files]
        _, st = git(root, 'status', '--porcelain', '--', *rels)
        dirty = [l[3:] for l in st.splitlines() if l.strip()]
        if dirty:
            (warns if lenient else errs).append('%s: archivos incluidos con cambios sin commitear: %s' % (name, ', '.join(dirty[:5])))
        rc, ahead = git(root, 'rev-list', '--count', '@{u}..HEAD')
        if rc != 0:
            warns.append('%s: sin upstream, no puedo comprobar que este publicado' % name)
        elif ahead != '0':
            (warns if lenient else errs).append('%s: %s commit(s) sin publicar (hacer push): el bundle no seria reproducible' % (name, ahead))
        info.append((name, lic or '?', head or '?', len(files), text))
    for o in orphans:
        errs.append('archivo sin repo git que no es un reenvio: %s' % o)
    return errs, warns, info


def make_header(title, version, info, stubs):
    exprs = sorted({SPDX.get(l, 'LicenseRef-' + l) for _n, l, _h, _c, _t in info})
    L = ['// @generated by TSNReposIndex/Tools/bundle.py - DO NOT EDIT (se regenera en cada release)',
         '// ' + title + (' ' + version if version else '') + ' - single header',
         '//',
         '// SPDX-License-Identifier: ' + ' AND '.join(exprs),
         '//',
         '// Este archivo amalgama los componentes de abajo. Cada uno conserva su licencia y a sus autores originales;',
         '// redistribuirlo exige mantener este aviso y los textos de licencia (no se puede cobrar por la redistribucion).',
         '//',
         '//   %-24s %-9s %-9s %s' % ('Componente', 'Licencia', 'Commit', 'Archivos')]
    for n, l, h, c, _t in info:
        L.append('//   %-24s %-9s %-9s %d' % (n, l, h, c))
    for n, l, _h, _c, t in info:
        L += ['//', '// ---- LICENSE de %s (%s) ----' % (n, l)]
        if t and len(t) <= 4000:
            L += ['// ' + x.rstrip() if x.strip() else '//' for x in NL.sub('\n', t).split('\n')]
        else:
            L.append('// (texto completo en el LICENSE de ese repositorio)')
    return L


def smoke(metaeditor, out, body):
    tmp = Path(tempfile.mkdtemp(prefix='bundle_smoke_'))
    try:
        shutil.copy(str(out), str(tmp / out.name))
        (tmp / 'T.mq5').write_text('#property strict\r\n#include "%s"\r\nvoid OnStart()\r\n {\r\n  %s\r\n }\r\n' % (out.name, body), encoding='utf-8')
        log = tmp / 'T.log'
        q = chr(34)
        cmd = q + metaeditor + q + ' /compile:' + q + str(tmp / 'T.mq5') + q + ' /log:' + q + str(log) + q
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
        if not log.exists():
            return None, ['sin log de MetaEditor']
        t = log.read_bytes().decode('utf-16', errors='replace')
        res = [l for l in t.splitlines() if l.startswith('Result')]
        n = int(re.search(r'(\d+) errors', res[0]).group(1)) if res else -1
        det = [l for l in t.splitlines() if ' : error ' in l][:8]
        return n, det
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('entry')
    ap.add_argument('-o', '--out', required=True)
    ap.add_argument('-I', dest='roots', action='append', default=[])
    ap.add_argument('-D', dest='defs', action='append', default=[])
    ap.add_argument('--after', action='append', default=[])
    ap.add_argument('--only', action='append', default=[])
    ap.add_argument('--overrides')
    ap.add_argument('--both', action='store_true')
    ap.add_argument('--title')
    ap.add_argument('--version', default='')
    ap.add_argument('--allow', default='NL-NC,MIT')
    ap.add_argument('--lenient', action='store_true')
    ap.add_argument('--no-side-files', action='store_true')
    ap.add_argument('--metaeditor')
    ap.add_argument('--smoke', default='')
    a = ap.parse_args()

    defs = {'__MQL5__': '1', '__MQL__': '1'}
    for d in a.defs:
        k, _, v = d.partition('=')
        defs[k] = v or '1'
    ov = json.loads(Path(a.overrides).read_text(encoding='utf-8')) if a.overrides else {}

    provided, head = set(), []
    for prev in a.after:
        mf = Path(prev + '.manifest')
        provided |= {Path(l) for l in mf.read_text(encoding='utf-8').splitlines() if l.strip()}
        head.append('#include "' + Path(prev).name + '"')

    b = Bundler([Path(r).resolve() for r in a.roots], defs, ov, provided, a.both, a.only)
    b.emit_file(Path(a.entry).resolve(), False)

    # ---- puerta de licencias / git
    allow = [x.strip() for x in a.allow.split(',') if x.strip()]
    comps, stubs, orphans = components(b)
    errs, warns, info = gate(comps, orphans, allow, a.lenient)
    for w in warns:
        print('AVISO:', w, file=sys.stderr)
    if errs:
        for e in errs:
            print('ERROR:', e, file=sys.stderr)
        sys.exit(2)

    # ---- includes que debian resolverse
    if a.only:
        rx = re.compile(r'<\s*(%s)[\\/]' % '|'.join(re.escape(o) for o in a.only), re.I)
        bad = sorted(u for u in b.unresolved if rx.search(u))
        if bad:
            print('ERROR: includes sin resolver (quedaria un #include <...> roto en el single header):', file=sys.stderr)
            for u in bad:
                print('  ', u, file=sys.stderr)
            sys.exit(3)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    g = 'BUNDLE_' + re.sub(r'\W', '_', out.stem.upper()) + '_MQH'
    title = a.title or out.stem
    pre = make_header(title, a.version, info, stubs) + ['', '#ifndef ' + g, '#define ' + g, '']
    for d in a.defs:
        k, _, v = d.partition('=')
        pre.append('#define ' + k + ((' ' + v) if v else ''))
    pre += head + ['']
    data = '\r\n'.join(pre + b.out + ['#endif'])
    data = re.sub(r'\r?\n', '\r\n', data)   # las continuaciones de macros traen LF sueltos: todo CRLF
    out.write_bytes(data.encode('utf-8-sig'))

    if not a.no_side_files:
        Path(str(out) + '.manifest').write_text('\n'.join(map(str, sorted(b.seen))), encoding='utf-8')
        rep = []
        for p, e, na in b.report:
            rep.append('%-22s %-9s %s' % (e, 'NO-ASCII' if na else '', p))
        rep += ['', '--- includes NO resueltos (estandar de MetaQuotes o rutas rotas) ---']
        rep += sorted(b.unresolved)
        rep += ['', '--- macros desconocidas en condicionales (tratadas como 0) ---']
        rep += sorted(b.unknown)
        Path(str(out) + '.report.txt').write_text('\n'.join(rep), encoding='utf-8')

    print('%d archivos (%d componentes, %d reenvios) -> %s' % (len(b.report), len(comps), stubs, out))
    for n, l, h, c, _t in info:
        print('  %-24s %-8s %-9s %3d archivos' % (n, l, h, c))

    # ---- compilacion aislada
    if a.metaeditor:
        n, det = smoke(a.metaeditor, out, a.smoke)
        if n is None or n != 0:
            print('ERROR: la compilacion aislada del bundle fallo (%s errores)' % n, file=sys.stderr)
            for l in det:
                print('  ', l, file=sys.stderr)
            sys.exit(4)
        print('compilacion aislada: 0 errores')


if __name__ == '__main__':
    main()
