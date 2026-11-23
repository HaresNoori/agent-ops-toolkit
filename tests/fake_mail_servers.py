"""Minimal in-process IMAP and SMTP servers for tests (127.0.0.1, ephemeral ports, no TLS).

They implement only what the standard-library clients send for the bridge's
IMAP/SMTP backend, and they check the login, so a wrong password fails the
way a real server would. Nothing here touches the network beyond loopback.
"""
from __future__ import annotations

import base64
import email
import re
import socketserver
import threading
from email import policy

TOKEN = re.compile(rb'"((?:[^"\\]|\\.)*)"|(\{\d+\})|(\([^)]*\))|(\S+)')


def _tokens(b: bytes) -> list[bytes]:
    out = []
    for q, lit, paren, atom in TOKEN.findall(b):
        out.append(lit or paren or atom or re.sub(rb"\\(.)", rb"\1", q))
    return out


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, handler, username, password):
        super().__init__(("127.0.0.1", 0), handler)
        self.login_pair = (username, password)
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.shutdown()
        self.server_close()


# -- SMTP ----------------------------------------------------------------------------
class _SmtpHandler(socketserver.StreamRequestHandler):
    def w(self, line: str):
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self):
        srv, authed, mail_from, rcpts = self.server, False, None, []
        self.w("220 fake-smtp ready")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            cmd = line.decode("utf-8", "replace").rstrip("\r\n")
            up = cmd.upper()
            if up.startswith("EHLO"):
                self.wfile.write(b"250-fake-smtp\r\n250-AUTH PLAIN\r\n250 8BITMIME\r\n")
            elif up.startswith("HELO"):
                self.w("250 fake-smtp")
            elif up.startswith("AUTH PLAIN"):
                parts = cmd.split()
                blob = parts[2] if len(parts) > 2 else None
                if blob is None:
                    self.w("334 ")
                    blob = self.rfile.readline().decode().strip()
                _, user, pw = base64.b64decode(blob).decode().split("\0")
                authed = (user, pw) == srv.login_pair
                self.w("235 ok" if authed else "535 authentication failed")
            elif up.startswith("MAIL FROM:"):
                if not authed:
                    self.w("530 authentication required")
                    continue
                mail_from, rcpts = cmd[10:].strip().strip("<>").split(">")[0], []
                self.w("250 ok")
            elif up.startswith("RCPT TO:"):
                addr = cmd[8:].strip().strip("<>").split(">")[0]
                if addr in srv.refuse:
                    self.w("550 no such user")
                else:
                    rcpts.append(addr)
                    self.w("250 ok")
            elif up == "DATA":
                self.w("354 end with .")
                buf = []
                while True:
                    ln = self.rfile.readline()
                    if ln in (b".\r\n", b".\n", b""):
                        break
                    buf.append(ln[1:] if ln.startswith(b"..") else ln)
                with srv.lock:
                    srv.messages.append({"from": mail_from, "rcpts": list(rcpts), "data": b"".join(buf)})
                self.w("250 queued")
            elif up in ("RSET", "NOOP"):
                self.w("250 ok")
            elif up == "QUIT":
                self.w("221 bye")
                return
            else:
                self.w("502 not implemented")


class FakeSMTP(_Server):
    def __init__(self, username, password):
        super().__init__(_SmtpHandler, username, password)
        self.messages: list[dict] = []
        self.refuse: set[str] = set()


# -- IMAP ----------------------------------------------------------------------------
class _ImapHandler(socketserver.StreamRequestHandler):
    def w(self, data: bytes | str):
        self.wfile.write((data.encode() if isinstance(data, str) else data) + b"\r\n")

    def handle(self):
        srv, authed, box = self.server, False, None
        self.w("* OK [CAPABILITY IMAP4rev1] fake-imap ready")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            line = line.rstrip(b"\r\n")
            parts = line.split(b" ", 2)
            if len(parts) < 2:
                continue
            tag, cmd = parts[0].decode(), parts[1].upper().decode()
            rest = parts[2] if len(parts) > 2 else b""
            t = lambda s: self.w(f"{tag} {s}")  # noqa: E731
            if cmd == "CAPABILITY":
                self.w("* CAPABILITY IMAP4rev1")
                t("OK done")
            elif cmd == "LOGIN":
                user, pw = (x.decode() for x in _tokens(rest)[:2])
                authed = (user, pw) == srv.login_pair
                t("OK logged in" if authed else "NO [AUTHENTICATIONFAILED] invalid credentials")
            elif cmd == "LOGOUT":
                self.w("* BYE")
                t("OK bye")
                return
            elif cmd == "NOOP":
                t("OK")
            elif not authed:
                t("NO not authenticated")
            elif cmd in ("SELECT", "EXAMINE"):
                box = _tokens(rest)[0].decode()
                with srv.lock:
                    n = len(srv.boxes.setdefault(box, []))
                self.w(f"* {n} EXISTS")
                t(f"OK [{'READ-ONLY' if cmd == 'EXAMINE' else 'READ-WRITE'}] selected")
            elif cmd == "APPEND":
                toks = _tokens(rest)
                target, lit = toks[0].decode(), toks[-1]
                size = int(lit.strip(b"{}"))
                self.w("+ ready")
                data = self.rfile.read(size)
                self.rfile.readline()
                flags = toks[1].decode() if len(toks) > 2 and toks[1].startswith(b"(") else ""
                with srv.lock:
                    srv.uidnext += 1
                    srv.boxes.setdefault(target, []).append({"uid": srv.uidnext, "flags": flags, "data": data})
                    uid = srv.uidnext
                t(f"OK [APPENDUID 1 {uid}] appended")
            elif cmd == "EXPUNGE":
                with srv.lock:
                    srv.boxes[box] = [m for m in srv.boxes[box] if "\\Deleted" not in m["flags"]]
                t("OK expunged")
            elif cmd == "UID":
                self.uid(tag, rest, box)
            else:
                t("BAD unsupported")

    def uid(self, tag, rest, box):
        srv = self.server
        sub, _, args = rest.partition(b" ")
        sub = sub.upper().decode()
        toks = _tokens(args)
        msgs = srv.boxes.get(box, [])
        if sub in srv.fail:
            self.w(f"{tag} NO injected failure")
            return
        if sub == "EXPUNGE":
            uid = int(toks[0])
            with srv.lock:
                srv.boxes[box] = [m for m in msgs if not (m["uid"] == uid and "\\Deleted" in m["flags"])]
            self.w(f"{tag} OK expunged")
            return
        if sub == "SEARCH":
            if len(toks) >= 3 and toks[0].upper() == b"HEADER":
                name, value = toks[1].decode(), toks[2].decode()
                hits = [m["uid"] for m in msgs
                        if value.lower() in str(email.message_from_bytes(m["data"], policy=policy.default).get(name, "")).lower()]
            else:
                hits = [m["uid"] for m in msgs]
            self.w("* SEARCH" + "".join(f" {u}" for u in hits))
            self.w(f"{tag} OK search done")
        elif sub == "FETCH":
            uid = int(toks[0])
            for seq, m in enumerate(msgs, 1):
                if m["uid"] == uid:
                    self.wfile.write(f"* {seq} FETCH (UID {uid} BODY[] {{{len(m['data'])}}}\r\n".encode() + m["data"] + b")\r\n")
            self.w(f"{tag} OK fetch done")
        elif sub == "STORE":
            uid = int(toks[0])
            with srv.lock:
                for seq, m in enumerate(msgs, 1):
                    if m["uid"] == uid:
                        m["flags"] += " " + toks[2].decode().strip("()")
                        self.w(f"* {seq} FETCH (UID {uid} FLAGS ({m['flags'].strip('() ')}))")
            self.w(f"{tag} OK store done")
        else:
            self.w(f"{tag} BAD unsupported UID command")


class FakeIMAP(_Server):
    def __init__(self, username, password):
        super().__init__(_ImapHandler, username, password)
        self.boxes: dict[str, list[dict]] = {"Drafts": [], "Sent": []}
        self.uidnext = 0
        self.fail: set[str] = set()  # UID sub-commands to fail on purpose, e.g. {"STORE"}
