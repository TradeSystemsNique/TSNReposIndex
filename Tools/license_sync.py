"""Migra / sincroniza la licencia de un repo del ecosistema TSN.

Uso:
    python license_sync.py <repo_dir> [--to NL-NC|AFS] [--apply]

Sin --apply solo informa (dry-run). Es idempotente: se puede repetir sin efecto.

Que hace:
  1. LICENSE : NL-NC / NL-ND -> NL-NC : cambia el nombre, quita el parentesis "(No LLM - ...)" y usa la URL canonica
                                         (sin .md). AFS: copia el LICENSE de un repo AFS de referencia (--license-from).
  2. README  : badge de licencia (NL-ND / NL-NC -> destino).
  3. .mqh/.mq5 : cabecera SPDX + enlace. Dentro del bloque Doxygen `@file` si existe (@par License);
                 si no, 2 lineas `//` justo despues del ultimo #property. Si el archivo ya tiene una cabecera
                 de OTRA licencia, la reemplaza.

Omite: archivos sin trackear o con cambios sin commitear (no pisa tu trabajo en curso), .git, Old, node_modules, .vs, archivos generados (la palabra "generated" en las primeras lineas),
y archivos que no son UTF-8.
NO usar sobre repos NL-ND-P (de pago) sin revisar: este script no los trata.
"""
import os, re, subprocess, sys

NL_URL = 'https://forge.mql5.io/nique_372/TSNReposIndex/src/branch/main/Licenses/LICENSE-NL-NC'
AFS_URL = 'https://forge.mql5.io/nique_372/TSNReposIndex/src/branch/main/Licenses/LICENSE-APP-FINAL-SIMPLE.md'
TARGETS = {
    'NL-NC': {'name': 'NL-NC', 'spdx': 'LicenseRef-NL-NC', 'url': NL_URL, 'badge': 'NL--NC-yellow'},
    'AFS': {'name': 'AFS', 'spdx': 'LicenseRef-AFS', 'url': AFS_URL, 'badge': 'AFS-orange'},
}
BADGES = ('NL--NC-yellow', 'NL--ND-red', 'AFS-orange')
SKIP_DIRS = {'.git', 'Old', 'node_modules', '.vs'}
MARK = 'SPDX-License-Identifier'


def git_sets(repo):
    """(tracked, dirty): rutas relativas (con /) de archivos versionados y de los que tienen cambios sin commitear."""
    def run(*args):
        r = subprocess.run(['git', '-C', repo] + list(args), capture_output=True)
        return r.stdout.decode('utf-8', errors='replace') if r.returncode == 0 else None
    out = run('ls-files', '-z')
    if out is None:
        return None, set()
    tracked = {x for x in out.split('\0') if x}
    st = run('status', '--porcelain', '-z') or ''
    dirty = set()
    for ent in st.split('\0'):
        if len(ent) > 3:
            dirty.add(ent[3:])
    return tracked, dirty


def rd(path):
    raw = open(path, 'rb').read()
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        return None, None, 'utf16'
    bom = raw.startswith(b'\xef\xbb\xbf')
    try:
        s = raw[3:].decode('utf-8') if bom else raw.decode('utf-8')
    except UnicodeDecodeError:
        return None, None, 'noutf8'
    return s, bom, None


def wr(path, s, bom):
    out = s.encode('utf-8')
    if bom:
        out = b'\xef\xbb\xbf' + out
    open(path, 'wb').write(out)


def do_license(repo, T, apply, license_from):
    p = os.path.join(repo, 'LICENSE')
    if not os.path.exists(p):
        return 'sin LICENSE'
    s, bom, err = rd(p)
    if err:
        return 'LICENSE ilegible (%s)' % err
    if T['name'] == 'AFS':
        if not license_from:
            return 'AFS requiere --license-from <LICENSE de referencia>'
        n, _, err2 = rd(license_from)
        if err2:
            return 'referencia ilegible'
        bom = False
    else:
        n = s
        n = re.sub(r'NL-N[CD](?:-P)? License\s*\(No LLM[^)]*\)', T['name'] + ' License', n)
        n = re.sub(r'(?<=Licenses/LICENSE-)NL-N[CD](?:-P)?(?:\.md)?', T['name'], n)
        n = re.sub(r'NL-ND(?:-P)? License', T['name'] + ' License', n)
    if n == s:
        return 'LICENSE sin cambios'
    if apply:
        wr(p, n, bom)
    return 'LICENSE actualizado'


def do_readme(repo, T, apply):
    p = os.path.join(repo, 'README.md')
    if not os.path.exists(p):
        return 'sin README'
    s, bom, err = rd(p)
    if err:
        return 'README ilegible (%s)' % err
    n = s
    for b in BADGES:
        if b != T['badge']:
            n = n.replace('Nique%26Leo%20' + b, 'Nique%26Leo%20' + T['badge'])
    if n == s:
        return 'README badge sin cambios'
    if apply:
        wr(p, n, bom)
    return 'README badge actualizado'


def header_lines(T):
    return ['// %s: %s' % (MARK, T['spdx']),
            '// Copyright (c) 2026 Nique_372 and Leo. %s License: %s' % (T['name'], T['url'])]


def do_file(path, T, apply):
    s, bom, err = rd(path)
    if err:
        return 'skip_' + err
    if re.search(r'generated', s[:600], re.I):
        return 'skip_generado'
    eol = '\r\n' if '\r\n' in s else '\n'
    lines = s.split(eol)
    # cabecera previa
    prev = next((i for i, l in enumerate(lines[:80]) if MARK in l), None)
    if prev is not None:
        if T['spdx'] in lines[prev]:
            return 'ya'
        # misma forma que escribimos nosotros: dos lineas // (reemplazo) o dentro de @file
        if lines[prev].startswith('//') and prev + 1 < len(lines) and lines[prev + 1].startswith('// Copyright (c) 2026'):
            new = lines[:prev] + header_lines(T) + lines[prev + 2:]
            if apply:
                wr(path, eol.join(new), bom)
            return 'reemplazada'
        m = re.match(r'(\s*\*\s*)@par License', lines[prev - 2]) if prev >= 2 else None
        if m:
            ind = re.match(r'\s*', lines[prev]).group(0)
            new = list(lines)
            new[prev - 1] = ind + '* %s: %s' % (T['name'], T['url'])
            new[prev] = ind + '* %s: %s' % (MARK, T['spdx'])
            if apply:
                wr(path, eol.join(new), bom)
            return 'reemplazada'
        return 'skip_cabecera_rara'
    head = lines[:60]
    fi = next((i for i, l in enumerate(head) if '@file' in l), None)
    if fi is not None:
        ci = next((i for i in range(fi, min(len(lines), fi + 40)) if '*/' in lines[i]), None)
        if ci is not None and lines[ci].strip() == '*/':
            ind = re.match(r'\s*', lines[ci]).group(0)
            ins = [ind + '* @par License', ind + '* %s: %s' % (T['name'], T['url']), ind + '* %s: %s' % (MARK, T['spdx'])]
            new = lines[:ci] + ins + lines[ci:]
            if apply:
                wr(path, eol.join(new), bom)
            return 'doxygen'
    pi = [i for i, l in enumerate(lines[:40]) if l.startswith('#property')]
    if pi:
        at, how = pi[-1] + 1, 'property'
    else:
        bi = [i for i, l in enumerate(lines[:12]) if l.startswith('//+---')]
        at, how = ((bi[-1] + 1), 'banner') if bi else (0, 'tope')
    new = lines[:at] + header_lines(T) + lines[at:]
    if apply:
        wr(path, eol.join(new), bom)
    return how


def main():
    repo = sys.argv[1]
    to = sys.argv[sys.argv.index('--to') + 1] if '--to' in sys.argv else 'NL-NC'
    lf = sys.argv[sys.argv.index('--license-from') + 1] if '--license-from' in sys.argv else None
    apply = '--apply' in sys.argv
    T = TARGETS[to]
    print('repo:', repo, '| destino:', to, '| modo:', 'APLICAR' if apply else 'dry-run')
    print(' ', do_license(repo, T, apply, lf))
    print(' ', do_readme(repo, T, apply))
    cnt, changed = {}, []
    tracked, dirty = git_sets(repo)
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f.endswith(('.mqh', '.mq5')):
                path = os.path.join(root, f)
                rel = os.path.relpath(path, repo).replace(os.sep, '/')
                if tracked is not None and rel not in tracked:
                    cnt['skip_sin_trackear'] = cnt.get('skip_sin_trackear', 0) + 1
                    print('   omitido (sin trackear):', rel)
                    continue
                if rel in dirty:
                    cnt['skip_con_cambios'] = cnt.get('skip_con_cambios', 0) + 1
                    print('   omitido (cambios sin commitear):', rel)
                    continue
                r = do_file(path, T, apply)
                cnt[r] = cnt.get(r, 0) + 1
                if r in ('doxygen', 'property', 'banner', 'tope', 'reemplazada'):
                    changed.append(os.path.relpath(path, repo))
                elif r.startswith('skip_') and r != 'skip_generado':
                    print('   omitido', r, os.path.relpath(path, repo))
    print('  archivos:', dict(sorted(cnt.items())))


main()
