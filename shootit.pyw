"""ShootIt - artillery battle that lives on your desktop, above the taskbar.
Windows: ShootIt.exe (or `pythonw shootit.pyw`). Mac: double-click ShootIt.command (or `python3 shootit.pyw`).
Self-check: `python3 shootit.pyw --test`.
"""
import base64, json, math, os, random, re, socket, ssl, subprocess, sys, threading, time, urllib.parse, urllib.request

VERSION = 17                # bump on every published change; players auto-update to the highest
RELAY = 'wss://shootit-relay.onrender.com'   # relay.py on Render: players meet there by room code
UPDATE_URL = 'https://gist.githubusercontent.com/ImmanuelSong/3dff5f6e2939fc141610388bbc7af972/raw/shootit.pyw'
CACHE = os.path.join(os.path.expanduser('~'), '.shootit', 'shootit.pyw')   # the downloaded newer version
WIN = sys.platform == 'win32'
KEY = '#ffffff'            # Windows: white is see-through (and click-through) on the desktop
INK = '#000000'
LITE = '#fefefe'           # 'white' that is NOT the see-through key
# Windows needs a raster font (no anti-aliasing, so no white halo against the colour key);
# a Mac window is truly transparent, so any font is fine there.
CHAT_FONT = ('Malgun Gothic', 9) if WIN else ('Apple SD Gothic Neo', 12)   # has Hangul; always on a solid backing
FONT, FONT_BUMP = ('Fixedsys', 0) if WIN else ('Menlo', 2)
PANEL_W, PANEL_H = 300, 212
STRIP = 22                 # solid clickable title strip on top of the panel
G = 0.25                   # gravity, px/frame^2
WIND_K = 0.003             # accel per wind unit
SUB = 4                    # physics substeps per frame, stops tunnelling through thin ridges
TANK_R = 14
DT = 1 / 60
BEAM_AT = 30               # frames between a Skylance beacon landing and the beam striking
BEAM_DIG = 36              # how deep (px) the Skylance beam bores (45 before DIG)
DIG = 0.8                  # craters 20% shallower: dig to the bottom and the tank falls
MAX_PLAYERS = 4
MODES = ['vs AI', 'Host', 'Join']
NAME_FILE = os.path.join(os.path.expanduser('~'), '.shootit', 'name')   # your nickname, kept between games
NAME_LEN = 8

# name: height(t, phases) in 0..1 of max height; or (top, underside) for floating ground; None = no ground
MAPS = {
    'Hills':      lambda t, p: .35 + .15 * math.sin(t * 19 + p[0]) + .08 * math.sin(t * 44 + p[1]),
    'Mountain':   lambda t, p: .12 + .9 * math.exp(-((t - .5) / .11) ** 2) + .04 * math.sin(t * 50 + p[0]),
    'Valley':     lambda t, p: .08 + .75 * (2 * t - 1) ** 2 + .05 * math.sin(t * 30 + p[0]),
    'Twin Peaks': lambda t, p: .1 + .7 * math.exp(-((t - .33) / .06) ** 2) + .7 * math.exp(-((t - .67) / .06) ** 2)
                   + .05 * math.sin(t * 25 + p[0]),
    'Canyon':     lambda t, p: .55 + .05 * math.sin(t * 20 + p[0]) - .5 * math.exp(-((t - .5) / .06) ** 2),
    'Islands':    lambda t, p: .35 + .1 * math.sin(t * 13 + p[0]) if math.sin(t * 22 + p[1]) > -.55 else .03,
    'Stairs':     lambda t, p: .1 + .13 * min(4, math.floor(5 * (1 - abs(2 * t - 1)))),
    'Volcano':    lambda t, p: .1 + .8 * max(0, 1 - abs(2 * t - 1) * 1.7) - .3 * math.exp(-((t - .5) / .04) ** 2),
    'Ridges':     lambda t, p: .3 + .3 * abs((t * 7 + p[0]) % 1 * 2 - 1),
    'Mesa':       lambda t, p: .15 + .25 * (math.tanh((t - .3) * 40) - math.tanh((t - .7) * 40)) + .03 * math.sin(t * 40 + p[0]),
    'Sky Islands': lambda t, p: None if not .1 < t * 5 % 1 < .9 else (
        .95 + .3 * math.sin(math.floor(t * 5) * 2.1 + p[0]) + .03 * math.sin(t * 60 + p[1]),
        .95 + .3 * math.sin(math.floor(t * 5) * 2.1 + p[0]) - .45 * math.sqrt(1 - ((t * 5 % 1 - .5) / .4) ** 2)),
    'Bridge':     lambda t, p: .6 + .06 * math.sin(t * 20 + p[0]) if abs(t - .5) > .22 else (.62, .5),
    'Ledges':     lambda t, p: None if t * 7 % 1 > .78 else (
        .5 + .7 * abs(math.sin(math.floor(t * 7) * 1.7 + p[0])), .38 + .7 * abs(math.sin(math.floor(t * 7) * 1.7 + p[0]))),
}
MAP_OPTS = list(MAPS) + ['Random']
# name: (hp, damage, blast radius, move speed, fuel)
TANKS = {
    'Rook':     (100, 38, 40, 1.0, 120),
    'Bulwark':  (150, 32, 36, 0.6, 80),
    'Needle':   (80, 55, 24, 1.4, 160),
    'Mortar':   (95, 30, 62, 0.9, 100),
    'Skylance': (90, 45, 26, 1.0, 110),   # blast = half-width of the beam
    'Hydra':    (95, 26, 30, 0.9, 100),   # damage/blast per split shell are scaled down
    'Mole':     (110, 40, 32, 1.1, 120),
    'Super':    (120, 40, 36, 1.0, 120),   # only from Random, SUPER_CHANCE of the time
}
PLAYABLE = [k for k in TANKS if k != 'Super']
TANK_OPTS = PLAYABLE + ['Random']
SUPER_CHANCE = 0.20


def roll(kind):   # 'Random' stays secret until the battle starts
    return ('Super' if random.random() < SUPER_CHANCE else random.choice(PLAYABLE)) if kind == 'Random' else kind
SPECIAL = {'Skylance': 'beam', 'Hydra': 'split', 'Mole': 'dig', 'Super': 'homing'}
SPECIAL_TEXT = {'beam': 'beacon calls an orbital beam', 'split': 'splits in 6 at the top', 'dig': 'drills through ground',
                'homing': 'missile homes in on nearby enemies'}
ANGLES = {'Rook': (10, 80), 'Bulwark': (15, 60), 'Needle': (0, 45), 'Mortar': (40, 90),   # barrel range, degrees
          'Skylance': (20, 85), 'Hydra': (25, 75), 'Mole': (0, 60), 'Super': (0, 90)}
HOMING_R, HOMING_TURN = 180, 0.12   # px; how hard it turns toward the nearest enemy within HOMING_R
DROP_EVERY, MAX_CRATES, PLANE_S = 3, 3, 3.0   # supply plane: every 3rd turn, at most 3 crates lying around, 3 s to cross
ITEMS = {'HP': '+35 HP', 'FUEL': 'fuel refilled', 'SHIELD': 'blocks the next hit',
         '2X': 'next shot: double damage', 'AIM': 'next shot: homing'}
# name: (size, turret pivot dx/dy, barrel length, barrel width) - size also scales the hitbox
LOOKS = {
    'Rook':     (1.0, 0, 12, 20, 4),
    'Bulwark':  (1.35, -1, 17, 17, 6),
    'Needle':   (0.8, -3, 9, 32, 2),
    'Mortar':   (1.05, 0, 10, 16, 8),
    'Skylance': (1.0, 2, 11, 18, 3),
    'Hydra':    (1.05, 0, 12, 18, 2),
    'Mole':     (1.0, -3, 11, 17, 4),
    'Super':    (1.1, 0, 13, 20, 4),
}
# name: (how much wind the AI accounts for, angle error sigma, power error sigma)
LEVELS = {'Easy': (0.0, 4, 5), 'Medium': (0.6, 2, 2.5), 'Hard': (1.0, 0.7, 1.0), 'Extreme': (1.0, 0, 0.25)}
TEAMS = ['FFA', '2v2']
# shell look: (wind factor - light shells drift more, heavy ones less; radius for a round shell, or a polygon
# pointing along its flight, +x = forward)
MISSILES = {
    'Rook':     (1.0, 4),
    'Bulwark':  (0.45, ((7, 0), (4, 5), (-6, 5), (-6, -5), (4, -5))),          # stubby heavy slug
    'Needle':   (1.7, ((9, 0), (-7, 2), (-9, 4), (-8, 0), (-9, -4), (-7, -2))),  # thin finned dart
    'Mortar':   (0.6, 7),                                                        # fat round bomb
    'Skylance': (1.3, ((6, 0), (0, 4), (-6, 0), (0, -4))),                      # beacon diamond
    'Hydra':    (1.15, ((5, 3), (-5, 3), (-7, 0), (-5, -3), (5, -3), (7, 0))),  # cluster pod
    'Mole':     (0.8, ((8, 0), (-4, 5), (-4, -5))),                             # drill bit
    'Super':    (0.6, ((9, 0), (5, 3), (-5, 3), (-8, 6), (-8, -6), (-5, -3), (5, -3))),   # finned missile
    'frag':     (1.4, 2.5),                                                      # a Hydra split
}


def mac_screen_room():
    """(menu bar, Dock) heights in points. macOS has no stdlib API for the visible frame, so read the Dock settings.
    Calibration knobs: SHOOTIT_TOP / SHOOTIT_DOCK env vars."""
    def dock():
        read = lambda key: subprocess.run(['defaults', 'read', 'com.apple.dock', key], capture_output=True, text=True).stdout.strip()
        try:
            return 6 if read('autohide') == '1' else int(float(read('tilesize') or 48)) + 20
        except (OSError, ValueError):
            return 70
    return int(os.environ.get('SHOOTIT_TOP', 30)), int(os.environ.get('SHOOTIT_DOCK') or dock())


def version_of(src):
    m = re.search(r'^VERSION = (\d+)', src, re.M)
    return int(m.group(1)) if m else 0


def tls():
    ctx = ssl.create_default_context()
    if not WIN and os.path.exists('/etc/ssl/cert.pem'):   # python.org's Mac Python ships without CA certificates
        ctx.load_verify_locations('/etc/ssl/cert.pem')
    return ctx


def newest_code():
    """Fetch the published game (3 s max) and keep it if it is newer. Returns the newest source we have,
    or None when this copy is already the newest. A broken download is never kept."""
    best, src = VERSION, None
    try:
        with open(CACHE, encoding='utf-8') as f:
            cached = f.read()
        if version_of(cached) > best:
            best, src = version_of(cached), cached
    except OSError:
        pass
    try:
        with urllib.request.urlopen(UPDATE_URL, timeout=3, context=tls()) as r:
            remote = r.read().decode('utf-8')
        if version_of(remote) > best:
            compile(remote, CACHE, 'exec')
            os.makedirs(os.path.dirname(CACHE), exist_ok=True)
            with open(CACHE, 'w', encoding='utf-8') as f:
                f.write(remote)
            best, src = version_of(remote), remote
    except (OSError, ValueError, SyntaxError):   # offline, server hiccup, or a bad file: play what we have
        pass
    return src


class World:
    def __init__(self, W, H, map_name, rng=random):
        self.W, self.H, self.name = W, H, map_name
        fn = MAPS[map_name]
        p = [rng.uniform(0, 6.3) for _ in range(2)]
        self.ground, self.floor = [], []   # per column: surface y, and the earth's bottom y (H = all the way down)
        for x in range(W):
            v = fn(x / W, p)
            top, under = (0, 0) if v is None else v if isinstance(v, tuple) else (v, 0)
            g, f = H - max(0.02, top) * H * 0.32, H - under * H * 0.32
            self.ground.append(H if v is None else g)
            self.floor.append(H if v is None else f)
        self.vmax = math.sqrt(W * G * 1.05)   # power 100 at 45 deg crosses the whole field
        self.wind = 0

    def solid(self, x):   # dug down to its bottom (or never had ground) = a hole you fall through
        i = int(x)
        return 0 <= i < self.W and self.ground[i] < self.floor[i]


class Tank:
    def __init__(self, kind, x, face, seat=0, team=0):
        self.kind, self.x, self.face, self.angle, self.seat, self.team = kind, x, face, 45, seat, team
        self.hp_max, self.dmg, self.blast, self.speed, self.fuel_max = TANKS[kind]
        self.hp, self.fuel, self.last_power, self.y, self.tilt = self.hp_max, self.fuel_max, None, 0, 0
        self.boost = None   # '2X' / 'AIM' from a crate: used up by the next shot
        self.shield = 0     # from a SHIELD crate: soaks damage before HP
        self.size, self.pdx, self.pdy, self.blen, self.bw = LOOKS[kind]
        self.amin, self.amax = ANGLES[kind]
        self.angle = max(self.amin, min(self.amax, self.angle))
        self.r = TANK_R * self.size
        self.fell = False   # 'new' when it just dropped through a hole (낙사), then True

    def settle(self, w):
        i = int(self.x)
        if not w.solid(i):   # no ground under it: falls off the map and dies
            self.hp, self.shield, self.y, self.tilt = 0, 0, w.H, 0
            self.fell = self.fell or 'new'
            return
        h = int(12 * self.size)
        l, r = (w.ground[j] if w.solid(j) else w.ground[i] for j in (max(0, i - h), min(w.W - 1, i + h)))
        self.y = min((l + r) / 2, w.ground[min(w.W - 1, i)])   # rest on the slope, but never sink into a bump
        self.tilt = max(-40, min(40, math.degrees(math.atan2(l - r, 2 * h))))   # + = ground rising to the right

    def to_screen(self, dx, dy):
        """Tank-local units (dx toward facing, dy up) -> screen, tilted with the ground."""
        a, dx, dy = math.radians(self.tilt), self.face * dx * self.size, dy * self.size
        return self.x + dx * math.cos(a) - dy * math.sin(a), self.y - (dx * math.sin(a) + dy * math.cos(a))

    def aim(self, angle):
        """Real elevation toward facing: barrel angle + slope (uphill adds, downhill subtracts)."""
        return angle + self.face * self.tilt

    def center(self):
        return self.to_screen(0, 8)

    def pivot(self):
        return self.to_screen(self.pdx, self.pdy)

    def muzzle(self, angle):
        a, (px, py), L = math.radians(self.aim(angle)), self.pivot(), self.blen * self.size
        return px + self.face * L * math.cos(a), py - L * math.sin(a)


def launch(w, tank, angle, power):
    x, y = tank.muzzle(angle)
    a, v = math.radians(tank.aim(angle)), power / 100 * w.vmax
    return [x, y, tank.face * v * math.cos(a), -v * math.sin(a)]


def tank_at(tanks, x, y):
    return any((x - cx) ** 2 + (y - cy) ** 2 < t.r ** 2 for t in tanks for cx, cy in [t.center()])


def step(s, w, wind, tanks):
    """Advance a shell one frame: None while flying, else 'ground', 'tank' or 'out'."""
    for _ in range(SUB):
        s[2] += wind * WIND_K / SUB
        s[3] += G / SUB
        s[0] += s[2] / SUB
        s[1] += s[3] / SUB
        if not 0 <= s[0] < w.W or s[1] >= w.H:
            return 'out'
        if w.ground[int(s[0])] <= s[1] < w.floor[int(s[0])]:
            return 'ground'
        if tank_at(tanks, s[0], s[1]):
            return 'tank'
    return None


def simulate(w, tank, angle, power, wind, tanks):
    s, wind = launch(w, tank, angle, power), wind * MISSILES[tank.kind][0]
    for _ in range(3000):
        r = step(s, w, wind, tanks)
        if r:
            return r, s[0], s[1]
    return 'out', s[0], s[1]


def hurt(t, n):
    """A shield blocks one whole hit, however small. Returns what got through to HP, None if the shield took it."""
    if n and t.shield:
        t.shield = 0
        return None
    t.hp = max(0, t.hp - n)
    return n


def explode(w, cx, cy, r, tanks, dmg):
    for x in range(max(0, int(cx - r)), min(w.W, int(cx + r) + 1)):
        d = math.sqrt(max(0, r * r - (x - cx) ** 2)) * DIG
        cut = min(w.floor[x], cy + d) - max(w.ground[x], cy - d)
        if cut > 0:
            w.ground[x] = min(w.floor[x], w.ground[x] + cut)
    hits = []
    for t in tanks:
        tx, ty = t.center()
        n = round(dmg * max(0, 1 - max(0, math.hypot(tx - cx, ty - cy) - t.r) / r))
        n = hurt(t, n)
        t.settle(w)
        hits.append((t, n))
    return hits


def beam_strike(w, x, hw, tanks, dmg):
    """Orbital beam: hits everything in its column whatever is above it, and bores a deep shaft."""
    for i in range(max(0, int(x - hw * .6)), min(w.W, int(x + hw * .6) + 1)):
        w.ground[i] = min(w.floor[i], w.ground[i] + BEAM_DIG)
    hits = []
    for t in tanks:
        n = round(dmg * max(0, 1 - max(0, abs(t.x - x) - t.r) / hw))
        n = hurt(t, n)
        t.settle(w)
        hits.append((t, n))
    return hits


def make_shell(tank, s):
    kind = SPECIAL.get(tank.kind, 'shell')
    return {'s': s, 'kind': kind, 'look': tank.kind, 'dmg': tank.dmg * (2 if tank.boost == '2X' else 1), 'blast': tank.blast, 'dig': 0,
            'team': tank.team, 'homing': kind == 'homing' or tank.boost == 'AIM'}


def steer(s, tanks, team):
    """Guided shell: turn toward the nearest enemy within HOMING_R, keeping its speed.
    Only + - * / and sqrt, so every PC gets the exact same path."""
    best = None
    for t in tanks:
        if t.hp > 0 and t.team != team:
            cx, cy = t.center()
            dx, dy = cx - s[0], cy - s[1]
            d2 = dx * dx + dy * dy
            if d2 < HOMING_R * HOMING_R and (best is None or d2 < best[0]):
                best = d2, dx, dy
    if best:
        d = math.sqrt(best[0]) or 1
        v = math.sqrt(s[2] * s[2] + s[3] * s[3])
        nx, ny = s[2] + HOMING_TURN * v * best[1] / d, s[3] + HOMING_TURN * v * best[2] / d
        n = math.sqrt(nx * nx + ny * ny) or 1
        s[2], s[3] = nx * v / n, ny * v / n


def advance(w, shells, beams, tanks):
    """One frame of every shell and beam in flight (mutates both lists).
    Returns (explosions [(x, y, r, hits, 'boom'|'beam')], terrain_changed). Deterministic: same on every PC."""
    booms, carved = [], False
    for sh in shells[:]:
        s = sh['s']
        if sh['dig']:   # Mole: plough through the ground at half speed, then blow
            s[0] += s[2] * .5
            s[1] += s[3] * .5
            sh['dig'] -= 1
            if not (0 <= s[0] < w.W and s[1] < w.H):
                shells.remove(sh)
                continue
            explode(w, s[0], s[1], 7, tanks, 0)
            carved = True
            if sh['dig'] == 0 or tank_at(tanks, s[0], s[1]):
                shells.remove(sh)
                booms.append((s[0], s[1], sh['blast'], explode(w, s[0], s[1], sh['blast'], tanks, sh['dmg']), 'boom'))
            continue
        if sh['homing']:
            steer(s, tanks, sh['team'])
        r = step(s, w, w.wind * MISSILES[sh['look']][0], tanks)
        if not r and sh['kind'] == 'split' and s[3] >= 0:   # Hydra: six small shells at the top of the arc
            shells.remove(sh)
            for f in (.75, .85, .95, 1.05, 1.15, 1.25):
                shells.append({**sh, 's': [s[0], s[1], s[2] * f, s[3]], 'kind': 'shell', 'look': 'frag',
                               'dmg': round(sh['dmg'] * .35), 'blast': sh['blast'] * .55})
            continue
        if not r:
            continue
        if r == 'ground' and sh['kind'] == 'dig':
            sh['dig'] = 11   # was 14 before DIG
            continue
        shells.remove(sh)
        if r == 'out':
            continue
        if sh['kind'] == 'beam':
            beams.append([s[0], 0, sh['dmg'], sh['blast']])
        else:
            booms.append((s[0], s[1], sh['blast'], explode(w, s[0], s[1], sh['blast'], tanks, sh['dmg']), 'boom'))
    for b in beams[:]:
        b[1] += 1
        if b[1] == BEAM_AT:
            booms.append((b[0], None, b[3], beam_strike(w, b[0], b[3], tanks, b[2]), 'beam'))
        elif b[1] >= BEAM_AT + 12:
            beams.remove(b)
    return booms, carved or bool(booms)


def ai_aim(w, me, foe, tanks, level):
    aware, sa, sp = LEVELS[level]
    wind = w.wind * aware
    fx, fy = foe.center()

    def miss(a, p):
        r, x, y = simulate(w, me, a, p, wind, tanks)
        return 1e9 if r == 'out' else math.hypot(x - fx, y - fy)

    # ponytail: brute-force grid (~0.3s freeze on AI turn); go to a thread if it ever stutters
    _, a0, p0 = min((miss(a, p), a, p) for a in range(max(15, me.amin), min(85, me.amax) + 1, 5) for p in range(20, 101, 2))
    _, a, p = min((miss(a, p0 + dp / 4), a, p0 + dp / 4)
                  for a in range(max(me.amin, a0 - 2), min(me.amax, a0 + 2) + 1) for dp in range(-8, 9) if 0 < p0 + dp / 4 <= 100)
    return min(me.amax, max(me.amin, round(a + random.gauss(0, sa)))), min(100, max(1, p + random.gauss(0, sp)))


def wake_relay():
    """Render's free tier sleeps when idle and takes ~1 min to wake: start that now, not when someone hits Host."""
    try:
        urllib.request.urlopen(RELAY.replace('ws', 'http', 1), timeout=90, context=tls()).close()
    except (OSError, ValueError):
        pass


class WS:
    """Just enough of a WebSocket client to the relay to stand in for a socket:
    sendall() sends one message, recv() returns whatever messages have arrived."""
    def __init__(self, path):
        u = urllib.parse.urlsplit(RELAY + path)
        # ponytail: blocking connect freezes the overlay up to 10s if the relay is slow; fine for a menu
        sock = socket.create_connection((u.hostname, u.port or (443 if u.scheme == 'wss' else 80)), timeout=10)
        self.sock = tls().wrap_socket(sock, server_hostname=u.hostname) if u.scheme == 'wss' else sock
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(f'GET {u.path} HTTP/1.1\r\nHost: {u.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                          f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n'.encode())
        self.buf, self.closed = b'', False
        while b'\r\n\r\n' not in self.buf:
            data = self.sock.recv(4096)
            if not data:
                raise ConnectionError('relay hung up')
            self.buf += data
        self.head, self.buf = self.buf.split(b'\r\n\r\n', 1)
        status = self.head.split()[1]
        if status == b'404':
            raise LookupError('no such game')
        if status != b'101':
            raise ConnectionError(status.decode())

    def setblocking(self, flag):
        self.sock.setblocking(flag)

    def close(self):
        self.sock.close()

    def sendall(self, data):
        n, mask = len(data), os.urandom(4)
        size = bytes([0x80 | n]) if n < 126 else b'\xfe' + n.to_bytes(2, 'big') if n < 65536 else b'\xff' + n.to_bytes(8, 'big')
        self.sock.sendall(b'\x81' + size + mask + bytes(c ^ mask[i & 3] for i, c in enumerate(data)))

    def recv(self, _):
        try:
            data = self.sock.recv(65536)
            self.buf += data
            self.closed |= not data
        except (BlockingIOError, ssl.SSLWantReadError):
            pass
        out = b''
        while len(self.buf) >= 2:
            op, n, i = self.buf[0] & 0x0F, self.buf[1] & 0x7F, 2
            if n > 125:
                i = 4 if n == 126 else 10
                n = int.from_bytes(self.buf[2:i], 'big')
            if len(self.buf) < i + n:
                break
            data, self.buf = self.buf[i:i + n], self.buf[i + n:]
            if op == 8:
                self.closed = True
            elif op in (0, 1, 2):   # pings (9) need no answer
                out += data
        if out:
            return out
        if self.closed:
            return b''
        raise BlockingIOError


class Lobby:
    """Host side of the relay: holds the room code, and accept() hands over each guest who joins
    as its own WS, like a listening socket would."""
    def __init__(self):
        self.ws = WS('/host')
        self.code = re.search(rb'x-room: *(\w+)', self.ws.head, re.I).group(1).decode()
        self.ws.setblocking(False)
        self.queue = []

    def accept(self):
        try:
            self.queue += self.ws.recv(0).split()
        except BlockingIOError:
            pass
        if not self.queue:
            raise BlockingIOError
        return WS(f'/pair/{self.queue.pop(0).decode()}'), None

    def close(self):   # any message ends the lobby: Render's proxy sits on a plain hang-up for ~30 s
        try:
            self.ws.sendall(b'bye')
        except OSError:
            pass
        self.ws.close()


class Link:
    """One relay connection carrying one JSON object per line."""
    def __init__(self, sock):
        sock.setblocking(False)
        self.sock, self.buf, self.kind, self.team, self.name = sock, b'', None, 0, ''


class Game:
    def __init__(self):
        import tkinter as tk
        if WIN:
            import ctypes, ctypes.wintypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                pass
            r = ctypes.wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # work area = screen minus taskbar
            left, top, self.SW, self.SH = r.left, r.top, r.right - r.left, r.bottom - r.top
            root = self.root = tk.Tk()
        else:   # Mac: full width, from under the menu bar down to the top of the Dock
            root = self.root = tk.Tk()
            top, dock = mac_screen_room()
            left, self.SW, self.SH = 0, root.winfo_screenwidth(), root.winfo_screenheight() - top - dock
        root.title('ShootIt')
        icon = tk.PhotoImage(width=32, height=32)   # black tank on a white tile (taskbar is dark)
        icon.put('#ffffff', to=(0, 0, 32, 32))
        for box in ((2, 23, 30, 29), (5, 17, 27, 23), (10, 12, 20, 17), (19, 10, 23, 13), (22, 8, 26, 11), (25, 6, 29, 9)):
            icon.put('#000000', to=box)
        root.iconphoto(True, icon)
        root.overrideredirect(True)
        root.geometry(f'{self.SW}x{self.SH}+{left}+{top}')
        root.attributes('-topmost', True)
        bg = KEY
        if WIN:
            root.attributes('-transparentcolor', KEY)
        else:
            try:
                root.attributes('-transparent', True)   # macOS: a truly clear window
                root.config(bg='systemTransparent')
                bg = 'systemTransparent'
            except tk.TclError:   # not a Mac (e.g. Linux): opaque white, but playable
                pass
        self.cv = tk.Canvas(root, bg=bg, highlightthickness=0)
        self.cv.pack(fill='both', expand=True)
        # a real text box so the Korean IME works; shown just above the panel while chatting
        self.entry = tk.Entry(root, bg=INK, fg=LITE, insertbackground=LITE, font=(CHAT_FONT[0], 10), relief='flat',
                              highlightthickness=1, highlightcolor=LITE, highlightbackground=LITE)
        self.entry_win = self.cv.create_window(self.SW - PANEL_W, self.SH - PANEL_H - 2, anchor='sw', window=self.entry,
                                               width=PANEL_W, height=24, state='hidden')
        root.bind('<KeyPress>', self.press)
        root.bind('<KeyRelease>', self.release)
        if WIN:
            self.win_chrome(root)
        else:   # Mac: the Dock icon already gives show/hide (Cmd+H) and quit (Cmd+Q)
            def focused():
                try:
                    return root.focus_get() is not None
                except KeyError:
                    return False
            self.focused = focused
            grab = lambda e=None: (root.lift(), root.focus_force(), self.box_focus())
            self.cv.bind('<Button-1>', grab)
            for ms in (200, 700, 1500):
                root.after(ms, grab)

        def keep_top(was=True):   # on top only while focused, so Alt+Tab / Cmd+Tab puts other apps over it
            now = self.focused()
            if now != was:
                root.attributes('-topmost', now)
                if WIN and not now:   # Windows drops it onto the top of the normal windows: send it behind them
                    import ctypes
                    u = ctypes.windll.user32
                    u.SetWindowPos(u.GetParent(root.winfo_id()), 1, 0, 0, 0, 0, 0x13)   # HWND_BOTTOM, keep size/place/focus
            root.after(200, keep_top, now)
        root.after(200, keep_top)
        threading.Thread(target=wake_relay, daemon=True).start()
        self.setup(self.SW, self.SH)
        self.cv.bind('<Button-1>', self.click, add='+')   # after the focus grab's bind, which replaces
        self.last, self.acc = time.perf_counter(), 0
        self.tick()
        root.mainloop()

    def win_chrome(self, root):
        """Windows-only: keyboard focus for a borderless window, and a taskbar button."""
        import ctypes
        u = ctypes.windll.user32
        self.focused = lambda: u.GetForegroundWindow() == u.GetParent(root.winfo_id())

        def grab(e=None):
            if not self.focused():
                # Windows won't hand focus to a background process (the exe's game process is one);
                # a synthetic Alt tap lifts that lock.
                u.keybd_event(0x12, 0, 0, 0)
                u.keybd_event(0x12, 0, 2, 0)
                u.SetForegroundWindow(u.GetParent(root.winfo_id()))
            root.focus_force()
            self.box_focus()
        self.cv.bind('<Button-1>', grab)

        def taskbar():
            # a borderless window gets no taskbar button; flag it as an app window that can minimise,
            # so the taskbar button shows/hides it and right-click > Close window ends it
            h = u.GetParent(root.winfo_id())
            u.SetWindowLongW(h, -20, (u.GetWindowLongW(h, -20) & ~0x80) | 0x40000)  # -TOOLWINDOW +APPWINDOW
            u.SetWindowLongW(h, -16, u.GetWindowLongW(h, -16) | 0x20000)             # +MINIMIZEBOX
            root.withdraw()
            root.after(10, root.deiconify)
        root.after(50, taskbar)
        for ms in (200, 700, 1500, 2500, 4000):
            root.after(ms, grab)

    def setup(self, SW, SH):
        """Everything but the window, so the self-test can drive several games over real sockets without Tk."""
        self.SW, self.SH = SW, SH
        self.keys, self.row, self.msg, self.layer = set(), 0, '', ('dyn',)
        self.chatting = self.naming = False
        self.opt = {'Mode': 0, 'Map': 0, 'Tank': 0, 'AI': 1, 'Teams': 0}
        self.links, self.listener, self.is_host = [], None, False
        self.my_team, self.lobby_row = 0, 0   # host's own team pick; lobby row: 0 = FFA/2v2, 1 = my team
        self.addr, self.kind = '', 'Rook'
        try:
            with open(NAME_FILE, encoding='utf-8') as f:
                self.name = f.read().strip()[:NAME_LEN]
        except OSError:
            self.name = ''
        self.menu()

    # ---- state ----
    def pick(self, name):
        return {'Mode': MODES, 'Map': MAP_OPTS, 'Tank': TANK_OPTS, 'AI': list(LEVELS), 'Teams': TEAMS}[name][self.opt[name]]

    def map_name(self):
        m = self.pick('Map')
        return random.choice(list(MAPS)) if m == 'Random' else m

    def rows(self):
        mode = self.pick('Mode')
        return ['Name', 'Mode', 'Tank', 'Code'] if mode == 'Join' else ['Name', 'Mode', 'Map', 'Tank'] + (['AI'] if mode == 'vs AI' else [])

    def online(self):
        return bool(self.links)

    def who(self, seat):   # nickname, or P1..P4 if they left it empty
        return (self.names[seat] if seat < len(self.names) else '') or f'P{seat + 1}'

    def label(self, seat):
        if seat == self.me:
            return 'YOU'
        if not self.names:   # only online games have names
            return 'AI'
        name = self.who(seat)
        return f'[{name}]' if self.teams and self.tanks[seat].team == self.tanks[self.me].team else name   # [ ] = ally

    def menu(self):
        self.close_net()
        self.state = 'menu'
        m = self.pick('Map')   # 'Random' shows Hills until you press Enter
        self.new_game(random.getrandbits(31), m if m in MAPS else 'Hills', self.SW - PANEL_W, self.SH,
                      [self.menu_kind(), random.choice(PLAYABLE)], None, 0)

    def menu_kind(self):   # 'Random' shows a Rook until you press Enter
        return self.pick('Tank') if self.pick('Tank') in TANKS else 'Rook'

    def preview(self, kind):   # swap your tank on the menu field
        old = self.tanks[0]
        self.tanks[0] = Tank(kind, old.x, 1)
        self.tanks[0].settle(self.world)

    def new_game(self, seed, map_name, W, H, kinds, teams, me, names=()):
        """Same seed + same inputs => the same battle on every PC. Seat 0 (the host) shoots first.
        teams: one team id per seat (2v2), or None for free-for-all."""
        rng = random.Random(seed)
        self.seed, self.nturn, self.teams, self.me = seed, 0, teams, me
        self.names = [str(n)[:NAME_LEN] for n in names]
        self.world = World(W, H, map_name, rng)
        n = len(kinds)
        self.tanks = []
        slots, gap = rng.sample(range(n), n), .84 / (n - 1)   # who stands where is random, but tanks never bunch up
        for i, kind in enumerate(kinds):
            x = W * max(.03, min(.97, .08 + gap * slots[i] + rng.uniform(-1, 1) * min(.1, gap / 3)))
            footing = lambda c: all(self.world.solid(c + d) for d in (-24, 0, 24))
            if not footing(x):   # floating maps: start on the nearest ground
                x = min((c for c in range(30, W - 30, 3) if footing(c)), key=lambda c: abs(c - x), default=x)
            self.tanks.append(Tank(kind, x, 1 if x < W / 2 else -1, i, teams[i] if teams else i))
        for t in self.tanks:
            t.settle(self.world)
        self.shells, self.beams, self.fx, self.charging, self.power, self.angle_t = [], [], [], False, 0, 0
        self.chat, self.bubbles, self.crates = [], {}, []   # history [(who, text)], seat -> [text, frames left]
        self.turn = 0
        self.k = min((self.SW - PANEL_W) / W, self.SH / H)   # the host's field, scaled to fit this screen
        self.oy = self.SH - H * self.k
        self.draw_terrain()

    def begin_turn(self):
        self.nturn += 1
        self.world.wind = random.Random(self.seed * 7919 + self.nturn).randint(-10, 10)   # same wind on every PC
        self.crates = [c for c in self.crates if self.world.solid(c['x'])]   # its ground was dug away
        if self.nturn % DROP_EVERY == 0 and len(self.crates) < MAX_CRATES:   # supply plane: same drop on every PC
            rng = random.Random(self.seed * 15485863 + self.nturn)
            self.crates.append({'id': self.nturn, 'x': rng.uniform(.05, .95) * self.world.W, 'item': rng.choice(list(ITEMS)),
                                't0': time.perf_counter()})   # t0: only for the fly-over animation
        if self.nturn == 1:
            for t in self.tanks:
                if t.kind == 'Super':
                    self.fx.append([t.x, t.y - 80, 0, 0, 'SUPER TANK!'])
        t = self.tanks[self.turn]
        t.fuel = t.fuel_max
        if self.turn == self.me:
            self.state = 'aim'
        elif self.online():
            self.state = 'remote'
        else:
            self.state = 'ai'
            self.root.after(700, self.ai_fire)

    def end_turn(self):
        alive = {t.team for t in self.tanks if t.hp > 0}
        if len(alive) <= 1:
            self.state = 'over'
            self.result = 'DRAW' if not alive else 'YOU WIN!' if self.tanks[self.me].team in alive else 'YOU LOSE'
            return
        n = len(self.tanks)
        self.turn = next(s for s in ((self.turn + k) % n for k in range(1, n + 1)) if self.tanks[s].hp > 0)
        self.begin_turn()

    def ai_fire(self):
        if self.state != 'ai':
            return
        me = self.tanks[self.turn]
        foe = min((t for t in self.tanks if t.hp > 0 and t.team != me.team), key=lambda t: abs(t.x - me.x))
        me.face = 1 if foe.x > me.x else -1
        me.angle, p = ai_aim(self.world, me, foe, self.tanks, self.pick('AI'))
        self.angle_t = 90
        self.fire(p)

    def drive_over(self, t):
        """Your PC decides what you drove over and tells the others, so everyone applies the same pickups."""
        for c in self.crates[:]:
            if abs(c['x'] - t.x) < t.r + 8:
                if self.online():
                    self.broadcast(t='grab', p=t.seat, id=c['id'])
                self.collect(t, c)

    def collect(self, t, c):
        self.crates.remove(c)
        item = c['item']
        if item == 'HP':
            t.hp = min(t.hp_max, t.hp + 35)
        elif item == 'FUEL':
            t.fuel = t.fuel_max
        elif item == 'SHIELD':
            t.shield = 1
        else:
            t.boost = item
        self.fx.append([t.x, t.y - 70, 0, 0, c['item'] + '!'])

    def fire(self, power):
        t = self.tanks[self.turn]
        if self.online() and self.turn == self.me:
            self.broadcast(t='shot', p=self.me, x=t.x, face=t.face, angle=t.angle, power=power)
        t.last_power, self.charging = power, False
        self.shells = [make_shell(t, launch(self.world, t, t.angle, power))]
        t.boost = None
        self.state = 'fly'

    def start(self):
        self.name_box(False)
        mode, self.msg = self.pick('Mode'), ''
        self.kind = self.pick('Tank')
        try:
            os.makedirs(os.path.dirname(NAME_FILE), exist_ok=True)
            with open(NAME_FILE, 'w', encoding='utf-8') as f:
                f.write(self.name)
        except OSError:
            pass
        if mode == 'vs AI':
            self.kind = roll(self.kind)
            if self.pick('Map') == 'Random':
                self.new_game(random.getrandbits(31), self.map_name(), self.world.W, self.world.H,
                              [self.kind, self.tanks[1].kind], None, 0)
            else:
                self.preview(self.kind)
            return self.begin_turn()
        try:
            if mode == 'Host':
                self.listener = Lobby()
                self.is_host, self.state = True, 'lobby'
            else:
                self.links = [Link(WS('/join/' + self.addr))]
                self.is_host, self.lobby, self.sent, self.state = False, [], None, 'wait'
                self.send(self.links[0], t='hello', tank=self.kind, name=self.name, v=VERSION)
        except LookupError:
            self.msg = f'No game with code {self.addr or "(empty)"}'
        except (OSError, ValueError):
            self.close_net()
            self.msg = 'Server waking up? Retry in a minute'


    def start_match(self):
        """Host, in the lobby: deal the battle to everyone who has joined."""
        for l in [l for l in self.links if not l.kind]:   # still connecting: drop
            l.sock.close()
            self.links.remove(l)
        if not self.links:
            return
        teams = [self.my_team] + [l.team for l in self.links] if self.pick('Teams') == '2v2' else None
        if teams and len(set(teams)) < 2:
            self.msg = 'both teams need a player'
            return
        self.msg = ''
        self.listener.close()
        self.listener = None
        seed, W, H, map_name = random.getrandbits(31), self.SW - PANEL_W, self.SH, self.map_name()
        kinds = [roll(k) for k in [self.kind] + [l.kind for l in self.links]]
        names = [self.name] + [l.name for l in self.links]
        for i, l in enumerate(self.links):
            self.send(l, t='start', seed=seed, map=map_name, W=W, H=H, kinds=kinds, teams=teams, me=i + 1, names=names)
        self.sent = None
        self.new_game(seed, map_name, W, H, kinds, teams, 0, names)
        self.begin_turn()

    # ---- network: host in the middle, guests talk only to the host, host relays ----
    def send(self, link, **m):
        try:
            link.sock.sendall((json.dumps(m) + '\n').encode())
        except OSError:
            self.lost(link)

    def broadcast(self, skip=None, **m):
        for l in self.links[:]:
            if l is not skip:
                self.send(l, **m)

    def close_net(self):
        for l in self.links:   # say bye: Render's proxy sits on a plain hang-up for ~30 s
            try:
                l.sock.sendall(b'{"t": "bye"}\n')
            except OSError:
                pass
        for s in [l.sock for l in self.links] + [self.listener]:
            if s:
                s.close()
        self.links, self.listener = [], None

    def lost(self, link):
        if link not in self.links:
            return
        if self.is_host and self.state == 'lobby':   # someone left the lobby: no harm done
            link.sock.close()
            self.links.remove(link)
            return self.lobby_update()
        text = f'{self.who(self.links.index(link) + 1 if self.is_host else 0)} LEFT'
        self.links.remove(link)
        self.broadcast(t='end', text=text)
        self.close_net()
        if self.state not in ('menu', 'over'):
            self.state, self.result = 'over', text

    def lobby_update(self):
        kinds = [self.kind] + [l.kind or '...' for l in self.links]
        teams = [self.my_team] + [l.team for l in self.links]
        names = [self.name] + [l.name for l in self.links]
        for i, l in enumerate(self.links[:]):
            self.send(l, t='lobby', kinds=kinds, teams=teams, names=names, mode=self.pick('Teams'), me=i + 1)

    def poll_net(self):
        if self.listener and len(self.links) < MAX_PLAYERS - 1:
            try:
                self.links.append(Link(self.listener.accept()[0]))
            except (OSError, LookupError):   # nobody new, or they left before we paired up
                pass
        for link in self.links[:]:
            try:
                data = link.sock.recv(65536)
            except BlockingIOError:
                data = None
            except OSError:
                data = b''
            if data == b'':
                self.lost(link)
                continue
            link.buf += data or b''
            while link in self.links and b'\n' in link.buf:
                line, rest = link.buf.split(b'\n', 1)
                m = json.loads(line)
                if not self.on_msg(m, link):
                    break   # not ready yet (our explosion still playing): keep it queued
                link.buf = rest
                if self.is_host and m['t'] in ('aim', 'shot', 'grab', 'chat'):
                    self.broadcast(skip=link, **m)   # relay to the other guests, in the order we applied it
        if self.online() and self.state == 'aim':   # let everyone watch you drive and aim
            t = self.tanks[self.me]
            now = (t.x, t.face, t.angle)
            if now != self.sent:
                self.sent = now
                self.broadcast(t='aim', p=self.me, x=t.x, face=t.face, angle=t.angle)

    def on_msg(self, m, link):
        t = m['t']
        if t == 'chat':   # any time, even mid-explosion
            self.say(m['p'], str(m['text'])[:80])
        elif t == 'hello' and self.state == 'lobby' and m.get('v') != VERSION:
            self.send(link, t='end', text=f'UPDATE NEEDED v{VERSION}' if (m.get('v') or 0) < VERSION else 'HOST NEEDS UPDATE')
            link.sock.close()
            self.links.remove(link)
            return False
        elif t == 'hello' and self.state == 'lobby':
            link.kind = m['tank'] if m.get('tank') in TANK_OPTS else 'Rook'
            link.name = str(m.get('name') or '')[:NAME_LEN]
            link.team = (self.links.index(link) + 1) % 2   # default: alternate by join order
            self.lobby_update()
        elif t == 'team' and self.state == 'lobby':
            link.team = 1 if m['team'] else 0
            self.lobby_update()
        elif t == 'lobby':
            self.lobby, self.lobby_teams, self.lobby_mode, self.lobby_me = m['kinds'], m['teams'], m['mode'], m['me']
            self.names = [str(n)[:NAME_LEN] for n in m['names']]
        elif t == 'start' and self.state == 'wait':
            self.sent = None
            self.new_game(m['seed'], m['map'], m['W'], m['H'], m['kinds'], m['teams'], m['me'], m['names'])
            self.begin_turn()
        elif t == 'bye':
            self.lost(link)
        elif t == 'end':
            self.close_net()
            if self.state not in ('menu', 'over'):
                self.state, self.result = 'over', m['text']
        elif t in ('aim', 'shot', 'grab') and self.state in ('fly', 'boom'):
            return False   # their PC finished the last shot sooner; wait for ours
        elif t == 'grab' and self.state == 'remote' and m['p'] == self.turn:
            for c in [c for c in self.crates if c['id'] == m['id']]:
                self.collect(self.tanks[m['p']], c)
        elif t in ('aim', 'shot') and self.state == 'remote' and m['p'] == self.turn:
            them = self.tanks[m['p']]
            if them.angle != m['angle']:
                self.angle_t = 90
            them.x, them.face, them.angle = m['x'], m['face'], m['angle']
            them.settle(self.world)
            if t == 'shot':
                self.fire(m['power'])
        return True

    def say(self, seat, text):
        self.chat.append((self.label(seat), text))
        self.bubbles[seat] = [text, 300]

    def chat_key(self, k):
        """Enter opens the chat box (online, mid-game); Enter sends, Esc cancels."""
        if not self.chatting:
            self.chatting = True
            self.cv.itemconfigure(self.entry_win, state='normal')
            self.entry.focus_set()
            return
        if k == 'Return':
            text = self.entry.get().strip()[:80]
            if text and self.online():
                self.broadcast(t='chat', p=self.me, text=text)
                self.say(self.me, text)
        self.entry.delete(0, 'end')
        self.chatting = False
        self.cv.itemconfigure(self.entry_win, state='hidden')
        self.cv.focus_set()

    def click(self, e):   # the room code: click to copy, then paste it to friends
        X, Y = self.SW - PANEL_W, self.SH - PANEL_H + STRIP
        if self.state == 'lobby' and self.listener and X <= e.x <= self.SW and Y + 24 <= e.y <= Y + 56:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.listener.code)
            self.msg = f'{self.listener.code} copied - paste it to friends'

    def box_focus(self):   # a click grabs focus for the window; hand it back to an open text box
        if self.naming or self.chatting:
            self.entry.focus_set()

    def name_box(self, on):
        """The nickname is typed in the chat's text box too: a bare canvas gets no Korean IME."""
        if on == self.naming:
            return
        if on:
            self.entry.delete(0, 'end')
            self.entry.insert(0, self.name)
        else:
            self.name = self.entry.get().strip()[:NAME_LEN]
            self.entry.delete(0, 'end')
        self.naming = on
        self.cv.itemconfigure(self.entry_win, state='normal' if on else 'hidden')
        (self.entry if on else self.cv).focus_set()

    def press(self, e):
        k = e.keysym
        if self.naming and k not in ('Up', 'Down', 'Return', 'Escape'):
            return   # typing goes to the text box
        playing = self.state in ('aim', 'remote', 'fly', 'boom')
        if self.chatting or (k == 'Return' and self.online() and playing and not self.charging):
            if self.chatting and k not in ('Return', 'Escape'):
                return   # ordinary typing goes to the text box
            return self.chat_key(k)
        self.keys.add(k)
        if k == 'Escape':
            return self.root.destroy() if self.state == 'menu' else self.menu()
        if self.state == 'menu':
            rows = self.rows()
            self.row %= len(rows)
            name = rows[self.row]
            if k in ('Up', 'Down'):
                self.row = (self.row + (1 if k == 'Down' else -1)) % len(rows)
            elif k in ('Left', 'Right') and name not in ('Code', 'Name'):
                n = len({'Mode': MODES, 'Map': MAP_OPTS, 'Tank': TANK_OPTS, 'AI': LEVELS}[name])
                self.opt[name] = (self.opt[name] + (1 if k == 'Right' else -1)) % n
                if name == 'Map':
                    self.menu()
                elif name == 'Tank':
                    self.preview(self.menu_kind())
            elif name == 'Code' and k.lower() == 'v' and e.state & (0x4 if WIN else 0xC):   # Ctrl+V / Cmd+V (0x8 is NumLock on Windows)
                try:
                    self.addr = ''.join(c for c in self.root.clipboard_get().upper() if 'A' <= c <= 'Z')[:4]
                except Exception:   # empty clipboard (TclError)
                    pass
            elif name == 'Code' and k == 'BackSpace':
                self.addr = self.addr[:-1]
            elif name == 'Code' and len(e.char) == 1 and e.char.isascii() and e.char.isalpha() and len(self.addr) < 4:
                self.addr += e.char.upper()
            elif k == 'Return':
                self.start()
        elif self.state == 'lobby':
            if k in ('Up', 'Down'):
                self.lobby_row ^= 1
            elif k in ('Left', 'Right') and self.lobby_row == 0:
                self.opt['Teams'] ^= 1
                self.lobby_update()
            elif k in ('Left', 'Right'):
                self.my_team ^= 1
                self.lobby_update()
            elif k == 'Return':
                self.start_match()
        elif self.state == 'wait' and self.lobby and k in ('Left', 'Right'):   # guest picks a side
            self.send(self.links[0], t='team', team=1 - self.lobby_teams[self.lobby_me])
        elif self.state == 'aim':
            t = self.tanks[self.me]
            if k in ('Up', 'Down'):
                t.angle = max(t.amin, min(t.amax, t.angle + (1 if k == 'Up' else -1)))
                self.angle_t = 90
            elif k == 'space' and not self.charging:
                self.charging, self.power = True, 0
        elif self.state == 'over' and k == 'Return':
            self.menu()

    def release(self, e):
        self.keys.discard(e.keysym)
        if e.keysym == 'space' and self.charging and self.state == 'aim' and not self.chatting:
            self.fire(self.power)   # on the event itself, not next frame: a slow frame made the gauge overshoot

    def move(self, t, d):
        before = round(t.aim(t.angle))
        self.step_tank(t, d)
        if round(t.aim(t.angle)) != before:   # slope changed the real angle: show it on the tank
            self.angle_t = 90

    def step_tank(self, t, d):
        t.face = d
        nx = t.x + d * t.speed
        if t.fuel <= 0 or not 10 <= nx < self.world.W - 10 or not self.world.solid(nx):   # stops at the edge
            return
        ox, oy = t.x, t.y
        t.x = nx
        t.settle(self.world)
        if oy - t.y > 2.5 * t.speed + 8 * t.size:   # too steep to climb; the 8*size lets it roll over a crater lip or pebble
            t.x = ox
            t.settle(self.world)
        else:
            t.fuel -= 1

    def update(self):
        w = self.world
        if self.state == 'aim' and not self.chatting:
            t = self.tanks[self.me]
            if self.charging:
                if 'space' not in self.keys:
                    self.fire(self.power)
                else:
                    self.power += 1.2
                    if self.power >= 100:
                        self.fire(100)
            else:
                for k, d in (('Left', -1), ('Right', 1)):
                    if k in self.keys:
                        self.move(t, d)
                        self.drive_over(t)
        elif self.state == 'fly':
            booms, changed = advance(w, self.shells, self.beams, self.tanks)
            for x, y, r, hits, kind in booms:
                if kind == 'boom':
                    self.fx.append([x, y, r, 0, None])
                for tk, n in hits:
                    if n is None:
                        self.fx.append([tk.x, tk.y - 50, 0, 0, 'BLOCKED!'])
                    elif n:
                        self.fx.append([tk.x, tk.y - 50, 0, 0, f'-{n}'])
                    if tk.fell == 'new':
                        tk.fell = True
                        self.fx.append([tk.x, tk.y - 90, 0, 0, 'FELL!'])
            if changed:
                self.draw_terrain()
            if not self.shells and not self.beams:
                self.state, self.wait = 'boom', 45
        elif self.state == 'boom':
            self.wait -= 1
            if self.wait <= 0:
                self.end_turn()
        self.angle_t -= 1
        for b in self.bubbles.values():
            b[1] -= 1
        self.bubbles = {s: b for s, b in self.bubbles.items() if b[1] > 0}
        for f in self.fx:
            f[3] += 1
        self.fx = [f for f in self.fx if f[3] < 60]

    def tick(self):
        self.poll_net()
        now = time.perf_counter()
        self.acc = min(self.acc + now - self.last, 0.25)
        self.last = now
        while self.acc >= DT:
            self.update()
            self.acc -= DT
        self.draw()
        self.root.after(8, self.tick)

    # ---- drawing: black ink with a near-white edge so it reads on dark and light desktops; pure white is see-through ----
    def line(self, *xy, w=1, tags=None, **kw):
        tags = tags or self.layer
        self.cv.create_line(*xy, fill=LITE, width=w + 2, tags=tags, **{**kw, 'arrowshape': (10, 12, 5)} if kw else {})
        self.cv.create_line(*xy, fill=INK, width=w, tags=tags, **kw)

    def shape(self, kind, *xy, fill=INK, **kw):   # kind: polygon / oval / rectangle / arc
        make = getattr(self.cv, 'create_' + kind)
        make(*xy, fill='', outline=LITE, width=3, tags=self.layer, **kw)
        make(*xy, fill=fill, outline=INK, width=1, tags=self.layer, **kw)

    def text(self, x, y, s, size=10, anchor='center', ink=INK, edge=LITE):
        font = (FONT, size + FONT_BUMP, 'bold')
        for dx, dy in ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)):
            self.cv.create_text(x + dx, y + dy, text=s, fill=edge, font=font, anchor=anchor, tags=self.layer)
        self.cv.create_text(x, y, text=s, fill=ink, font=font, anchor=anchor, tags=self.layer)

    def draw_terrain(self):
        w = self.world
        self.cv.delete('terrain')
        x = 0
        while x < w.W:   # each stretch of ground: its surface, walls down into holes, and any underside
            if not w.solid(x):
                x += 1
                continue
            a = x
            while x < w.W and w.solid(x):
                x += 1
            xs = list(range(a, x - 1, 2)) + [x - 1]
            top = [(c, w.ground[c]) for c in xs]
            top = ([(a, w.floor[a])] if a else []) + top + ([(x - 1, w.floor[x - 1])] if x < w.W else [])
            if len(top) > 1:
                self.line(top, w=2, tags='terrain')
            run = []
            for c in xs + [None]:
                if c is not None and w.floor[c] < w.H:
                    run.append((c, w.floor[c]))
                    continue
                if run:   # underside of floating ground, with a cliff face where it meets full-depth ground
                    run = ([(run[0][0], w.H)] if run[0][0] > a else []) + run + ([(c, w.H)] if c is not None else [])
                    if len(run) > 1:
                        self.line(run, w=2, tags='terrain')
                    run = []
        self.fit('terrain')
        self.cv.tag_lower('terrain')

    def fit(self, tag):   # world coords -> this screen (a joiner's screen may differ from the host's)
        if self.k != 1 or self.oy:
            self.cv.scale(tag, 0, 0, self.k, self.k)
            self.cv.move(tag, 0, self.oy)

    def draw_tank(self, t, label, show_angle):
        x, y, s, k = t.x, t.y, t.size, t.kind
        fill = INK if t.hp > 0 else ''   # wrecks are hollow
        P = lambda *pts: [c for p in pts for c in t.to_screen(*p)]   # unit coords -> mirrored, tilted screen coords
        poly = lambda *pts: self.shape('polygon', P(*pts), fill=fill)
        tread = lambda: poly((-15, 0), (15, 0), (17, 3), (15, 5), (-15, 5), (-17, 3))

        def oval(dx, dy, r, c=fill):
            cx, cy = t.to_screen(dx, dy)
            self.shape('oval', cx - r * s, cy - r * s, cx + r * s, cy + r * s, fill=c)
        (px, py), (bx, by) = t.pivot(), t.muzzle(t.angle)
        if k == 'Hydra':   # three thin barrels side by side
            L = math.hypot(bx - px, by - py) or 1
            nx, ny = -(by - py) / L * 3 * s, (bx - px) / L * 3 * s
            for o in (-1, 0, 1):
                self.line(px + o * nx, py + o * ny, bx + o * nx, by + o * ny, w=2)
        else:
            self.line(px, py, bx, by, w=max(2, round(t.bw * s)))
        if k == 'Bulwark':      # heavy: wide tracks with road wheels, sloped armour, boxy turret
            poly((-16, 0), (16, 0), (18, 4), (16, 7), (-16, 7), (-18, 4))
            for dx in (-11, -4, 3, 10):
                oval(dx, 3.5, 2, '')
            poly((-16, 7), (-16, 14), (12, 14), (17, 9), (17, 7))
            poly((-9, 14), (-9, 20), (5, 20), (8, 17), (8, 14))
        elif k == 'Needle':     # sniper: low wedge, tiny turret, long thin gun
            poly((-13, 0), (13, 0), (14, 2), (13, 4), (-13, 4), (-14, 2))
            poly((-14, 4), (-12, 8), (2, 8), (16, 4))
            oval(-3, 9, 3.5)
        elif k == 'Mortar':     # artillery: dome turret, short fat barrel with a muzzle ring
            tread()
            poly((-13, 5), (-13, 9), (13, 9), (13, 5))
            cx, cy = t.to_screen(0, 9)
            self.shape('arc', cx - 10 * s, cy - 10 * s, cx + 10 * s, cy + 10 * s, fill=fill, start=t.tilt, extent=180, style='pieslice')
            r = t.bw * .5 * s
            self.shape('oval', bx - r, by - r, bx + r, by + r, fill=fill)
        elif k == 'Skylance':   # uplink: flat hull, mast with a dish pointing at the sky
            tread()
            poly((-14, 5), (-12, 10), (12, 10), (14, 5))
            oval(2, 11, 4)
            self.line(*t.to_screen(-8, 10), *t.to_screen(-8, 17), w=2)
            cx, cy = t.to_screen(-8, 20)
            self.shape('arc', cx - 7 * s, cy - 7 * s, cx + 7 * s, cy + 7 * s, fill=fill, start=t.tilt + 200, extent=140, style='chord')
        elif k == 'Hydra':      # multi-launcher: boxy turret feeding three barrels
            tread()
            poly((-14, 5), (-11, 11), (11, 11), (14, 5))
            poly((-6, 10), (-6, 16), (6, 16), (6, 10))
        elif k == 'Mole':       # digger: hull with a big drill cone on the nose
            tread()
            poly((-14, 5), (-12, 11), (10, 11), (13, 5))
            poly((12, 2), (12, 12), (25, 7))
            for dx in (15, 19):
                self.line(*t.to_screen(dx, 3 + (dx - 12) * .35), *t.to_screen(dx, 11 - (dx - 12) * .35))
            oval(-3, 12, 4.5)
        elif k == 'Super':      # SUPER: sleek hull, missile pod on the turret, radar mast
            tread()
            poly((-15, 5), (-12, 11), (12, 11), (16, 5))
            poly((-8, 11), (-6, 17), (7, 17), (10, 11))
            poly((-6, 17), (-6, 21), (4, 21), (6, 17))
            self.line(*t.to_screen(-11, 11), *t.to_screen(-14, 22), w=2)
            oval(-14, 23, 2.5)
        else:                   # Rook: the classic
            tread()
            poly((-14, 5), (-10, 11), (10, 11), (14, 5))
            oval(0, 12, 6)
        if t.shield and t.hp > 0:
            cx, cy = t.center()
            R = t.r + 9
            self.shape('oval', cx - R, cy - R, cx + R, cy + R, fill='', dash=(4, 3))
        if t.seat == self.me and self.state in ('aim', 'menu') and t.hp > 0:   # your barrel's allowed range
            (px, py), R = t.pivot(), (t.blen + 7) * s
            lo, hi = t.aim(t.amin), t.aim(t.amax)
            self.shape('arc', px - R, py - R, px + R, py + R, start=lo if t.face > 0 else 180 - hi, extent=hi - lo,
                       style='arc', fill='')
        if t.hp <= 0:   # wreck: hollow hull, a big X over it, and smoke curling up
            cx, cy = t.center()
            r = 11 * s
            self.line(cx - r, cy - r, cx + r, cy + r, w=3)
            self.line(cx - r, cy + r, cx + r, cy - r, w=3)
            for i in range(3):
                f = (time.perf_counter() / 1.8 + i / 3) % 1   # 0..1 through each puff's rise
                sx, sy, sr = cx + 4 * s * math.sin(f * 6 + i * 2), cy - 12 * s - 24 * s * f, (2 + 5 * f) * s
                self.shape('oval', sx - sr, sy - sr, sx + sr, sy + sr, fill='')
        top, half = y -(t.pdy + t.blen + 3) * s, 18 * t.hp_max / 100   # above the barrel's reach; bar length = max HP
        if t.hp > 0:   # a wreck's smoke goes where the empty bar was
            self.bar(x - half, top - 21, 100 * t.hp / t.hp_max, w=2 * half, h=5)
        self.text(x, top - 30, label + (f' {t.boost}' if t.boost else ''), 9)
        if t.seat == self.me and self.charging:   # power gauge right under the HP bar while Space is held
            self.bar(x - 30, top - 9, self.power, t.last_power, w=60, h=5, grid=True)
        if show_angle:
            self.text(x, top - 47, f'{round(t.aim(t.angle))}\N{DEGREE SIGN}', 14)
        if t.seat == self.turn and self.state in ('aim', 'ai', 'remote') and int(time.perf_counter() * 3) % 2:
            tip = top - (60 if show_angle else 41)   # blinking turn marker above the label / angle
            self.shape('polygon', x - 7, tip - 9, x + 7, tip - 9, x, tip)

    def draw_crate(self, c, now):
        """The plane crosses in PLANE_S seconds and the crate parachutes down from where it passes overhead.
        Looks only: in the game the crate is on the ground from the moment it's dropped."""
        W, x = self.world.W, c['x']
        gy, e = self.world.ground[int(x)], now - c['t0']
        px = -60 + e * (W + 120) / PLANE_S
        if px < W + 60:
            self.shape('polygon', px - 30, 47, px + 22, 47, px + 30, 51, px + 22, 55, px - 30, 55)   # body
            self.shape('polygon', px - 4, 51, px + 6, 51, px - 8, 67, px - 14, 67)                  # wing
            self.shape('polygon', px - 30, 47, px - 24, 47, px - 32, 36, px - 36, 36)               # tail
        drop = (x + 60) * PLANE_S / (W + 120)   # when the plane is overhead
        if e < drop:
            return
        y = min(gy, 60 + (e - drop) * 220)
        if y < gy:   # still under its parachute
            self.shape('arc', x - 14, y - 40, x + 14, y - 12, start=0, extent=180, style='chord', fill='')
            self.line(x - 14, y - 26, x - 6, y - 12)
            self.line(x + 14, y - 26, x + 6, y - 12)
        self.shape('rectangle', x - 8, y - 12, x + 8, y, fill=LITE)
        self.line(x - 8, y - 6, x + 8, y - 6)
        self.text(x, y - 20, c['item'], 8)

    def bar(self, x, y, val, mark=None, w=200, h=10, grid=False):
        k = w / 100
        self.shape('rectangle', x, y, x + w, y + h, fill='')
        if val > 0:
            self.shape('rectangle', x, y, x + k * val, y + h)
        if grid:   # tick under the bar every 10%, longer at 50%
            for i in range(1, 10):
                self.line(x + i * w / 10, y + h, x + i * w / 10, y + h + (5 if i == 5 else 3))
        if mark is not None:
            self.line(x + k * mark, y - 4, x + k * mark, y + h + 4, w=2)

    def bubble(self, x, y, s):
        cv = self.cv
        tid = cv.create_text(x, y, text=s, fill=INK, font=CHAT_FONT, width=180, anchor='s', tags='dyn')
        x1, y1, x2, y2 = cv.bbox(tid)
        cv.create_rectangle(x1 - 6, y1 - 4, x2 + 6, y2 + 4, fill=LITE, outline=INK, tags='dyn')
        cv.create_polygon(x - 5, y2 + 4, x + 5, y2 + 4, x, y2 + 11, fill=LITE, outline=INK, tags='dyn')   # tail
        cv.create_line(x - 4, y2 + 4, x + 5, y2 + 4, fill=LITE, tags='dyn')
        cv.tag_raise(tid)

    def draw_chat(self):
        if not self.chat or self.state == 'menu':
            return
        cv, X = self.cv, self.SW - PANEL_W
        bottom = self.SH - PANEL_H - 2 - (26 if self.chatting else 0)   # the text box sits under the history
        tid = cv.create_text(X + 8, bottom - 4, text='\n'.join(f'{who}: {s}' for who, s in self.chat[-5:]),
                             fill=LITE, font=CHAT_FONT, width=PANEL_W - 16, anchor='sw', tags='dyn')
        y1 = cv.bbox(tid)[1]
        cv.create_rectangle(X, y1 - 4, self.SW - 1, bottom, fill=INK, outline=LITE, tags='dyn')
        cv.tag_raise(tid)

    def draw(self):
        cv, w = self.cv, self.world
        cv.delete('dyn')
        self.layer = ('dyn', 'wdyn')
        now = time.perf_counter()
        for c in self.crates:
            self.draw_crate(c, now)
        for t in self.tanks:
            self.draw_tank(t, self.label(t.seat), t.seat == self.turn and self.angle_t > 0)
        for x, f, dmg, hw in self.beams:   # Skylance: targeting line, then the beam itself
            gy = w.ground[min(w.W - 1, max(0, int(x)))]
            if f < BEAM_AT:
                self.line(x, 0, x, gy, dash=(4, 6))
            else:
                self.shape('rectangle', x - hw * .6, 0, x + hw * .6, gy)
        for sh in self.shells:
            x, y = sh['s'][0], sh['s'][1]
            if y < 0:
                self.shape('polygon', x, 2, x - 6, 12, x + 6, 12)
            else:
                look = MISSILES[sh['look']][1]
                if isinstance(look, tuple):
                    vx, vy = sh['s'][2], sh['s'][3]
                    n = math.hypot(vx, vy) or 1
                    c, si = vx / n, vy / n
                    self.shape('polygon', *(v for u, q in look for v in (x + u * c - q * si, y + u * si + q * c)))
                else:
                    self.shape('oval', x - look, y - look, x + look, y + look)
        for x, y, r, f, text in self.fx:
            if text:
                self.text(x, y - f, text, 14)
            elif f < 18:
                rr = r * min(1, f / 8)
                self.shape('oval', x - rr, y - rr, x + rr, y + rr, fill='')
        self.fit('wdyn')
        self.layer = ('dyn',)
        for seat, b in self.bubbles.items():   # speech bubbles in screen space so they don't shrink with the field
            t = self.tanks[seat]
            top = t.y - (t.pdy + t.blen + 3) * t.size - 62
            self.bubble(t.x * self.k, self.oy + top * self.k, b[0])
        self.draw_chat()

        X, Y = self.SW - PANEL_W, self.SH - PANEL_H + STRIP
        cv.create_rectangle(X, Y - STRIP, self.SW - 1, Y, fill=INK, outline=LITE, tags='dyn')
        cv.create_text(X + PANEL_W / 2, Y - STRIP / 2, text=f'SHOOTIT v{VERSION}' if self.focused() else 'CLICK HERE TO PLAY',
                       fill=LITE, font=(FONT, 10 + FONT_BUMP, 'bold'), tags='dyn')
        self.shape('rectangle', X + 1, Y, self.SW - 2, self.SH - 2, fill='')
        txt = lambda x, y, s, size=10: self.text(X + x, Y + y, s, size, anchor='w')
        if self.state == 'menu':
            rows = self.rows()
            self.name_box(rows[self.row % len(rows)] == 'Name')
            for i, name in enumerate(rows):
                sel = i == self.row % len(rows)
                txt(16, 18 + i * 20, ('> ' if sel else '   ') + name, 11)
                typed = {'Code': (self.addr, 'type code'),
                         'Name': (self.entry.get()[:NAME_LEN] if self.naming else self.name, 'type nickname')}.get(name)
                val = (typed[0] + ('_' if sel else '')) or typed[1] if typed else f'<  {self.pick(name)}  >'
                txt(110, 18 + i * 20, val, 11)
            if self.pick('Tank') == 'Random':
                txt(16, 116, f'a random tank - {SUPER_CHANCE:.0%} SUPER!', 9)
                txt(16, 134, f'* SUPER: {SPECIAL_TEXT["homing"]}', 8)
            else:
                hp, dmg, blast, spd, fuel = TANKS[self.pick('Tank')]
                txt(16, 116, f'HP{hp} DMG{dmg} BLAST{blast} FUEL{fuel}', 9)
                special = SPECIAL.get(self.pick('Tank'))
                txt(16, 134, f'* {SPECIAL_TEXT[special]}' if special else '', 8)
            txt(16, 152, self.msg, 9)
            txt(16, 172, 'Arrows: choose  Enter: play', 8)
            return
        if self.state == 'lobby':
            txt(16, 14, 'LOBBY - friends join with code:', 9)
            txt(16, 40, self.listener.code, 22)
            txt(110, 42, '< click to copy', 8)
            two = self.pick('Teams') == '2v2'
            txt(16, 76, f'{">" if self.lobby_row == 0 else " "}Teams <{self.pick("Teams")}>', 10)
            if two:
                txt(166, 76, f'{">" if self.lobby_row == 1 else " "}My team <{"AB"[self.my_team]}>', 10)
            kinds = [self.kind] + [l.kind or '...' for l in self.links]
            teams = [self.my_team] + [l.team for l in self.links]
            for i, kind in enumerate(kinds):
                team = f'  team {"AB"[teams[i]]}' if two else ''
                who = f'{self.name or "P1"} (YOU)' if i == 0 else self.links[i - 1].name or f'P{i + 1}'
                txt(16, 98 + i * 15, f'{who} {kind}{team}', 9)
            txt(16, 160, self.msg, 8)
            txt(16, 176, 'Enter: start  Esc: cancel' if self.links else 'waiting for friends...', 8)
            return
        if self.state == 'wait':
            txt(16, 18, 'JOINED!' if self.lobby else 'JOINING...', 12)
            txt(16, 44, 'waiting for host to start' if self.lobby else self.addr, 9)
            two = self.lobby and self.lobby_mode == '2v2'
            for i, kind in enumerate(self.lobby):
                you = ' (YOU)' if i == self.lobby_me else ''
                txt(16, 72 + i * 18, f'{self.who(i)}{you} {kind}' + (f'  team {"AB"[self.lobby_teams[i]]}' if two else ''), 9)
            txt(16, 160, 'Left/Right: switch team' if two else '', 8)
            txt(16, 176, 'Esc: cancel', 8)
            return
        scores = '  '.join(f'{self.label(t.seat)} {t.hp}' for t in self.tanks)
        if self.state == 'over':
            txt(16, 40, self.result, 22)
            txt(16, 90, scores, 9)
            txt(16, 150, 'Enter/Esc: menu', 9)
            return
        t, me = self.tanks[self.turn], self.tanks[self.me]
        txt(16, 18, 'YOUR TURN' if self.turn == self.me else 'AI AIMING...' if self.state == 'ai' else
            f"{self.label(self.turn)}'S TURN", 12)
        txt(170, 18, 'WIND', 9)
        txt(222, 18, f'{abs(w.wind)}', 11)
        d = (w.wind > 0) - (w.wind < 0)
        if d:   # fixed-size arrow: direction only
            self.line(X + 268 - 14 * d, Y + 18, X + 268 + 14 * d, Y + 18, w=3, arrow='last')
        else:
            txt(250, 18, 'CALM', 8)
        for i in range(10):   # strength: one box per point, filled from the side the wind blows from
            bx = X + 170 + i * 12
            on = i < abs(w.wind) if d >= 0 else i >= 10 - abs(w.wind)
            self.shape('rectangle', bx, Y + 30, bx + 9, Y + 37, fill=LITE if on else '')
            if on:   # white box + black core reads on both dark and light desktops
                self.cv.create_rectangle(bx + 3, Y + 32, bx + 7, Y + 36, fill=INK, outline='', tags='dyn')
        txt(16, 52, f'ANGLE  {round(t.aim(t.angle))}\N{DEGREE SIGN}', 11)
        txt(150, 52, f'= {t.angle} {"+" if t.face * t.tilt >= 0 else "-"} {abs(round(t.tilt))} slope', 8)
        txt(16, 76, 'POWER', 9)
        self.bar(X + 80, Y + 71, self.power if self.charging else 0 if self.state == 'aim' else t.last_power or 0, me.last_power, grid=True)
        txt(16, 98, 'FUEL', 9)
        self.bar(X + 80, Y + 93, 100 * me.fuel / me.fuel_max)
        txt(16, 124, scores, 9 if len(self.tanks) > 2 else 10)
        extra = ([ITEMS[me.boost]] if me.boost else []) + (['shield up'] if me.shield else [])
        txt(16, 146, ' | '.join(extra), 8)
        txt(16, 168, 'Arrows/SPACE play  Enter chat' if self.online() else 'Arrows aim/move, hold SPACE', 8)


def selftest():
    random.seed(1)
    for name in MAPS:
        w = World(1600, 1000, name)
        assert all(0 < g <= 1000 for g in w.ground), name
        assert sum(map(w.solid, range(1600))) > 600, name
    w = World(1600, 1000, 'Bridge')   # dig through the bridge: the tank on it falls and dies
    t = Tank('Rook', 800, 1)
    t.settle(w)
    assert t.hp > 0 and w.floor[800] < 1000
    for _ in range(6):
        explode(w, 800, w.ground[800], 40, [], 0)
    t.settle(w)
    assert not w.solid(800) and t.hp == 0 and t.fell == 'new'
    s = [800, w.ground[800] - 50, 0, 5]
    assert step(s, w, 0, []) is None and any(step(s, w, 0, []) for _ in range(200)), 'a shell falls through the hole'
    w = World(1600, 1000, 'Hills')
    w.wind = 8
    me, foe = Tank('Rook', 150, 1), Tank('Rook', 1450, -1)
    for t in (me, foe):
        t.settle(w)
    assert simulate(w, me, 45, 60, 8, [me, foe])[1] != simulate(w, me, 45, 60, -8, [me, foe])[1], 'wind ignored'
    for kind in ('Mortar', 'Needle'):   # the AI keeps to its tank's barrel range
        lo, hi = ANGLES[kind]
        assert lo <= ai_aim(w, Tank(kind, 150, 1), foe, [me, foe], 'Easy')[0] <= hi, kind
    a, p = ai_aim(w, me, foe, [me, foe], 'Extreme')
    r, x, y = simulate(w, me, a, p, w.wind, [me, foe])
    assert r != 'out' and math.hypot(x - foe.center()[0], y - foe.center()[1]) < me.blast, (a, p, r, x, y)
    g0 = w.ground[800]
    hits = explode(w, 800, g0, 40, [me, foe], 30)
    assert w.ground[800] > g0 and all(n == 0 for _, n in hits)
    hits = explode(w, *foe.center(), 40, [me, foe], 30)
    assert hits[1][1] == 30 and foe.hp == 70
    ramp = World(1000, 800, 'Hills')
    ramp.ground = [800 - x * 0.3 for x in range(1000)]   # rises to the right
    t = Tank('Rook', 500, 1)
    t.settle(ramp)
    assert t.aim(45) > 45 and (setattr(t, 'face', -1) or t.aim(45) < 45), 'uphill must add slope, downhill subtract'
    for kind in TANKS:   # muzzle must clear the tank's own hitbox or it shoots itself
        t = Tank(kind, 500, 1)
        t.settle(w)
        assert all(math.dist(t.muzzle(a), t.center()) > t.r for a in range(91)), kind
    specials_selftest()
    update_selftest()
    net_selftest(teams=False)
    net_selftest(teams=True)
    print('ok')


def update_selftest():
    global UPDATE_URL, CACHE
    import tempfile, pathlib
    saved = UPDATE_URL, CACHE
    with tempfile.TemporaryDirectory() as d:
        remote, CACHE = pathlib.Path(d, 'remote.pyw'), os.path.join(d, 'cache', 'shootit.pyw')
        UPDATE_URL = remote.as_uri()
        remote.write_text(f'VERSION = {VERSION}\n')
        assert newest_code() is None, 'same version: keep ours'
        remote.write_text(f'VERSION = {VERSION + 1}\nbroken(:\n')
        assert newest_code() is None and not os.path.exists(CACHE), 'a broken download must not be kept'
        remote.write_text(f'VERSION = {VERSION + 1}\nx = 1\n')
        assert version_of(newest_code()) == VERSION + 1 and os.path.exists(CACHE)
        remote.write_text(f'VERSION = {VERSION - 1}\n')
        assert version_of(newest_code()) == VERSION + 1, 'an older remote must not replace a newer cache'
    UPDATE_URL, CACHE = saved


def specials_selftest():
    def fire(kind, angle=50, power=62, flat=True):
        w = World(1600, 1000, 'Hills')
        if flat:
            w.ground = [800.0] * 1600
        shooter, target = Tank(kind, 200, 1), Tank('Rook', 1300, -1)
        for t in (shooter, target):
            t.settle(w)
        shells, beams, booms = [make_shell(shooter, launch(w, shooter, angle, power))], [], []
        for _ in range(2000):
            booms += advance(w, shells, beams, [shooter, target])[0]
            if not shells and not beams:
                return w, booms
        raise AssertionError(kind + ' never finished')
    assert len(fire('Hydra')[1]) == 6, 'Hydra should split into six explosions'
    w, booms = fire('Rook')
    rook_depth = max(w.ground) - 800
    w, booms = fire('Mole')
    assert max(w.ground) - 800 > rook_depth + 20, 'Mole should drill deeper than a normal shell'
    w, booms = fire('Skylance')
    assert booms[0][4] == 'beam' and 800 + BEAM_DIG <= max(w.ground) <= 800 + BEAM_DIG + 1, 'Skylance shaft depth'
    hide = Tank('Rook', 700, 1)   # under a roof: only the beam reaches it
    w = World(1600, 1000, 'Hills')
    w.ground = [800.0] * 1600
    hide.settle(w)
    hits = beam_strike(w, 705, 26, [hide], 45)
    assert hits[0][1] == 45

    def homing_hits(miss_by):   # aim to land miss_by px short of the foe, then see if the SUPER missile finds it
        w = World(1600, 1000, 'Hills')
        w.ground = [800.0] * 1600
        me, foe = Tank('Super', 200, 1, 0, 0), Tank('Rook', 1100, -1, 1, 1)
        for t in (me, foe):
            t.settle(w)
        p = min(range(20, 101), key=lambda p: abs(simulate(w, me, 45, p, 0, [foe])[1] - (foe.x - miss_by)))
        shells, beams = [make_shell(me, launch(w, me, 45, p))], []
        for _ in range(2000):
            if not shells:
                break
            advance(w, shells, beams, [me, foe])
        return foe.hp < foe.hp_max
    assert homing_hits(60), 'homing should turn a near miss into a hit'
    assert not homing_hits(400), 'homing must not reach across the map'
    me = Tank('Rook', 200, 1)
    me.shield = 1
    assert (hurt(me, 0), hurt(me, 1), hurt(me, 30), me.shield, me.hp) == (0, None, 30, 0, me.hp_max - 30), 'shield blocks one hit'
    w = World(1600, 1000, 'Hills')
    w.ground = [800.0] * 1600
    me.x, me.fuel, me.hp = 300, 999, me.hp_max
    me.settle(w)
    explode(w, 300, 800, 40, [], 0)   # stuck in a crater: must climb out over the lip
    world = type('G', (), {'world': w})()
    for _ in range(120):
        Game.step_tank(world, me, 1)
    assert me.x > 345, 'tank should drive out of its crater'
    w.ground = [800.0] * 400 + [760.0] * 1200   # a 40 px wall still stops it
    me.x = 370
    me.settle(w)
    for _ in range(60):
        Game.step_tank(world, me, 1)
    assert me.x < 400, 'a tall wall must stop the tank'
    sw = [make_shell(Tank(k, 0, 1), [0, 0, 0, 0])['look'] for k in ('Needle', 'Bulwark')]
    assert MISSILES[sw[0]][0] > MISSILES[sw[1]][0], 'a dart drifts more than a slug'
    me.boost = '2X'
    assert make_shell(me, [0, 0, 0, 0])['dmg'] == 2 * me.dmg


def net_selftest(teams):
    """Host + 2 guests through a local relay.py, no window: everyone must see the identical battle."""
    global RELAY, NAME_FILE
    NAME_FILE = os.devnull
    import asyncio, relay
    loop = asyncio.new_event_loop()
    server = loop.run_until_complete(asyncio.start_server(relay.handle, '127.0.0.1', 0))
    threading.Thread(target=loop.run_forever, daemon=True).start()
    RELAY = f'ws://127.0.0.1:{server.sockets[0].getsockname()[1]}'

    class Stub:   # stands in for Tk: every call is a no-op
        def __getattr__(self, name):
            return lambda *a, **k: None
    games = [object.__new__(Game) for _ in range(3)]
    for g, size in zip(games, ((1600, 900), (1200, 700), (1920, 1040))):   # different screens on purpose
        g.cv = g.root = Stub()
        g.focused = lambda: True
        g.setup(*size)
    host, g1, g2 = games
    host.name, g1.name, g2.name = 'Ann', 'Bo', ''   # P3 leaves it empty: shows as P3
    host.opt['Map'], seen = MAP_OPTS.index('Random'), set()   # vs AI: the menu hides the map, Enter rolls it
    for _ in range(20):
        host.menu()
        assert host.world.name == 'Hills'
        host.start()
        seen.add(host.world.name)
    assert len(seen) > 1, seen
    host.menu()
    host.opt['Mode'], host.opt['Teams'], host.opt['Map'] = 1, int(teams), MAP_OPTS.index('Random')   # every guest must get the host's roll
    host.start()
    g1.opt['Mode'], g1.addr = 2, 'QQQQ' if host.listener.code != 'QQQQ' else 'ZZZZ'
    g1.start()
    assert g1.state == 'menu' and g1.msg.startswith('No game'), g1.msg
    for g, kind in ((g1, 4), (g2, len(TANK_OPTS) - 1)):
        g.opt['Mode'], g.opt['Tank'], g.addr = 2, kind, host.listener.code   # join by room code
        g.start()

    def pump(done):
        for _ in range(4000):
            for g in games:
                g.poll_net()
                g.update()
            if done():
                return
            time.sleep(0.001)
        raise AssertionError('stuck: ' + ' '.join(g.state for g in games))

    def same():
        for g in games[1:]:
            assert g.world.ground == host.world.ground, 'terrain differs'
            assert g.world.wind == host.world.wind, 'wind differs'
            for a, b in zip(host.tanks, g.tanks):
                assert (a.kind, a.x, a.y, a.hp, a.team, a.boost) == (b.kind, b.x, b.y, b.hp, b.team, b.boost), (a.__dict__, b.__dict__)
            assert [(c['x'], c['item']) for c in g.crates] == [(c['x'], c['item']) for c in host.crates], 'crates differ'

    pump(lambda: len(host.links) == 2 and all(l.kind for l in host.links) and all(len(g.lobby) == 3 for g in (g1, g2)))
    if teams:   # default A,B,A; P3 switches to B, so it's P1 alone against P2+P3
        assert g2.lobby_teams == [0, 1, 0] and g2.lobby_me == 2
        g2.press(type('E', (), {'keysym': 'Right', 'char': ''})())
        pump(lambda: g1.lobby_teams == [0, 1, 1])
        host.my_team = 1
        host.start_match()
        assert host.state == 'lobby' and host.msg, 'everyone on one team must not start'
        host.my_team = 0
    assert g1.lobby[2] == 'Random', g1.lobby
    host.start_match()
    pump(lambda: host.state == 'aim' and g1.state == g2.state == 'remote')
    assert [g.me for g in games] == [0, 1, 2] and [t.kind for t in g2.tanks][:2] == ['Rook', 'Skylance'] and g2.tanks[2].kind in TANKS
    same()
    assert (host.label(1), g1.label(0), g1.label(1), g2.label(1)) == ('Bo', 'Ann', 'YOU', 'Bo' if not teams else '[Bo]')
    for g in games:   # a 2X crate just ahead of the host: driven over, and every PC must agree
        g.crates.append({'id': 0, 'x': g.tanks[0].x + 30, 'item': '2X', 't0': 0})
    host.keys = {'Right'}
    pump(lambda: host.tanks[0].fuel < host.tanks[0].fuel_max - 20)
    host.keys = set()
    pump(lambda: all(not g.crates and g.tanks[0].boost == '2X' for g in games))
    for shooter, power in ((host, 72), (g1, 60), (g2, 55)):   # one full round, each special included
        nxt = games[(shooter.me + 1) % 3]
        shooter.tanks[shooter.me].angle = 50
        shooter.fire(power)
        pump(lambda: nxt.state == 'aim' and all(g.state == 'remote' and g.nturn == nxt.nturn for g in games if g is not nxt))
        same()
        if shooter is host:
            assert host.tanks[0].boost is None, '2X used up by the shot'
    assert all(len(g.crates) == 1 for g in games), 'supply plane drops on turn 3'
    g2.broadcast(t='chat', p=2, text='안녕 all')
    g2.say(2, '안녕 all')
    pump(lambda: host.chat and g1.chat)
    assert host.chat[-1][1] == g1.chat[-1][1] == '안녕 all' and g1.bubbles[2][0] == '안녕 all'
    if teams:
        assert [t.team for t in host.tanks] == [0, 1, 1]
        assert host.label(2) == 'P3' and g1.label(2) == '[P3]', 'P3 switched to team B, with P2'
    g1.menu()   # one guest quits: the match ends for everyone with a reason
    pump(lambda: host.state == 'over' and g2.state == 'over')
    assert host.result == g2.result == 'Bo LEFT', (host.result, g2.result)
    host.menu()
    g2.menu()


if __name__ == '__main__':
    if '--test' in sys.argv:
        selftest()
    elif os.environ.get('SHOOTIT_UPDATED') or not (code := newest_code()):   # already the newest copy
        Game()
    else:
        os.environ['SHOOTIT_UPDATED'] = '1'
        try:
            exec(compile(code, CACHE, 'exec'), {'__name__': '__main__', '__file__': CACHE})
        except ImportError:   # needs a module this exe doesn't have: play the built-in version
            Game()
