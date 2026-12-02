"""ShootIt relay: lets players behind home routers find each other. Python stdlib only; Render runs `python relay.py`.
Host  GET /host       -> 101 + header X-Room: CODE, then one 'gid' message per guest who joins.
Guest GET /join/CODE  -> 101 (404 if no open room), then waits for the host to pair with it.
Host  GET /pair/GID   -> 101; from then on every message is copied between that guest and this connection.
The game's own protocol (one JSON object per message) passes through untouched."""
import asyncio, base64, hashlib, os, random

MAX_MSG = 1 << 16
GUESTS = 3
LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ'   # no I/O: they look like 1/0
rooms = {}     # code -> {'w': host lobby writer, 'n': guests in the room, 'gids': guests waiting for a pair}
waiting = {}   # gid -> future the host's /pair connection fills with (reader, writer, done)


def frame(data, op=1):   # server -> client: unmasked
    n = len(data)
    size = bytes([n]) if n < 126 else b'\x7e' + n.to_bytes(2, 'big') if n < 65536 else b'\x7f' + n.to_bytes(8, 'big')
    return bytes([0x80 | op]) + size + data


async def read(r):
    b0, b1 = await r.readexactly(2)
    n = b1 & 0x7F
    if n > 125:
        n = int.from_bytes(await r.readexactly(2 if n == 126 else 8), 'big')
    if n > MAX_MSG:
        raise ValueError('message too big')
    mask = await r.readexactly(4) if b1 & 0x80 else bytes(4)
    data = await r.readexactly(n)
    return b0 & 0x0F, bytes(c ^ mask[i & 3] for i, c in enumerate(data))


async def copy(r, w):
    """Messages r -> w until either end goes, then hang up w (which ends the copy running the other way)."""
    try:
        while True:
            op, data = await read(r)
            if op == 8:
                break
            if op in (0, 1, 2):
                w.write(frame(data))
                await w.drain()
    except (OSError, EOFError, ValueError):
        pass
    finally:
        bye(w)


def bye(w):   # a close message, not just a dropped line: Render's proxy doesn't pass a bare hang-up along
    if not w.is_closing():
        w.write(frame(b'', 8))
    w.close()


async def keepalive(w):   # a ping now and then so proxies don't drop a quiet lobby
    while not w.is_closing():
        await asyncio.sleep(25)
        w.write(frame(b'', 9))


def upgrade(w, key, extra=''):
    accept = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest()).decode()
    w.write(f'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
            f'Sec-WebSocket-Accept: {accept}\r\n{extra}\r\n'.encode())
    return asyncio.create_task(keepalive(w))


async def handle(r, w):
    ka = None
    try:
        head = await r.readuntil(b'\r\n\r\n')
        part = head.split(b' ', 2)[1].decode().strip('/').split('/')
        key = next((l.split(b':', 1)[1].strip() for l in head.split(b'\r\n') if l.lower().startswith(b'sec-websocket-key:')), None)
        if not key:   # health checks and the game's wake-up call
            w.write(b'HTTP/1.1 200 OK\r\nContent-Length: 13\r\nConnection: close\r\n\r\nShootIt relay')
        elif part == ['host']:
            code = ''.join(random.choices(LETTERS, k=4))
            while code in rooms:
                code = ''.join(random.choices(LETTERS, k=4))
            room = rooms[code] = {'w': w, 'n': 0, 'gids': set()}
            ka = upgrade(w, key, f'X-Room: {code}\r\n')
            try:
                while (await read(r))[0] in (9, 10):   # pings/pongs; the host's only real message here is goodbye
                    pass
            finally:   # lobby closed (match started or host left): no more joins
                del rooms[code]
                for gid in room['gids']:
                    if (f := waiting.pop(gid, None)) and not f.done():
                        f.set_result(None)
        elif len(part) == 2 and part[0] == 'join' and (room := rooms.get(part[1].upper())) and room['n'] < GUESTS:
            gid, pair = os.urandom(6).hex(), None
            f = waiting[gid] = asyncio.get_running_loop().create_future()
            room['gids'].add(gid)
            room['n'] += 1
            ka = upgrade(w, key)
            try:
                room['w'].write(frame(gid.encode() + b'\n'))
                pair = await f   # None if the lobby closes first
                if pair:
                    await asyncio.gather(copy(r, pair[1]), copy(pair[0], w))
            finally:
                room['n'] -= 1
                room['gids'].discard(gid)
                waiting.pop(gid, None)
                if pair:
                    pair[2].set_result(None)
        elif len(part) == 2 and part[0] == 'pair' and (f := waiting.pop(part[1], None)) and not f.done():
            ka = upgrade(w, key)
            done = asyncio.get_running_loop().create_future()
            f.set_result((r, w, done))
            await done   # the guest's handler does the copying; keep this connection open until it's over
        else:
            w.write(b'HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
        await w.drain()
    except (OSError, EOFError, ValueError, asyncio.LimitOverrunError):
        pass
    finally:
        if ka:
            ka.cancel()
            bye(w)
        else:
            w.close()


async def main(port):
    server = await asyncio.start_server(handle, '0.0.0.0', port)
    async with server:
        await server.serve_forever()


if __name__ == '__main__':
    asyncio.run(main(int(os.environ.get('PORT', 10000))))
