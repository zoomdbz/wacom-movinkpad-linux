# active10 = active9 + answers START_DISPLAY (int32 size + SPS/PPS) and sends vid/test.h264 as SCREEN_EVENT (102) DATA packets on the DATA socket, 30 fps, 3 loops.
# active9 = active8 + display record with real size (2200x1440 at record offsets 8/12 and 22/26), primary=1, name length 8.
# active8 (= active7 + KEEP_ALIVE notification id 8 every 1 s on CTRL):
# active7: active6 plus ONE PC notification SERVER_ENV_INFO (id 13) sent after CONNECT_COMPLETE; START_DISPLAY is logged, never answered.
# Answer a fixed table of tablet requests (max 9 sends); log everything. Values are test choices, not observed PC values.
import select, socket, struct, sys, time
ip, code = sys.argv[1], int(sys.argv[2]); t0 = time.time()
def log(m): print("%6.2fs %s" % (time.time()-t0, m), flush=True)
IDS = {1:"CONNECT_PORT",2:"SET_CLIENT_INFO",3:"SET_STYLUS_INFO",4:"GET_STYLUS_BOUNDARY",5:"GET_TOUCH_BOUNDARY",6:"GET_DISPLAY_LIST",7:"START_DISPLAY",8:"KEEP_ALIVE",9:"CONNECT_COMPLETE",10:"DISPLAY_CHANGED",12:"FRAME_QUEUE_COUNT",13:"SERVER_ENV_INFO",14:"ANALYTICS",20:"GET_ENCODE_MODE",21:"SET_ENCODE_MODE",24:"STOP_DISPLAY",25:"GET_VIRTUAL_DISPLAY",26:"SET_VIRTUAL_DISPLAY",27:"KEY_EXCHANGE"}
TOUCH = struct.pack("<bbhhhhbb", 1, 10, 0, 32767, 0, 32767, 0, 10)                       # id 1..10, x/y 0..32767, contacts 0..10
STYLUS = struct.pack("<10h", 0, 0, 0, -9000, -9000, 32767, 32767, 8191, 9000, 9000)     # mins then maxes
ENC = struct.pack("<i", 32)                                                              # offer NVENC H.264 only


VD = struct.pack("<ibi", 1, 0, 1) + struct.pack("<3i", 1920, 1080, 1) + bytes(108)   # 129 bytes, one entry
assert len(VD) == 129
REC = bytearray(1242); struct.pack_into("<4i", REC, 0, 0, 0, 2200, 1440); REC[46:62] = "DISPLAY1".encode("utf-16-le"); struct.pack_into("<i", REC, 1074, 1)   # selected flag
struct.pack_into("<ii", REC, 22, 2200, 1440)   # f6250f / f6251g: actual width and height (the tablet sizes its video frame from these; 0 gave a 0 px wide frame)
struct.pack_into("<i", REC, 38, 1); struct.pack_into("<i", REC, 42, 8)   # primary flag, display name length (chars)
DL = struct.pack("<hbbb", 1, 1, 1, 1) + bytes(REC)
assert len(DL) == 5 + 1242
assert len(TOUCH) == 12 and len(STYLUS) == 20
def fs(txt, n):
    assert len(txt) <= n
    return txt.encode("utf-16-le").ljust(n * 2, b"\0") + struct.pack("<i", len(txt))
ENV = fs("Linux", 128) + fs("en-US", 85) + fs("openhost-proto 0.1", 64) + fs("generic cpu", 128) + fs("unknown", 32) + fs("00000000-0000-4000-8000-000000000001", 37) + struct.pack("<i", 0)
assert len(ENV) == 976
TABLE = {2: b"", 5: TOUCH, 4: STYLUS, 20: ENC, 21: b"", 25: VD, 26: b"", 6: DL}
def readn(s, n):
    d = b""
    while len(d) < n:
        c = s.recv(n - len(d))
        if not c: raise EOFError("closed")
        d += c
    return d
import re, os
raw = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "vid", "test.h264"), "rb").read()
cuts = [m.start() for m in re.finditer(b"\x00\x00\x00\x01", raw)] + [len(raw)]
nals = [raw[cuts[i]:cuts[i+1]] for i in range(len(cuts) - 1)]
nals = [n for n in nals if (n[4] & 31) != 9]          # drop access unit delimiters
SPS = next(n for n in nals if n[4] & 31 == 7); PPS = next(n for n in nals if n[4] & 31 == 8)
EXTRA = SPS + PPS
aus = []                                               # one access unit per picture: SPS starts an IDR unit, a type 1 slice starts a P unit
for n in nals:
    if n[4] & 31 in (7, 1): aus.append(n)
    else: aus[-1] += n
FRAMES = aus
log("video: %d access units, extradata %d bytes, first AU %d bytes, total %d" % (len(FRAMES), len(EXTRA), len(FRAMES[0]), sum(map(len, FRAMES))))
vid = {"on": False, "i": 0, "next": 0.0, "seq": 5000, "loops": 0}
fq_last = [b'']; sent = []; fq = [0]; envsent = []; ka = [0.0, 2000]
def drain(name, s, buf):
    d = s.recv(65536)
    if not d: log("%s closed by tablet" % name); return None
    buf += d
    while len(buf) >= 20:
        magic, mid, mtype, seq, plen, err = struct.unpack("<IhhIII", buf[:20])
        if plen > 65536: log("%s absurd length %d, stop" % (name, plen)); return None
        if len(buf) < 20 + plen: break
        pay = buf[20:20+plen]; buf = buf[20+plen:]
        if mid == 12:
            fq[0] += 1
            if pay != fq_last[0]: fq_last[0] = pay; log("FRAME_QUEUE_COUNT payload %s" % pay.hex())
            continue
        log("%s RECV id=%d(%s) type=%d seq=%d len=%d err=%d payload=%s" % (name, mid, IDS.get(mid,"?"), mtype, seq, plen, err, pay.hex()[:80] if mid != 2 else "<%d bytes, not shown>" % plen))
        if name == "CTRL" and mid == 9 and not envsent:
            envsent.append(1); s.sendall(struct.pack("<IhhIII", 14, 13, 2, 1000, len(ENV), 0) + ENV); log("SENT notification SERVER_ENV_INFO len=%d os=0" % len(ENV))
        if mid == 7 and name == "CTRL" and not vid["on"]:
            body = struct.pack("<i", len(EXTRA)) + EXTRA
            s.sendall(struct.pack("<IhhIII", 14, 7, 1, seq, len(body), 0) + body)
            log("SENT START_DISPLAY response seq=%d size=%d extradata=%d bytes" % (seq, len(body), len(EXTRA)))
            vid["on"] = True; vid["next"] = time.time() + 1.0
        if name == "CTRL" and mtype == 0 and mid in TABLE and len(sent) < 20:
            body = TABLE[mid]; s.sendall(struct.pack("<IhhIII", 14, mid, 1, seq, len(body), 0) + body); sent.append(mid)
            log("SENT response id=%d(%s) seq=%d len=%d err=0 payload=%s" % (mid, IDS.get(mid,"?"), seq, len(body), body.hex()))
    return buf
p = c = d = None
try:
    p = socket.create_connection((ip, 50110), timeout=5); p.settimeout(5)
    p.sendall(struct.pack(">ii", 1, code)); r = readn(p, 5); p.close(); p = None
    log("pairing reply %s" % r.hex())
    if r != bytes.fromhex("0000000201"): sys.exit("pairing not accepted, stop")
    c = socket.create_connection((ip, 54112), timeout=5); c.settimeout(5)
    h = readn(c, 20); magic, mid, mtype, seq, plen, err = struct.unpack("<IhhIII", h); pay = readn(c, plen)
    port = struct.unpack("<III", pay)[2]; log("greeting id=%d type=%d seq=%d -> data port %d" % (mid, mtype, seq, port))
    if (mid, mtype, plen) != (1, 0, 12) or port != 54836: sys.exit("unexpected greeting, stop")
    d = socket.create_connection((ip, port), timeout=5); log("data socket %d connected" % port)
    bufs = {"CTRL": b"", "DATA": b""}; socks = {"CTRL": c, "DATA": d}; end = time.time() + 75
    while time.time() < end and socks:
        if envsent and "CTRL" in socks and time.time() - ka[0] >= 1.0:
            ka[0] = time.time(); ka[1] += 1
            try: socks["CTRL"].sendall(struct.pack("<IhhIII", 14, 8, 2, ka[1], 0, 0))
            except OSError as e: log("keepalive send error: %s" % e)
        if vid["on"] and "DATA" in socks and vid["loops"] < 3 and time.time() >= vid["next"]:
            f = FRAMES[vid["i"]]; vid["seq"] += 1
            pay = struct.pack("<hii", 3, 0, len(f)) + f
            try: socks["DATA"].sendall(struct.pack("<IhhIII", 14, 102, 3, vid["seq"], len(pay), 0) + pay)
            except OSError as e: log("frame send error: %s" % e); vid["loops"] = 99
            vid["i"] += 1; vid["next"] += 1 / 30.0
            if vid["i"] == len(FRAMES): vid["i"] = 0; vid["loops"] += 1; log("loop %d sent" % vid["loops"])
        rl, _, _ = select.select(list(socks.values()), [], [], 0.02)
        for name in list(socks):
            if socks[name] in rl:
                try: b = drain(name, socks[name], bufs[name])
                except OSError as e: log('%s socket error: %s' % (name, e)); b = None
                if b is None: del socks[name]
                else: bufs[name] = b
    log("done, %d responses sent: %s, FRAME_QUEUE_COUNT messages: %d" % (len(sent), sent, fq[0]))
finally:
    for s in (p, c, d):
        if s: s.close()
